import copy
import unittest

from .contract_model import (
    BundleStore,
    ContractError,
    JobService,
    openapi_schema,
    validate_schema,
)
from .fixtures_util import build_media_registry, load_fixture


class IdempotencyTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.valid = {entry["name"]: entry for entry in load_fixture("valid_bundles.json")["bundles"]}

    def make_fixture(self, name="ja_instagram_minimal", tenant_id="tenant_a", approve=True, store=None, jobs=None):
        entry = self.valid[name]
        payload = {
            "bundle": copy.deepcopy(entry["bundle"]),
            "targets": copy.deepcopy(entry["targets"]),
        }
        registry = build_media_registry(payload, tenant_id=tenant_id)
        if store is None:
            store = BundleStore()
        if jobs is None:
            jobs = JobService(store)
        snapshot = store.create_bundle(tenant_id, payload, registry)
        if approve:
            store.issue_approval(tenant_id, snapshot["snapshot_id"])
        return {
            "store": store,
            "jobs": jobs,
            "snapshot": snapshot,
            "payload": payload,
            "registry": registry,
            "tenant": tenant_id,
        }

    def job_payload(self, snapshot):
        return {
            "snapshot_id": snapshot["snapshot_id"],
            "snapshot_hash": snapshot["snapshot_hash"],
        }

    def assertContractError(self, status, code, fn, *args, **kwargs):
        with self.assertRaises(ContractError) as ctx:
            fn(*args, **kwargs)
        self.assertEqual(ctx.exception.status, status, ctx.exception)
        self.assertEqual(ctx.exception.code, code, ctx.exception)
        self.assertEqual(validate_schema(ctx.exception.envelope(), openapi_schema("ErrorEnvelope")), [])
        return ctx.exception

    def test_missing_or_invalid_idempotency_key_rejected(self):
        fx = self.make_fixture()
        payload = self.job_payload(fx["snapshot"])
        for headers in ({}, {"Idempotency-Key": ""}, {"Idempotency-Key": "x" * 129}, {"Idempotency-Key": "has space"}):
            with self.subTest(headers=headers):
                self.assertContractError(
                    422,
                    "validation_error",
                    fx["jobs"].create_job,
                    fx["tenant"],
                    headers,
                    payload,
                )
        self.assertEqual(len(fx["jobs"].jobs), 0)

    def test_same_key_same_payload_during_processing_returns_existing_job(self):
        fx = self.make_fixture()
        payload = self.job_payload(fx["snapshot"])
        key_headers = {"Idempotency-Key": "push-processing-0001"}
        first = fx["jobs"].create_job(fx["tenant"], key_headers, payload)
        self.assertFalse(first["replayed"])
        job = first["job"]
        self.assertEqual(job["status"], "pending")
        child_id = job["children"][0]["child_job_id"]

        replay_pending = fx["jobs"].create_job(fx["tenant"], key_headers, payload)
        self.assertTrue(replay_pending["replayed"])
        self.assertEqual(replay_pending["job"]["job_id"], job["job_id"])
        self.assertEqual(len(replay_pending["job"]["children"]), 1)

        fx["jobs"].update_child(fx["tenant"], job["job_id"], child_id, "running", attempts=1)
        replay_running = fx["jobs"].create_job(fx["tenant"], key_headers, payload)
        self.assertTrue(replay_running["replayed"])
        self.assertEqual(replay_running["job"]["job_id"], job["job_id"])
        self.assertEqual(replay_running["job"]["status"], "running")
        self.assertEqual(replay_running["job"]["children"][0]["status"], "running")
        self.assertEqual(len(fx["jobs"].jobs), 1)
        self.assertEqual(len(fx["jobs"].used_approvals), 1)

    def test_same_key_after_failed_succeeded_unknown_returns_existing_without_rerun(self):
        for terminal in ("succeeded", "failed", "unknown"):
            with self.subTest(terminal=terminal):
                fx = self.make_fixture()
                payload = self.job_payload(fx["snapshot"])
                key_headers = {"Idempotency-Key": f"push-{terminal}-0001"}
                created = fx["jobs"].create_job(fx["tenant"], key_headers, payload)
                job_id = created["job"]["job_id"]
                child_id = created["job"]["children"][0]["child_job_id"]
                extra = {}
                if terminal == "succeeded":
                    extra = {"external_id": "ext-123", "external_url": "https://example.org/post/123", "attempts": 1}
                elif terminal == "failed":
                    extra = {"error": {"code": "provider_rejected", "message": "Provider rejected the post."}, "attempts": 2}
                else:
                    extra = {"unknown_reason": "provider_timeout", "attempts": 1}
                fx["jobs"].update_child(fx["tenant"], job_id, child_id, terminal, **extra)

                replay = fx["jobs"].create_job(fx["tenant"], key_headers, payload)
                self.assertTrue(replay["replayed"])
                self.assertEqual(replay["job"]["job_id"], job_id)
                self.assertEqual(replay["job"]["status"], terminal)
                self.assertEqual(replay["job"]["children"][0]["status"], terminal)
                self.assertEqual(replay["job"]["children"][0]["attempts"], extra["attempts"])
                # No re-execution, no new job, no automatic re-post for unknown/failed.
                self.assertEqual(len(fx["jobs"].jobs), 1)
                self.assertEqual(len(fx["jobs"].used_approvals), 1)

                # A new key with the same already-used approval is rejected.
                self.assertContractError(
                    409,
                    "approval_already_used",
                    fx["jobs"].create_job,
                    fx["tenant"],
                    {"Idempotency-Key": f"push-{terminal}-0002"},
                    payload,
                )
                # Re-send requires fresh approval (new approval_id) plus a new key.
                new_approval = fx["store"].issue_approval(fx["tenant"], fx["snapshot"]["snapshot_id"])
                self.assertNotEqual(new_approval, created["job"]["approval_id"])
                resent = fx["jobs"].create_job(
                    fx["tenant"],
                    {"Idempotency-Key": f"push-{terminal}-0003"},
                    payload,
                )
                self.assertFalse(resent["replayed"])
                self.assertNotEqual(resent["job"]["job_id"], job_id)
                self.assertEqual(resent["job"]["approval_id"], new_approval)
                # The original job keeps its terminal result.
                old_job = fx["jobs"].get_job(fx["tenant"], job_id)
                self.assertEqual(old_job["status"], terminal)

    def test_same_key_different_payload_conflict(self):
        fx = self.make_fixture("estate_multi_channel_with_overrides")
        snap1 = fx["snapshot"]
        payload1 = self.job_payload(snap1)
        first = fx["jobs"].create_job(fx["tenant"], {"Idempotency-Key": "conflict-key-0001"}, payload1)
        self.assertFalse(first["replayed"])

        # Content change -> new snapshot hash.
        changed = copy.deepcopy(fx["payload"])
        changed["bundle"]["body"] = "内容を変えた本文です。"
        snap_body = fx["store"].create_revision(
            fx["tenant"], snap1["bundle_id"], changed, fx["registry"]
        )
        # Destination change -> new snapshot hash.
        changed_target = copy.deepcopy(fx["payload"])
        changed_target["targets"][0]["account_id"] = "acc_estate_fb_9999"
        snap_target = fx["store"].create_revision(
            fx["tenant"], snap1["bundle_id"], changed_target, fx["registry"]
        )
        # Media byte digest change -> new snapshot hash.
        new_registry = copy.deepcopy(fx["registry"])
        new_registry[("tenant_a", "med_image_0001")]["sha256"] = "sha256:" + "9" * 64
        snap_media = fx["store"].create_revision(
            fx["tenant"], snap1["bundle_id"], fx["payload"], new_registry
        )

        for name, snapshot in [
            ("body", snap_body),
            ("targets", snap_target),
            ("media", snap_media),
        ]:
            with self.subTest(change=name):
                self.assertNotEqual(snapshot["snapshot_hash"], snap1["snapshot_hash"])
                error = self.assertContractError(
                    409,
                    "idempotency_key_conflict",
                    fx["jobs"].create_job,
                    fx["tenant"],
                    {"Idempotency-Key": "conflict-key-0001"},
                    self.job_payload(snapshot),
                )
                self.assertEqual(error.details, {})
                self.assertEqual(len(fx["jobs"].jobs), 1)

    def test_snapshot_hash_mismatch_and_validation_do_not_consume_key(self):
        fx = self.make_fixture()
        payload = self.job_payload(fx["snapshot"])
        key_headers = {"Idempotency-Key": "retry-after-error-0001"}
        self.assertContractError(
            409,
            "snapshot_hash_mismatch",
            fx["jobs"].create_job,
            fx["tenant"],
            key_headers,
            {"snapshot_id": payload["snapshot_id"], "snapshot_hash": "sha256:" + "0" * 64},
        )
        self.assertEqual(len(fx["jobs"].jobs), 0)
        accepted = fx["jobs"].create_job(fx["tenant"], key_headers, payload)
        self.assertFalse(accepted["replayed"])
        self.assertEqual(len(fx["jobs"].jobs), 1)

        key_headers2 = {"Idempotency-Key": "retry-after-validation-0001"}
        self.assertContractError(
            422,
            "validation_error",
            fx["jobs"].create_job,
            fx["tenant"],
            key_headers2,
            {"snapshot_id": payload["snapshot_id"]},
        )
        # The first accepted job used the approval; issue a fresh approval, then the failed
        # key can be used with a valid payload (validation failures did not reserve it).
        fx["store"].issue_approval(fx["tenant"], fx["snapshot"]["snapshot_id"])
        accepted2 = fx["jobs"].create_job(fx["tenant"], key_headers2, payload)
        self.assertFalse(accepted2["replayed"])

    def test_idempotency_key_is_tenant_scoped_and_cross_tenant_is_404(self):
        shared_store = BundleStore()
        shared_jobs = JobService(shared_store)
        fx_a = self.make_fixture(store=shared_store, jobs=shared_jobs)
        fx_b = self.make_fixture(tenant_id="tenant_b", store=shared_store, jobs=shared_jobs)
        same_key = {"Idempotency-Key": "shared-key-0001"}
        result_a = fx_a["jobs"].create_job(fx_a["tenant"], same_key, self.job_payload(fx_a["snapshot"]))
        result_b = fx_b["jobs"].create_job(fx_b["tenant"], same_key, self.job_payload(fx_b["snapshot"]))
        self.assertFalse(result_a["replayed"])
        self.assertFalse(result_b["replayed"])
        self.assertNotEqual(result_a["job"]["job_id"], result_b["job"]["job_id"])
        replay_a = fx_a["jobs"].create_job(fx_a["tenant"], same_key, self.job_payload(fx_a["snapshot"]))
        self.assertEqual(replay_a["job"]["job_id"], result_a["job"]["job_id"])
        self.assertTrue(replay_a["replayed"])
        # Tenant B cannot read or push against tenant A's snapshot.
        self.assertContractError(
            404,
            "not_found",
            fx_b["jobs"].create_job,
            "tenant_b",
            {"Idempotency-Key": "another-key-0001"},
            self.job_payload(fx_a["snapshot"]),
        )
        self.assertContractError(
            404,
            "not_found",
            fx_b["jobs"].get_job,
            "tenant_b",
            result_a["job"]["job_id"],
        )

    def test_retry_after_lost_response_returns_existing_job(self):
        fx = self.make_fixture()
        payload = self.job_payload(fx["snapshot"])
        key_headers = {"Idempotency-Key": "lost-response-0001"}
        first = fx["jobs"].create_job(fx["tenant"], key_headers, payload)
        # Simulate the client never receiving the first response and retrying the same request.
        retry = fx["jobs"].create_job(fx["tenant"], key_headers, payload)
        self.assertTrue(retry["replayed"])
        self.assertEqual(retry["job"]["job_id"], first["job"]["job_id"])
        self.assertEqual(len(fx["jobs"].jobs), 1)

    def test_child_uniqueness_per_tenant_approval_channel(self):
        fx = self.make_fixture("estate_multi_channel_with_overrides")
        payload = self.job_payload(fx["snapshot"])
        first = fx["jobs"].create_job(fx["tenant"], {"Idempotency-Key": "multi-key-0001"}, payload)
        channels = [c["channel"] for c in first["job"]["children"]]
        self.assertEqual(sorted(channels), ["facebook_page", "red"])
        error = self.assertContractError(
            409,
            "approval_already_used",
            fx["jobs"].create_job,
            fx["tenant"],
            {"Idempotency-Key": "multi-key-0002"},
            payload,
        )
        self.assertEqual(error.details.get("channel"), "facebook_page")
        self.assertEqual(len(fx["jobs"].jobs), 1)
        # Fresh approval allows a new push with new children.
        fx["store"].issue_approval(fx["tenant"], fx["snapshot"]["snapshot_id"])
        second = fx["jobs"].create_job(fx["tenant"], {"Idempotency-Key": "multi-key-0002"}, payload)
        self.assertFalse(second["replayed"])
        self.assertEqual(sorted(c["channel"] for c in second["job"]["children"]), ["facebook_page", "red"])
        self.assertNotEqual(second["job"]["job_id"], first["job"]["job_id"])

    def test_partial_success_preserved_on_read(self):
        fx = self.make_fixture("estate_multi_channel_with_overrides")
        created = fx["jobs"].create_job(
            fx["tenant"], {"Idempotency-Key": "partial-key-0001"}, self.job_payload(fx["snapshot"])
        )
        job = created["job"]
        fb = next(c for c in job["children"] if c["channel"] == "facebook_page")
        red = next(c for c in job["children"] if c["channel"] == "red")
        fx["jobs"].update_child(
            fx["tenant"], job["job_id"], fb["child_job_id"], "succeeded",
            external_id="fb-001", external_url="https://example.org/fb/001", attempts=1,
        )
        fx["jobs"].update_child(
            fx["tenant"], job["job_id"], red["child_job_id"], "unknown",
            unknown_reason="provider_timeout", attempts=1,
        )
        stored = fx["jobs"].get_job(fx["tenant"], job["job_id"])
        states = {c["channel"]: c["status"] for c in stored["children"]}
        self.assertEqual(states, {"facebook_page": "succeeded", "red": "unknown"})
        self.assertEqual(stored["status"], "unknown")
        # Unknown channel is not auto-reposted by replaying the idempotency key.
        replay = fx["jobs"].create_job(
            fx["tenant"], {"Idempotency-Key": "partial-key-0001"}, self.job_payload(fx["snapshot"])
        )
        self.assertTrue(replay["replayed"])
        self.assertEqual({c["channel"]: c["status"] for c in replay["job"]["children"]}, states)
        self.assertEqual(replay["job"]["status"], "unknown")

    def test_parent_status_aggregation_for_partial_success(self):
        cases = [
            (["pending", "pending"], "pending"),
            (["running", "pending"], "running"),
            (["succeeded", "running"], "running"),
            (["succeeded", "pending"], "running"),
            (["succeeded", "succeeded"], "succeeded"),
            (["succeeded", "failed"], "partially_succeeded"),
            (["succeeded", "expired"], "partially_succeeded"),
            (["succeeded", "canceled"], "partially_succeeded"),
            (["succeeded", "unknown"], "unknown"),
            (["failed", "unknown"], "unknown"),
            (["failed", "expired"], "failed"),
            (["failed", "canceled"], "failed"),
            (["expired", "expired"], "expired"),
            (["expired", "canceled"], "canceled"),
            (["canceled", "canceled"], "canceled"),
            (["unknown", "unknown"], "unknown"),
        ]
        for child_states, expected_parent in cases:
            with self.subTest(child_states=child_states):
                fx = self.make_fixture("estate_multi_channel_with_overrides")
                created = fx["jobs"].create_job(
                    fx["tenant"],
                    {"Idempotency-Key": f"agg-{'-'.join(child_states)}-0001"},
                    self.job_payload(fx["snapshot"]),
                )
                job = created["job"]
                self.assertEqual(job["status"], "pending")
                children = job["children"]
                self.assertEqual(len(children), 2)
                for child, state in zip(children, child_states):
                    fx["jobs"].update_child(
                        fx["tenant"], job["job_id"], child["child_job_id"], state
                    )
                stored = fx["jobs"].get_job(fx["tenant"], job["job_id"])
                self.assertEqual(stored["status"], expected_parent)
                self.assertEqual(
                    [c["status"] for c in stored["children"]], child_states
                )


if __name__ == "__main__":
    unittest.main()
