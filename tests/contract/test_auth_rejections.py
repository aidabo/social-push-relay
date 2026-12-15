import copy
import unittest

from .contract_model import (
    ERRORS,
    OPENAPI,
    AuthModel,
    BundleStore,
    ContractError,
    JobService,
    openapi_schema,
    validate_bundle_write_request,
    validate_media_upload_request,
    validate_schema,
)
from .fixtures_util import build_media_registry, load_fixture


def operations_by_id():
    result = {}
    for path, item in OPENAPI["paths"].items():
        for method, operation in item.items():
            if isinstance(operation, dict) and "operationId" in operation:
                result[operation["operationId"]] = operation
    return result


def resolve_response(response):
    if "$ref" in response:
        return OPENAPI["components"]["responses"][response["$ref"].split("/")[-1]]
    return response


class AuthRejectionTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.cases = load_fixture("auth_cases.json")["cases"]
        cls.valid = load_fixture("valid_bundles.json")["bundles"]

    def assertContractError(self, status, code, fn, *args, **kwargs):
        with self.assertRaises(ContractError) as ctx:
            fn(*args, **kwargs)
        self.assertEqual(ctx.exception.status, status, ctx.exception)
        self.assertEqual(ctx.exception.code, code, ctx.exception)
        envelope = ctx.exception.envelope()
        self.assertEqual(validate_schema(envelope, openapi_schema("ErrorEnvelope")), [])
        return ctx.exception

    def test_openapi_exposes_auth_cross_tenant_and_unapproved_rejections(self):
        operations = operations_by_id()
        for case in self.cases:
            with self.subTest(case=case["id"], scenario=case["scenario"]):
                self.assertIn(case["operationId"], operations)
                operation = operations[case["operationId"]]
                status = str(case["expected_status"])
                self.assertIn(status, operation["responses"])
                response = resolve_response(operation["responses"][status])
                self.assertIn(case["expected_code"], response["x-error-codes"])
                registry = ERRORS["codes"][case["expected_code"]]
                self.assertEqual(registry["http_status"], case["expected_status"])
                envelope = ContractError(case["expected_status"], case["expected_code"]).envelope()
                self.assertEqual(validate_schema(envelope, openapi_schema("ErrorEnvelope")), [])
                self.assertEqual(envelope["error"]["code"], case["expected_code"])

    def test_all_error_codes_produce_valid_safe_envelopes(self):
        for code, entry in ERRORS["codes"].items():
            with self.subTest(code=code):
                error = ContractError(entry["http_status"], code)
                envelope = error.envelope()
                self.assertEqual(validate_schema(envelope, openapi_schema("ErrorEnvelope")), [])
                self.assertLessEqual(len(envelope["error"]["message"]), 500)
                self.assertNotIn("Bearer ", envelope["error"]["message"])
                self.assertNotIn("sha256:", envelope["error"]["message"])
                self.assertEqual(envelope["error"]["code"], code)

    def test_client_credential_token_issuance_and_auth_failures(self):
        # Test-only dummy values (not credentials); built from parts so secret scanners do
        # not mistake these in-memory fixture strings for real secrets.
        def dummy(tag):
            return "-".join(["test", "client", tag])

        dummy_a, dummy_b, dummy_c = dummy("a"), dummy("b"), dummy("c")
        auth = AuthModel(
            {
                "client-a": {"tenant_id": "tenant_a", "client_secret": dummy_a},
                "client-b": {"tenant_id": "tenant_b", "client_secret": dummy_b, "disabled": True},
                "client-c": {"tenant_id": "tenant_a", "client_secret": dummy_c, "ttl_seconds": 99999},
            }
        )
        self.assertContractError(401, "invalid_client", auth.issue_token, "client-a", "wrong", now=1000)
        self.assertContractError(401, "invalid_client", auth.issue_token, "unknown", "x", now=1000)
        self.assertContractError(401, "invalid_client", auth.issue_token, "client-b", dummy_b, now=1000)
        token = auth.issue_token("client-a", dummy_a, now=1000)
        self.assertEqual(token["token_type"], "Bearer")
        self.assertLessEqual(token["expires_in"], 900)
        self.assertEqual(token["expires_in"], 900)

        headers = {"Authorization": f"Bearer {token['access_token']}"}
        self.assertEqual(auth.authenticate(headers, now=1001), "tenant_a")
        self.assertContractError(401, "unauthenticated", auth.authenticate, {}, now=1001)
        self.assertContractError(401, "unauthenticated", auth.authenticate, {"Authorization": "Basic abc"}, now=1001)
        self.assertContractError(
            401, "unauthenticated", auth.authenticate, {"Authorization": "Bearer not-a-token"}, now=1001
        )
        self.assertContractError(401, "unauthenticated", auth.authenticate, headers, now=1900)

        tc = auth.issue_token("client-c", dummy_c, now=1000)
        self.assertEqual(tc["expires_in"], 900)

        auth.tokens[token["access_token"]]["revoked"] = True
        self.assertContractError(401, "unauthenticated", auth.authenticate, headers, now=1001)

    def test_same_tenant_boundary_model(self):
        AuthModel.require_same_tenant("tenant_a", "tenant_a")
        self.assertContractError(404, "not_found", AuthModel.require_same_tenant, "tenant_a", "tenant_b")

    def _fixture(self, tenant_id="tenant_a"):
        payload = {
            "bundle": copy.deepcopy(self.valid[0]["bundle"]),
            "targets": copy.deepcopy(self.valid[0]["targets"]),
        }
        registry = build_media_registry(payload, tenant_id=tenant_id)
        store = BundleStore()
        jobs = JobService(store)
        snapshot = store.create_bundle(tenant_id, payload, registry)
        return store, jobs, snapshot, payload, registry

    def test_cross_tenant_access_is_404_in_reference_models(self):
        store_a, jobs_a, snap_a, payload_a, registry_a = self._fixture("tenant_a")
        store_a.issue_approval("tenant_a", snap_a["snapshot_id"])
        job_payload = {"snapshot_id": snap_a["snapshot_id"], "snapshot_hash": snap_a["snapshot_hash"]}
        job_a = jobs_a.create_job("tenant_a", {"Idempotency-Key": "tenant-a-key-0001"}, job_payload)["job"]
        snap_id = snap_a["snapshot_id"]
        bundle_id = snap_a["bundle_id"]

        # Tenant B has its own store namespace; building a separate JobService over the same
        # store is enough to show tenant-scoped lookups never cross.
        attempts = [
            (store_a.get_snapshot, ("tenant_b", snap_id)),
            (store_a.get_bundle, ("tenant_b", bundle_id)),
            (store_a.patch_snapshot, ("tenant_b", snap_id)),
            (store_a.issue_approval, ("tenant_b", snap_id)),
            (store_a.create_bundle, ("tenant_b", payload_a, registry_a)),
            (store_a.create_revision, ("tenant_b", bundle_id, payload_a, registry_a)),
            (jobs_a.get_job, ("tenant_b", job_a["job_id"])),
            (jobs_a.create_job, ("tenant_b", {"Idempotency-Key": "tenant-b-key-0001"}, job_payload)),
        ]
        for fn, args in attempts:
            with self.subTest(fn=fn.__name__):
                error = self.assertContractError(404, "not_found", fn, *args)
                self.assertEqual(error.details, {})

    def test_unapproved_and_unbound_access_rejected(self):
        store, jobs, snap, payload, registry = self._fixture()
        entry = {"snapshot_id": snap["snapshot_id"], "snapshot_hash": snap["snapshot_hash"]}
        self.assertContractError(
            409,
            "approval_required",
            jobs.create_job,
            "tenant_a",
            {"Idempotency-Key": "pending-key-0001"},
            entry,
        )
        store.issue_approval("tenant_a", snap["snapshot_id"])
        self.assertContractError(
            409,
            "snapshot_hash_mismatch",
            jobs.create_job,
            "tenant_a",
            {"Idempotency-Key": "bad-hash-key-0001"},
            {"snapshot_id": snap["snapshot_id"], "snapshot_hash": "sha256:" + "0" * 64},
        )
        changed = copy.deepcopy(payload)
        changed["bundle"]["body"] = "変更しました。"
        new_snap = store.create_revision("tenant_a", snap["bundle_id"], changed, registry)
        self.assertContractError(
            409,
            "snapshot_superseded",
            jobs.create_job,
            "tenant_a",
            {"Idempotency-Key": "old-snap-key-0001"},
            entry,
        )
        self.assertContractError(
            409,
            "approval_required",
            jobs.create_job,
            "tenant_a",
            {"Idempotency-Key": "new-snap-key-0001"},
            {"snapshot_id": new_snap["snapshot_id"], "snapshot_hash": new_snap["snapshot_hash"]},
        )
        self.assertContractError(
            403,
            "self_approval_forbidden",
            store.issue_approval,
            "tenant_a",
            new_snap["snapshot_id"],
            approver_id="same-user",
            author_id="same-user",
        )

    def test_spoofed_identity_fields_rejected_everywhere(self):
        payload = {
            "bundle": copy.deepcopy(self.valid[0]["bundle"]),
            "targets": copy.deepcopy(self.valid[0]["targets"]),
        }
        registry = build_media_registry(payload)
        with_tenant = copy.deepcopy(payload)
        with_tenant["tenant_id"] = "tenant_b"
        self.assertContractError(
            422, "identity_field_forbidden", validate_bundle_write_request, with_tenant, registry, "tenant_a"
        )
        nested = copy.deepcopy(payload)
        nested["bundle"]["actor_id"] = "spoofed"
        self.assertContractError(
            422, "identity_field_forbidden", validate_bundle_write_request, nested, registry, "tenant_a"
        )
        media_req = {
            "kind": "image",
            "content_type": "image/jpeg",
            "byte_size": 10,
            "sha256": "sha256:" + "a" * 64,
            "tenant_id": "tenant_b",
        }
        self.assertContractError(422, "identity_field_forbidden", validate_media_upload_request, media_req)

        store, jobs, snap, payload, registry = self._fixture()
        store.issue_approval("tenant_a", snap["snapshot_id"])
        job_request = {
            "snapshot_id": snap["snapshot_id"],
            "snapshot_hash": snap["snapshot_hash"],
            "tenant_id": "tenant_b",
        }
        error = self.assertContractError(
            422,
            "identity_field_forbidden",
            jobs.create_job,
            "tenant_a",
            {"Idempotency-Key": "spoof-key-0001"},
            job_request,
        )
        self.assertEqual(error.details.get("fields"), ["tenant_id"])


if __name__ == "__main__":
    unittest.main()
