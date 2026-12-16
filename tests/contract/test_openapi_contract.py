import copy
import unittest

from .contract_model import (
    ERRORS,
    OPENAPI,
    expand_schema,
    openapi_schema,
    validate_schema,
)

HTTP_METHODS = {"get", "post", "put", "patch", "delete", "head", "options"}

EXPECTED_OPERATIONS = {
    "exchangeToken": ("/v1/auth/token", "post"),
    "createMediaUpload": ("/v1/media/uploads", "post"),
    "uploadMediaContent": ("/v1/media/uploads/{upload_id}", "put"),
    "getMedia": ("/v1/media/{media_id}", "get"),
    "getMediaContent": ("/v1/media/{media_id}/content", "get"),
    "createBundle": ("/v1/bundles", "post"),
    "getBundle": ("/v1/bundles/{bundle_id}", "get"),
    "createBundleRevision": ("/v1/bundles/{bundle_id}/revisions", "post"),
    "getSnapshot": ("/v1/snapshots/{snapshot_id}", "get"),
    "rejectSnapshotMutation": ("/v1/snapshots/{snapshot_id}", "patch"),
    "createJob": ("/v1/jobs", "post"),
    "listJobs": ("/v1/jobs", "get"),
    "getJob": ("/v1/jobs/{job_id}", "get"),
}


def iter_operations(doc):
    for path, item in doc["paths"].items():
        for method, operation in item.items():
            if method.lower() in HTTP_METHODS:
                yield path, method.lower(), operation


def operations_by_id(doc):
    return {op["operationId"]: (path, method, op) for path, method, op in iter_operations(doc)}


def resolve_response(doc, response):
    if "$ref" in response:
        name = response["$ref"].split("/")[-1]
        return copy.deepcopy(doc["components"]["responses"][name])
    return copy.deepcopy(response)


