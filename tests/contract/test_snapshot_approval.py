import copy
import unittest

from .contract_model import (
    BundleStore,
    ContractError,
    JobService,
    canonical_json,
    compute_snapshot_hash,
    openapi_schema,
    snapshot_document,
    validate_bundle_write_request,
    validate_schema,
)
from .fixtures_util import build_media_registry, load_fixture


class SnapshotApprovalTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.valid = {entry["name"]: entry for entry in load_fixture("valid_bundles.json")["bundles"]}
        cls.vectors = load_fixture("snapshot_hash_vectors.json")["vectors"]

    def assertContractError(self, status, code, fn, *args, **kwargs):
        with self.assertRaises(ContractError) as ctx:
            fn(*args, **kwargs)
        self.assertEqual(ctx.exception.status, status, ctx.exception)
        self.assertEqual(ctx.exception.code, code, ctx.exception)
        self.assertEqual(validate_schema(ctx.exception.envelope(), openapi_schema("ErrorEnvelope")), [])
        return ctx.exception

    def payload_for(self, name="ja_instagram_minimal"):
        entry = self.valid[name]
        return {"bundle": copy.deepcopy(entry["bundle"]), "targets": copy.deepcopy(entry["targets"])}

    def test_snapshot_hash_vectors(self):
        for vector in self.vectors:
            with self.subTest(vector=vector["name"]):
                document = snapshot_document(
                    vector["bundle"], vector["resolved_media"], vector["targets"]
                )
                self.assertEqual(canonical_json(document), vector["expected_canonical_document"])
                digest = compute_snapshot_hash(
                    vector["bundle"], vector["resolved_media"], vector["targets"]
                )
                self.assertEqual(digest, vector["expected_snapshot_hash"])

    def test_hash_is_canonical_and_order_independent_for_object_keys_and_targets(self):
        vector = self.vectors[1]
        reordered_bundle = {
            key: vector["bundle"][key]
            for key in reversed(list(vector["bundle"].keys()))
        }
        reordered_targets = list(reversed(vector["targets"]))
        reordered_media = list(reversed(vector["resolved_media"]))
        self.assertEqual(
            compute_snapshot_hash(
                reordered_bundle, reordered_media, reordered_targets
            ),
            vector["expected_snapshot_hash"],
        )

    def test_hash_excludes_server_generated_ids_and_time(self):
        store = BundleStore()
        payload = self.payload_for()
        registry = build_media_registry(payload)
        first = store.create_bundle("tenant_a", payload, registry)
        second = store.create_bundle("tenant_a", payload, registry)
        self.assertNotEqual(first["snapshot_id"], second["snapshot_id"])
        self.assertNotEqual(first["bundle_id"], second["bundle_id"])
        self.assertEqual(first["snapshot_hash"], second["snapshot_hash"])

    def test_hash_changes_when_any_bound_field_changes(self):
        payload = self.payload_for("estate_multi_channel_with_overrides")
        registry = build_media_registry(payload)
        validated = validate_bundle_write_request(payload, registry, "tenant_a")
        base = compute_snapshot_hash(validated["bundle"], validated["media"], validated["targets"])

        def changed_hash(bundle=None, media=None, targets=None):
            return compute_snapshot_hash(
                bundle if bundle is not None else validated["bundle"],
                media if media is not None else validated["media"],
                targets if targets is not None else validated["targets"],
            )

        mutations = {}
        b = copy.deepcopy(validated["bundle"])
        b["body"] += "!"
        mutations["body"] = changed_hash(bundle=b)

        b = copy.deepcopy(validated["bundle"])
        b["locale"] = "ja"
        mutations["locale"] = changed_hash(bundle=b)

        b = copy.deepcopy(validated["bundle"])
        b["channel_overrides"]["instagram"]["body"] = "別の文面"
        mutations["channel_override"] = changed_hash(bundle=b)

        b = copy.deepcopy(validated["bundle"])
        b["links"][0]["url"] = "https://example.org/other"
        mutations["link"] = changed_hash(bundle=b)

        b = copy.deepcopy(validated["bundle"])
        b["media"] = list(reversed(b["media"]))
        mutations["media_order"] = changed_hash(bundle=b)

        m = copy.deepcopy(validated["media"])
        m[0]["sha256"] = "sha256:" + "f" * 64
        mutations["media_bytes_digest"] = changed_hash(media=m)

        m = copy.deepcopy(validated["media"])
        m[0]["byte_size"] += 1
        mutations["media_byte_size"] = changed_hash(media=m)

        t = copy.deepcopy(validated["targets"])
        t[0]["account_id"] = "acc_estate_fb_9999"
        mutations["destination_account"] = changed_hash(targets=t)

        t = copy.deepcopy(validated["targets"])
        t.append({"channel": "instagram", "account_id": "acc_estate_ig_0001"})
        mutations["target_set"] = changed_hash(targets=t)

        for name, digest in mutations.items():
            with self.subTest(change=name):
                self.assertNotEqual(digest, base)

    def test_approved_snapshot_hash_is_immutable_and_revision_returns_to_reapproval(self):
        store = BundleStore()
        jobs = JobService(store)
        payload = self.payload_for()
        registry = build_media_registry(payload)

        snap1 = store.create_bundle("tenant_a", payload, registry)
        self.assertEqual(snap1["approval_status"], "pending")
        self.assertEqual(snap1["revision"], 1)
        self.assertNotIn("approval_id", snap1)
        h1 = snap1["snapshot_hash"]
        snap1_id = snap1["snapshot_id"]
        bundle_id = snap1["bundle_id"]

        # Unapproved snapshot cannot be pushed.
        self.assertContractError(
            409,
            "approval_required",
            jobs.create_job,
            "tenant_a",
            {"Idempotency-Key": "push-key-0001"},
            {"snapshot_id": snap1_id, "snapshot_hash": h1},
        )

        approval1 = store.issue_approval("tenant_a", snap1_id, approver_id="approver-1", author_id="author-1")
        approved = store.get_snapshot("tenant_a", snap1_id)
        self.assertEqual(approved["approval_status"], "approved")
        self.assertEqual(approved["approval_id"], approval1)
        self.assertEqual(approved["snapshot_hash"], h1)

        # Direct mutation is rejected; approved snapshot stays byte-for-byte identical.
        self.assertContractError(409, "snapshot_immutable", store.patch_snapshot, "tenant_a", snap1_id)
        self.assertEqual(store.get_snapshot("tenant_a", snap1_id), approved)

        result = jobs.create_job(
            "tenant_a",
            {"Idempotency-Key": "push-key-0001"},
            {"snapshot_id": snap1_id, "snapshot_hash": h1},
        )
        self.assertFalse(result["replayed"])

        # Revision with changed content -> new pending snapshot, old hash unchanged and superseded.
        changed = self.payload_for()
        changed["bundle"]["body"] = "変更後の本文です。"
        snap2 = store.create_revision("tenant_a", bundle_id, changed, registry)
        h2 = snap2["snapshot_hash"]
        self.assertNotEqual(h2, h1)
        self.assertEqual(snap2["approval_status"], "pending")
        self.assertEqual(snap2["revision"], 2)

        old = store.get_snapshot("tenant_a", snap1_id)
        self.assertEqual(old["snapshot_hash"], h1)
        self.assertEqual(old["bundle"], approved["bundle"])
        self.assertEqual(old["media"], approved["media"])
        self.assertEqual(old["approval_status"], "superseded")
        self.assertEqual(old["approval_id"], approval1)

        # A retry of the already accepted request still returns its existing job even
        # though the snapshot is now superseded.
        replay_after_revision = jobs.create_job(
            "tenant_a",
            {"Idempotency-Key": "push-key-0001"},
            {"snapshot_id": snap1_id, "snapshot_hash": h1},
        )
        self.assertTrue(replay_after_revision["replayed"])
        self.assertEqual(replay_after_revision["job"]["job_id"], result["job"]["job_id"])

        # Old approved snapshot cannot create new jobs; new snapshot requires fresh approval.
        self.assertContractError(
            409,
            "snapshot_superseded",
            jobs.create_job,
            "tenant_a",
            {"Idempotency-Key": "push-key-0002"},
            {"snapshot_id": snap1_id, "snapshot_hash": h1},
        )
        self.assertContractError(
            409,
            "approval_required",
            jobs.create_job,
            "tenant_a",
            {"Idempotency-Key": "push-key-0003"},
            {"snapshot_id": snap2["snapshot_id"], "snapshot_hash": h2},
        )

        approval2 = store.issue_approval("tenant_a", snap2["snapshot_id"])
        self.assertNotEqual(approval2, approval1)
        result2 = jobs.create_job(
            "tenant_a",
            {"Idempotency-Key": "push-key-0003"},
            {"snapshot_id": snap2["snapshot_id"], "snapshot_hash": h2},
        )
        self.assertFalse(result2["replayed"])
        self.assertEqual(result2["job"]["approval_id"], approval2)
        # The old snapshot record is still unchanged even after new approval/job.
        self.assertEqual(store.get_snapshot("tenant_a", snap1_id)["snapshot_hash"], h1)

    def test_revision_with_identical_content_keeps_hash_but_needs_fresh_approval(self):
        store = BundleStore()
        jobs = JobService(store)
        payload = self.payload_for()
        registry = build_media_registry(payload)
        snap1 = store.create_bundle("tenant_a", payload, registry)
        store.issue_approval("tenant_a", snap1["snapshot_id"])
        snap2 = store.create_revision("tenant_a", snap1["bundle_id"], payload, registry)
        self.assertEqual(snap2["revision"], 2)
        self.assertEqual(snap2["snapshot_hash"], snap1["snapshot_hash"])
        self.assertEqual(snap2["approval_status"], "pending")
        self.assertEqual(store.get_snapshot("tenant_a", snap1["snapshot_id"])["approval_status"], "superseded")
        self.assertContractError(
            409,
            "approval_required",
            jobs.create_job,
            "tenant_a",
            {"Idempotency-Key": "identical-key-0001"},
            {"snapshot_id": snap2["snapshot_id"], "snapshot_hash": snap2["snapshot_hash"]},
        )

    def test_media_bytes_change_requires_fresh_approval(self):
        store = BundleStore()
        jobs = JobService(store)
        payload = self.payload_for()
        registry = build_media_registry(payload)
        snap1 = store.create_bundle("tenant_a", payload, registry)
        store.issue_approval("tenant_a", snap1["snapshot_id"])

        new_registry = build_media_registry(payload)
        new_registry[("tenant_a", "med_image_0001")]["sha256"] = "sha256:" + "1" * 64
        snap2 = store.create_revision("tenant_a", snap1["bundle_id"], payload, new_registry)
        self.assertNotEqual(snap2["snapshot_hash"], snap1["snapshot_hash"])
        self.assertEqual(snap2["approval_status"], "pending")
        self.assertContractError(
            409,
            "approval_required",
            jobs.create_job,
            "tenant_a",
            {"Idempotency-Key": "media-change-key-0001"},
            {"snapshot_id": snap2["snapshot_id"], "snapshot_hash": snap2["snapshot_hash"]},
        )
        store.issue_approval("tenant_a", snap2["snapshot_id"])
        result = jobs.create_job(
            "tenant_a",
            {"Idempotency-Key": "media-change-key-0001"},
            {"snapshot_id": snap2["snapshot_id"], "snapshot_hash": snap2["snapshot_hash"]},
        )
        self.assertEqual(result["job"]["snapshot_hash"], snap2["snapshot_hash"])

    def test_destination_account_change_requires_fresh_approval(self):
        store = BundleStore()
        jobs = JobService(store)
        payload = self.payload_for()
        registry = build_media_registry(payload)
        snap1 = store.create_bundle("tenant_a", payload, registry)
        store.issue_approval("tenant_a", snap1["snapshot_id"])

        changed = self.payload_for()
        changed["targets"][0]["account_id"] = "acc_tenant_a_9999"
        snap2 = store.create_revision("tenant_a", snap1["bundle_id"], changed, registry)
        self.assertNotEqual(snap2["snapshot_hash"], snap1["snapshot_hash"])
        self.assertEqual(snap2["approval_status"], "pending")
        self.assertContractError(
            409,
            "approval_required",
            jobs.create_job,
            "tenant_a",
            {"Idempotency-Key": "target-change-key-0001"},
            {"snapshot_id": snap2["snapshot_id"], "snapshot_hash": snap2["snapshot_hash"]},
        )

    def test_rejected_snapshot_cannot_be_pushed_and_may_receive_fresh_approval(self):
        store = BundleStore()
        jobs = JobService(store)
        payload = self.payload_for()
        snap = store.create_bundle("tenant_a", payload, build_media_registry(payload))
        snap_id = snap["snapshot_id"]
        store.reject_snapshot("tenant_a", snap_id)
        self.assertEqual(store.get_snapshot("tenant_a", snap_id)["approval_status"], "rejected")
        error = self.assertContractError(
            409,
            "approval_required",
            jobs.create_job,
            "tenant_a",
            {"Idempotency-Key": "rejected-key-0001"},
            {"snapshot_id": snap_id, "snapshot_hash": snap["snapshot_hash"]},
        )
        self.assertEqual(error.details.get("approval_status"), "rejected")

        approval_id = store.issue_approval("tenant_a", snap_id)
        approved = store.get_snapshot("tenant_a", snap_id)
        self.assertEqual(approved["approval_status"], "approved")
        self.assertEqual(approved["approval_id"], approval_id)
        self.assertEqual(approved["snapshot_hash"], snap["snapshot_hash"])
        result = jobs.create_job(
            "tenant_a",
            {"Idempotency-Key": "rejected-key-0001"},
            {"snapshot_id": snap_id, "snapshot_hash": snap["snapshot_hash"]},
        )
        self.assertFalse(result["replayed"])
        self.assertEqual(result["job"]["approval_id"], approval_id)

        # Rejecting a superseded snapshot is not allowed.
        changed = self.payload_for()
        changed["bundle"]["body"] = "改訂します。"
        registry = build_media_registry(payload)
        snap2 = store.create_revision("tenant_a", snap["bundle_id"], changed, registry)
        self.assertContractError(409, "snapshot_superseded", store.issue_approval, "tenant_a", snap_id)
        self.assertEqual(store.get_snapshot("tenant_a", snap2["snapshot_id"])["approval_status"], "pending")

    def test_snapshot_hash_rejects_non_ascii_object_keys(self):
        vector = copy.deepcopy(self.vectors[0])
        bundle = copy.deepcopy(vector["bundle"])
        bundle["日本語"] = "x"
        self.assertContractError(
            422,
            "validation_error",
            compute_snapshot_hash,
            bundle,
            vector["resolved_media"],
            vector["targets"],
        )

    def test_self_approval_rejected(self):
        store = BundleStore()
        payload = self.payload_for()
        snap = store.create_bundle("tenant_a", payload, build_media_registry(payload))
        error = self.assertContractError(
            403,
            "self_approval_forbidden",
            store.issue_approval,
            "tenant_a",
            snap["snapshot_id"],
            approver_id="staff-1",
            author_id="staff-1",
        )
        self.assertEqual(error.status, 403)
        self.assertEqual(store.get_snapshot("tenant_a", snap["snapshot_id"])["approval_status"], "pending")


if __name__ == "__main__":
    unittest.main()
