import hashlib
import unittest

from .contract_model import (
    LIMITS,
    OPENAPI,
    AuthModel,
    ContractError,
    openapi_schema,
    validate_media_upload_request,
    validate_schema,
    validate_uploaded_content,
)
from .fixtures_util import load_fixture


def sha256_of(data: bytes) -> str:
    return "sha256:" + hashlib.sha256(data).hexdigest()


def upload_request(**overrides):
    payload = {
        "kind": "image",
        "content_type": "image/jpeg",
        "byte_size": 1024,
        "sha256": sha256_of(b"x" * 1024),
    }
    payload.update(overrides)
    return payload


class MediaContractTests(unittest.TestCase):
    def assertContractError(self, status, code, fn, *args, **kwargs):
        with self.assertRaises(ContractError) as ctx:
            fn(*args, **kwargs)
        self.assertEqual(ctx.exception.status, status, ctx.exception)
        self.assertEqual(ctx.exception.code, code, ctx.exception)
        self.assertEqual(validate_schema(ctx.exception.envelope(), openapi_schema("ErrorEnvelope")), [])
        return ctx.exception

    def test_valid_upload_requests(self):
        validate_media_upload_request(upload_request(kind="image", content_type="image/png"))
        validate_media_upload_request(upload_request(kind="image", content_type="image/webp"))
        validate_media_upload_request(upload_request(kind="video", content_type="video/mp4"))
        validate_media_upload_request(upload_request(kind="video", content_type="video/webm"))
        for kind in ("image", "video"):
            max_bytes = LIMITS["media"][kind]["max_bytes"]
            content_type = LIMITS["media"][kind]["content_types"][0]
            validate_media_upload_request(
                upload_request(kind=kind, content_type=content_type, byte_size=max_bytes)
            )

    def test_invalid_upload_requests(self):
        self.assertContractError(
            422,
            "unsupported_media_type",
            validate_media_upload_request,
            upload_request(content_type="video/mp4"),
        )
        self.assertContractError(
            422,
            "unsupported_media_type",
            validate_media_upload_request,
            upload_request(content_type="text/plain"),
        )
        image_over = LIMITS["media"]["image"]["max_bytes"] + 1
        self.assertContractError(
            413,
            "media_too_large",
            validate_media_upload_request,
            upload_request(kind="image", content_type="image/jpeg", byte_size=image_over),
        )
        video_over = LIMITS["media"]["video"]["max_bytes"] + 1
        error = self.assertContractError(
            413,
            "media_too_large",
            validate_media_upload_request,
            upload_request(kind="video", content_type="video/mp4", byte_size=video_over),
        )
        self.assertEqual(error.details.get("limit"), "media.video.max_bytes")
        self.assertContractError(422, "validation_error", validate_media_upload_request, upload_request(byte_size=0))
        self.assertContractError(422, "validation_error", validate_media_upload_request, upload_request(sha256="abc"))
        self.assertContractError(
            422,
            "identity_field_forbidden",
            validate_media_upload_request,
            dict(upload_request(), tenant_id="tenant_b"),
        )

    def test_upload_content_verification(self):
        body = b"media-bytes"
        declared = {
            "media_id": "med_01hximage0001",
            "kind": "image",
            "content_type": "image/jpeg",
            "byte_size": len(body),
            "sha256": sha256_of(body),
        }
        result = validate_uploaded_content(declared, "image/jpeg", body)
        self.assertEqual(result["status"], "ready")
        self.assertEqual(result["sha256"], declared["sha256"])
        self.assertContractError(
            422,
            "unsupported_media_type",
            validate_uploaded_content,
            declared,
            "image/png",
            body,
        )
        self.assertContractError(
            422,
            "media_size_mismatch",
            validate_uploaded_content,
            declared,
            "image/jpeg",
            body + b"!",
        )
        self.assertContractError(
            422,
            "media_digest_mismatch",
            validate_uploaded_content,
            declared,
            "image/jpeg",
            b"wrong-bytes",
        )
        over_max = b"x" * (LIMITS["media"]["image"]["max_bytes"] + 1)
        self.assertContractError(
            413,
            "media_too_large",
            validate_uploaded_content,
            dict(declared, byte_size=len(over_max)),
            "image/jpeg",
            over_max,
        )

    def test_media_openapi_security_and_auth(self):
        paths = OPENAPI["paths"]
        self.assertIsNone(paths["/v1/media/uploads"]["post"].get("security"))
        self.assertIn("clientCredential", OPENAPI["components"]["securitySchemes"])
        # GET media endpoints rely on the global tenant-scoped clientCredential requirement.
        for path, method in [
            ("/v1/media/{media_id}", "get"),
            ("/v1/media/{media_id}/content", "get"),
        ]:
            operation = paths[path][method]
            self.assertNotIn("security", operation)
            self.assertIn("401", operation["responses"])
            self.assertIn("404", operation["responses"])

        upload = paths["/v1/media/uploads/{upload_id}"]["put"]
        self.assertEqual(upload["security"], [{"uploadToken": []}])
        for status in ("200", "401", "404", "409", "410", "413", "422"):
            self.assertIn(status, upload["responses"])

        upload_scheme = OPENAPI["components"]["securitySchemes"]["uploadToken"]["description"]
        client_scheme = OPENAPI["components"]["securitySchemes"]["clientCredential"]["description"]
        self.assertIn(str(LIMITS["auth"]["upload_token_max_ttl_seconds"]), upload_scheme)
        self.assertIn(str(LIMITS["auth"]["access_token_max_ttl_seconds"]), client_scheme)
        self.assertIn("tenant", upload_scheme.lower())
        self.assertIn("tenant", client_scheme.lower())

    def test_media_download_auth_headers_and_no_public_url_fields(self):
        content_response = OPENAPI["paths"]["/v1/media/{media_id}/content"]["get"]["responses"]["200"]
        headers = content_response["headers"]
        self.assertIn("Cache-Control", headers)
        self.assertIn("private, no-store", headers["Cache-Control"]["description"])
        self.assertIn("X-Content-Type-Options", headers)
        self.assertIn("nosniff", headers["X-Content-Type-Options"]["description"])
        self.assertIn("ETag", headers)

        media_object = OPENAPI["components"]["schemas"]["MediaObject"]
        self.assertNotIn("url", media_object["properties"])
        self.assertNotIn("download_url", media_object["properties"])
        self.assertNotIn("tenant_id", media_object["properties"])
        # External media URLs cannot appear in ContentBundle either.
        valid_bundles = load_fixture("valid_bundles.json")["bundles"]
        for entry in valid_bundles:
            for media in entry["bundle"].get("media", []):
                self.assertNotIn("url", media)
                self.assertNotIn("source_url", media)

    def test_upload_token_reference_model(self):
        auth = AuthModel({"client-a": {"tenant_id": "tenant_a", "client_secret": "s3cr3t"}})
        claim = auth.issue_upload_token(
            tenant_id="tenant_a",
            upload_id="upl_01hxupload0001",
            media_id="med_01hximage0001",
            kind="image",
            content_type="image/jpeg",
            byte_size=10,
            sha256="sha256:" + "a" * 64,
            now=1000,
        )
        token = claim["upload_token"]
        headers = {"Authorization": f"Bearer {token}"}
        self.assertEqual(
            auth.authenticate_upload(headers, "upl_01hxupload0001", now=1001)["media_id"],
            "med_01hximage0001",
        )
        self.assertContractError(
            404,
            "not_found",
            auth.authenticate_upload,
            headers,
            "upl_01hxupload9999",
            now=1001,
        )
        self.assertContractError(401, "unauthenticated", auth.authenticate_upload, headers, "upl_01hxupload0001", now=1600)
        # Single-use: marking used rejects replay.
        auth.upload_tokens[token]["used"] = True
        self.assertContractError(
            409,
            "upload_already_completed",
            auth.authenticate_upload,
            headers,
            "upl_01hxupload0001",
            now=1001,
        )
        # Default upload token TTL is capped at the documented maximum.
        claim2 = auth.issue_upload_token(
            tenant_id="tenant_a",
            upload_id="upl_01hxupload0002",
            media_id="med_01hximage0002",
            kind="image",
            content_type="image/jpeg",
            byte_size=10,
            sha256="sha256:" + "a" * 64,
            ttl=99999,
            now=2000,
        )
        self.assertAlmostEqual(claim2["expires_at"], 2000 + LIMITS["auth"]["upload_token_max_ttl_seconds"])


if __name__ == "__main__":
    unittest.main()