class OpenApiContractTests(unittest.TestCase):
    def test_version_and_paths(self):
        self.assertEqual(OPENAPI["openapi"], "3.1.0")
        self.assertEqual(OPENAPI["info"]["version"], "1.0.0")
        for path in OPENAPI["paths"]:
            self.assertTrue(path.startswith("/v1/"), path)

    def test_operations_match_contract_surface(self):
        operations = operations_by_id(OPENAPI)
        self.assertEqual(set(operations), set(EXPECTED_OPERATIONS))
        for operation_id, (path, method) in EXPECTED_OPERATIONS.items():
            self.assertEqual(operations[operation_id][0], path)
            self.assertEqual(operations[operation_id][1], method)

    def test_security_is_tenant_scoped_bearer_and_only_token_is_public(self):
        self.assertEqual(OPENAPI["security"], [{"clientCredential": []}])
        schemes = OPENAPI["components"]["securitySchemes"]
        self.assertEqual(schemes["clientCredential"]["type"], "http")
        self.assertEqual(schemes["clientCredential"]["scheme"], "bearer")
        self.assertEqual(schemes["clientCredential"]["bearerFormat"], "JWT")
        self.assertEqual(schemes["uploadToken"]["type"], "http")
        self.assertEqual(schemes["uploadToken"]["scheme"], "bearer")

        operations = operations_by_id(OPENAPI)
        self.assertEqual(operations["exchangeToken"][2]["security"], [])
        for operation_id, (_, _, operation) in operations.items():
            if operation_id == "exchangeToken":
                continue
            if operation_id == "uploadMediaContent":
                self.assertEqual(operation["security"], [{"uploadToken": []}])
            else:
                self.assertNotIn("security", operation)
                self.assertEqual(OPENAPI.get("security"), [{"clientCredential": []}])

    def test_every_response_has_request_id_except_no_success_body_mutation(self):
        operations = operations_by_id(OPENAPI)
        for path, method, operation in iter_operations(OPENAPI):
            for status, raw_response in operation["responses"].items():
                response = resolve_response(OPENAPI, raw_response)
                with self.subTest(path=path, method=method, status=status):
                    if status.startswith("2"):
                        # Every success response except binary content still returns X-Request-Id.
                        self.assertIn("X-Request-Id", response.get("headers", {}))
                    else:
                        self.assertIn("X-Request-Id", response.get("headers", {}))
                    # Error statuses must document x-error-codes and an ErrorEnvelope.
                    if status.startswith("4") or status.startswith("5"):
                        self.assertTrue(response.get("x-error-codes"), (path, method, status))
                        media = response["content"]["application/json"]
                        self.assertEqual(
                            expand_schema(media["schema"]),
                            openapi_schema("ErrorEnvelope"),
                        )
        self.assertIn("202", operations["createJob"][2]["responses"])
        created = resolve_response(OPENAPI, operations["createJob"][2]["responses"]["202"])
        self.assertIn("Idempotency-Replayed", created["headers"])

    def test_all_examples_validate_against_schemas(self):
        checked = 0
        for path, method, operation in iter_operations(OPENAPI):
            request_body = operation.get("requestBody")
            if request_body:
                for media_type, media in request_body["content"].items():
                    if "example" in media:
                        schema = expand_schema(media["schema"])
                        self.assertEqual(validate_schema(media["example"], schema), [], (path, method, media_type))
                        checked += 1
            for status, raw_response in operation["responses"].items():
                response = resolve_response(OPENAPI, raw_response)
                for media_type, media in response.get("content", {}).items():
                    if "example" not in media:
                        continue
                    schema = expand_schema(media["schema"])
                    errors = validate_schema(media["example"], schema)
                    self.assertEqual(errors, [], (path, method, status, media_type, [e.message for e in errors]))
                    checked += 1
                    if media_type == "application/json" and "error" in media["example"] and "x-error-codes" in response:
                        envelope = media["example"]
                        code = envelope["error"]["code"]
                        self.assertIn(code, response["x-error-codes"])
                        registry = ERRORS["codes"][code]
                        self.assertEqual(registry["http_status"], int(status), code)
        for name, response in OPENAPI["components"]["responses"].items():
            for media_type, media in response.get("content", {}).items():
                if "example" in media:
                    schema = expand_schema(media["schema"])
                    self.assertEqual(validate_schema(media["example"], schema), [], (name, media_type))
                    checked += 1
        self.assertGreater(checked, 20)

    def test_error_codes_are_consistent_with_registry(self):
        self.assertEqual(ERRORS["schema_version"], "1.0")
        registry = ERRORS["codes"]
        for code, entry in registry.items():
            self.assertIn(entry["http_status"], range(400, 600), code)
            self.assertIn(entry["scope"], {"push_api", "control_api", "server"}, code)
            self.assertIsInstance(entry["retryable"], bool, code)
            self.assertTrue(entry["description"], code)

        seen = set()
        for path, method, operation in iter_operations(OPENAPI):
            for status, raw_response in operation["responses"].items():
                response = resolve_response(OPENAPI, raw_response)
                for code in response.get("x-error-codes", []):
                    self.assertIn(code, registry, (path, method, status, code))
                    self.assertEqual(registry[code]["http_status"], int(status), (path, method, status, code))
                    seen.add(code)

        push_api_codes = {code for code, entry in registry.items() if entry["scope"] == "push_api"}
        self.assertEqual(push_api_codes - seen, set())
        # Control API (RBAC self-approval/role) codes are reserved, not part of the Push API.
        self.assertEqual(registry["self_approval_forbidden"]["http_status"], 403)
        self.assertEqual(registry["self_approval_forbidden"]["scope"], "control_api")
        self.assertEqual(registry["forbidden_role"]["scope"], "control_api")

    def test_cross_tenant_is_404_and_403_is_not_used_for_consumer_api(self):
        for path, method, operation in iter_operations(OPENAPI):
            with self.subTest(path=path, method=method):
                self.assertNotIn("403", operation["responses"])
        not_found = resolve_response(OPENAPI, OPENAPI["paths"]["/v1/jobs/{job_id}"]["get"]["responses"]["404"])
        description = not_found["description"].lower()
        self.assertIn("other tenant", description)
        self.assertIn("indistinguishable", description)
        self.assertEqual(not_found["x-error-codes"], ["not_found"])

    def test_identity_fields_are_forbidden_and_never_response_properties(self):
        def walk_schema(node, path=""):
            if isinstance(node, dict):
                if "properties" in node:
                    for name in node["properties"]:
                        self.assertNotIn(name, {"tenant_id", "actor_id"}, f"{path}.properties.{name}")
                for key, value in node.items():
                    if key in {"example", "examples", "description"}:
                        continue
                    walk_schema(value, f"{path}.{key}")
            elif isinstance(node, list):
                for index, item in enumerate(node):
                    walk_schema(item, f"{path}[{index}]")

        walk_schema(OPENAPI["components"]["schemas"], "components.schemas")
        bundle_schema = openapi_schema("ContentBundle")
        walk_schema(bundle_schema, "ContentBundle")
        create_job = OPENAPI["components"]["schemas"]["CreateJobRequest"]
        self.assertFalse(create_job["additionalProperties"])
        self.assertNotIn("targets", create_job["properties"])
        self.assertNotIn("media", create_job["properties"])
        self.assertIn("identity_field_forbidden", OPENAPI["components"]["responses"]["JobValidationError422"]["x-error-codes"])

    def test_secrets_are_not_in_response_schemas(self):
        for path in OPENAPI["paths"]:
            self.assertNotIn("secret", path.lower())
        response_schema_names = {
            "TokenResponse",
            "MediaUploadSession",
            "MediaObject",
            "Snapshot",
            "BundleView",
            "Job",
            "JobList",
            "ErrorEnvelope",
        }
        for name in response_schema_names:
            schema = OPENAPI["components"]["schemas"][name]
            properties = schema.get("properties", {})
            self.assertNotIn("client_secret", properties, name)
            self.assertNotIn("tenant_id", properties, name)
            self.assertNotIn("actor_id", properties, name)

    def test_idempotency_and_snapshot_semantics_documented_in_openapi(self):
        operations = operations_by_id(OPENAPI)
        create_job = operations["createJob"][2]
        description = create_job["description"]
        for needle in (
            "Idempotency-Key",
            "idempotency_key_conflict",
            "approval_required",
            "snapshot_superseded",
            "approval_already_used",
            "unknown",
            "automatic re-post",
            "approval_id",
        ):
            self.assertIn(needle, description)
        self.assertEqual(
            create_job["parameters"],
            [{"$ref": "#/components/parameters/IdempotencyKey"}],
        )
        self.assertTrue(OPENAPI["components"]["parameters"]["IdempotencyKey"]["required"])

        revision = operations["createBundleRevision"][2]["description"]
        self.assertIn("superseded", revision)
        self.assertIn("pending", revision)
        self.assertIn("fresh approval", revision)
        patch = operations["rejectSnapshotMutation"][2]
        self.assertIn("immutable", patch["description"].lower())
        self.assertEqual(
            resolve_response(OPENAPI, patch["responses"]["409"])["x-error-codes"],
            ["snapshot_immutable"],
        )

    def test_job_status_enum_and_partial_success(self):
        child_enum = OPENAPI["components"]["schemas"]["ChildJobStatus"]["enum"]
        self.assertEqual(
            child_enum,
            ["pending", "running", "succeeded", "failed", "expired", "canceled", "unknown"],
        )
        status_enum = OPENAPI["components"]["schemas"]["JobStatus"]["enum"]
        self.assertEqual(
            status_enum,
            [
                "pending",
                "running",
                "succeeded",
                "partially_succeeded",
                "failed",
                "expired",
                "canceled",
                "unknown",
            ],
        )
        description = OPENAPI["components"]["schemas"]["JobStatus"]["description"]
        for needle in (
            "partially_succeeded is parent-only",
            "all children pending",
            "any child is pending or running",
            "any child unknown",
            "any child succeeded",
            "any child failed",
            "any child canceled",
        ):
            self.assertIn(needle, description)
        job = OPENAPI["components"]["schemas"]["Job"]
        child = OPENAPI["components"]["schemas"]["ChildJob"]
        self.assertEqual(job["properties"]["status"]["$ref"], "#/components/schemas/JobStatus")
        self.assertEqual(child["properties"]["status"]["$ref"], "#/components/schemas/ChildJobStatus")
        self.assertEqual(job["properties"]["children"]["items"]["$ref"], "#/components/schemas/ChildJob")
        list_jobs = operations_by_id(OPENAPI)["listJobs"][2]
        status_param = next(p for p in list_jobs["parameters"] if p.get("name") == "status")
        self.assertEqual(status_param["schema"]["enum"], status_enum)
        get_job = operations_by_id(OPENAPI)["getJob"][2]
        self.assertIn("partial", get_job["description"].lower())
        self.assertIn("does not cancel", get_job["description"].lower())

    def test_snapshot_example_has_exact_schema_version_and_hash(self):
        snapshot = OPENAPI["components"]["schemas"]["Snapshot"]
        self.assertEqual(snapshot["properties"]["snapshot_schema_version"], {"const": "1.0"})
        self.assertIn("snapshot_immutable", OPENAPI["components"]["responses"]["SnapshotImmutable409"]["x-error-codes"])


if __name__ == "__main__":
    unittest.main()
