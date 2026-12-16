import unittest

from jsonschema import Draft202012Validator

from .contract_model import (
    BUNDLE_SCHEMA,
    ERRORS,
    LIMITS,
    OPENAPI,
    ContractError,
    expand_schema,
    openapi_schema,
    validate_bundle_write_request,
    validate_schema,
)
from .fixtures_util import apply_media_setup, build_media_registry, default_media_record, load_fixture

TARGET_A = [{"channel": "instagram", "account_id": "acc_tenant_a_0001"}]


def payload_for(bundle, targets=None):
    return {"bundle": bundle, "targets": TARGET_A if targets is None else targets}


def minimal_bundle(**overrides):
    bundle = {"schema_version": "1.0", "locale": "ja", "body": "本文"}
    bundle.update(overrides)
    return bundle


class ContentBundleSchemaTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.valid = load_fixture("valid_bundles.json")["bundles"]
        cls.invalid = load_fixture("invalid_bundles.json")["cases"]

    def assertContractError(self, expected_status, expected_code, fn, *args, expected_limit=None, **kwargs):
        with self.assertRaises(ContractError) as ctx:
            fn(*args, **kwargs)
        error = ctx.exception
        self.assertEqual(error.status, expected_status, error)
        self.assertEqual(error.code, expected_code, error)
        if expected_limit is not None:
            self.assertEqual(error.details.get("limit"), expected_limit, error.details)
        # Every error envelope must match the published schema and registry.
        envelope = error.envelope()
        self.assertEqual(validate_schema(envelope, openapi_schema("ErrorEnvelope")), [])
        entry = ERRORS["codes"][expected_code]
        self.assertEqual(entry["http_status"], expected_status)
        return error

    def test_schema_is_valid_draft_2020_12(self):
        Draft202012Validator.check_schema(BUNDLE_SCHEMA)

    def test_limits_match_schema_and_openapi(self):
        props = BUNDLE_SCHEMA["properties"]
        defs = BUNDLE_SCHEMA["$defs"]
        limits = LIMITS["content_bundle"]
        self.assertEqual(props["body"]["maxLength"], limits["body_max_chars"])
        self.assertEqual(props["title"]["maxLength"], limits["title_max_chars"])
        self.assertEqual(props["locale"]["maxLength"], limits["locale_max_chars"])
        self.assertEqual(props["links"]["maxItems"], limits["links_max_items"])
        self.assertEqual(defs["link"]["properties"]["url"]["maxLength"], limits["link_url_max_chars"])
        self.assertEqual(defs["link"]["properties"]["label"]["maxLength"], limits["link_label_max_chars"])
        self.assertEqual(props["media"]["maxItems"], limits["media_max_items"])
        self.assertEqual(defs["mediaRef"]["properties"]["alt_text"]["maxLength"], limits["alt_text_max_chars"])
        self.assertEqual(defs["mediaRef"]["properties"]["caption"]["maxLength"], limits["caption_max_chars"])
        self.assertEqual(
            defs["channelOverride"]["properties"]["media_ids"]["maxItems"],
            limits["channel_override_media_ids_max_items"],
        )
        self.assertEqual(
            len(props["channel_overrides"]["properties"]),
            limits["channel_overrides_max_channels"],
        )

        upload = OPENAPI["components"]["schemas"]["MediaUploadRequest"]
        self.assertEqual(upload["properties"]["byte_size"]["maximum"], LIMITS["media"]["video"]["max_bytes"])
        self.assertEqual(
            set(upload["properties"]["content_type"]["enum"]),
            set(LIMITS["media"]["image"]["content_types"] + LIMITS["media"]["video"]["content_types"]),
        )
        self.assertEqual(
            OPENAPI["components"]["schemas"]["TokenResponse"]["properties"]["expires_in"]["maximum"],
            LIMITS["auth"]["access_token_max_ttl_seconds"],
        )
        self.assertEqual(
            OPENAPI["components"]["schemas"]["BundleWriteRequest"]["properties"]["targets"]["maxItems"],
            LIMITS["targets"]["max_items"],
        )
        idem = OPENAPI["components"]["parameters"]["IdempotencyKey"]["schema"]
        self.assertEqual(idem["maxLength"], LIMITS["idempotency_key"]["max_length"])
        self.assertEqual(idem["pattern"], LIMITS["idempotency_key"]["pattern"])

    def test_valid_bundles_validate(self):
        for entry in self.valid:
            with self.subTest(bundle=entry["name"]):
                payload = payload_for(entry["bundle"], entry["targets"])
                schema_errors = validate_schema(payload, openapi_schema("BundleWriteRequest"))
                self.assertEqual(schema_errors, [])
                validated = validate_bundle_write_request(payload, build_media_registry(payload), "tenant_a")
                self.assertEqual(validated["bundle"], entry["bundle"])
                self.assertEqual(len(validated["media"]), len(entry["bundle"].get("media", [])))
                self.assertEqual(validated["targets"], sorted(entry["targets"], key=lambda t: (t["channel"], t["account_id"])))

    def test_invalid_bundle_cases(self):
        for case in self.invalid:
            with self.subTest(case=case["name"]):
                payload = case["payload"]
                registry = build_media_registry(payload)
                registry = apply_media_setup(registry, case.get("media_setup"))
                self.assertContractError(
                    case["expected_status"],
                    case["expected_code"],
                    validate_bundle_write_request,
                    payload,
                    registry,
                    "tenant_a",
                    expected_limit=case.get("expected_limit"),
                )

    def test_body_at_and_over_limit(self):
        reg = {}
        at_limit = minimal_bundle(body="あ" * LIMITS["content_bundle"]["body_max_chars"])
        validate_bundle_write_request(payload_for(at_limit), reg, "tenant_a")
        over = minimal_bundle(body="あ" * (LIMITS["content_bundle"]["body_max_chars"] + 1))
        self.assertContractError(
            413,
            "bundle_limit_exceeded",
            validate_bundle_write_request,
            payload_for(over),
            reg,
            "tenant_a",
            expected_limit="content_bundle.body_max_chars",
        )

    def test_title_and_text_limits(self):
        reg = {}
        title_max = LIMITS["content_bundle"]["title_max_chars"]
        validate_bundle_write_request(payload_for(minimal_bundle(title="a" * title_max)), reg, "tenant_a")
        self.assertContractError(
            413,
            "bundle_limit_exceeded",
            validate_bundle_write_request,
            payload_for(minimal_bundle(title="a" * (title_max + 1))),
            reg,
            "tenant_a",
            expected_limit="content_bundle.title_max_chars",
        )
        self.assertContractError(
            422,
            "validation_error",
            validate_bundle_write_request,
            payload_for(minimal_bundle(title="   ")),
            reg,
            "tenant_a",
        )

    def test_links_at_and_over_limit(self):
        reg = {}
        max_links = LIMITS["content_bundle"]["links_max_items"]
        links_ok = [{"url": f"https://example.org/{i}/"} for i in range(max_links)]
        validate_bundle_write_request(payload_for(minimal_bundle(links=links_ok)), reg, "tenant_a")
        links_over = [{"url": f"https://example.org/{i}/"} for i in range(max_links + 1)]
        self.assertContractError(
            413,
            "bundle_limit_exceeded",
            validate_bundle_write_request,
            payload_for(minimal_bundle(links=links_over)),
            reg,
            "tenant_a",
            expected_limit="content_bundle.links_max_items",
        )

    def test_link_url_at_and_over_limit(self):
        reg = {}
        max_len = LIMITS["content_bundle"]["link_url_max_chars"]
        prefix = "https://example.org/"
        url_ok = prefix + "a" * (max_len - len(prefix))
        self.assertEqual(len(url_ok), max_len)
        validate_bundle_write_request(payload_for(minimal_bundle(links=[{"url": url_ok}])), reg, "tenant_a")
        url_over = url_ok + "a"
        self.assertContractError(
            413,
            "bundle_limit_exceeded",
            validate_bundle_write_request,
            payload_for(minimal_bundle(links=[{"url": url_over}])),
            reg,
            "tenant_a",
            expected_limit="content_bundle.link_url_max_chars",
        )

    def test_media_limits_at_and_over(self):
        def registry_with(media_refs, overrides=None):
            registry = {}
            for ref in media_refs:
                registry[("tenant_a", ref["media_id"])] = default_media_record(ref["media_id"], ref["kind"])
            for media_id, patch in (overrides or {}).items():
                registry[("tenant_a", media_id)].update(patch)
            return registry

        max_media = LIMITS["content_bundle"]["media_max_items"]
        images_ok = [{"media_id": f"med_image_{i:04d}", "kind": "image"} for i in range(1, max_media + 1)]
        payload_ok = payload_for(minimal_bundle(media=images_ok))
        validate_bundle_write_request(payload_ok, registry_with(images_ok), "tenant_a")
        images_over = [{"media_id": f"med_image_{i:04d}", "kind": "image"} for i in range(1, max_media + 2)]
        self.assertContractError(
            413,
            "bundle_limit_exceeded",
            validate_bundle_write_request,
            payload_for(minimal_bundle(media=images_over)),
            registry_with(images_over),
            "tenant_a",
            expected_limit="content_bundle.media_max_items",
        )

        max_videos = LIMITS["content_bundle"]["videos_max_items"]
        videos_ok = [{"media_id": f"med_video_{i:04d}", "kind": "video"} for i in range(1, max_videos + 1)]
        validate_bundle_write_request(payload_for(minimal_bundle(media=videos_ok)), registry_with(videos_ok), "tenant_a")
        videos_over = [{"media_id": f"med_video_{i:04d}", "kind": "video"} for i in range(1, max_videos + 2)]
        self.assertContractError(
            413,
            "bundle_limit_exceeded",
            validate_bundle_write_request,
            payload_for(minimal_bundle(media=videos_over)),
            registry_with(videos_over),
            "tenant_a",
            expected_limit="content_bundle.videos_max_items",
        )

        # At the total media byte limit succeeds; one byte over fails.
        total_max = LIMITS["content_bundle"]["media_total_max_bytes"]
        per_video = total_max // max_videos
        overrides = {ref["media_id"]: {"byte_size": per_video} for ref in videos_ok}
        overrides[videos_ok[0]["media_id"]]["byte_size"] += total_max - per_video * max_videos
        validate_bundle_write_request(
            payload_for(minimal_bundle(media=videos_ok)), registry_with(videos_ok, overrides), "tenant_a"
        )
        overrides[videos_ok[0]["media_id"]]["byte_size"] += 1
        self.assertContractError(
            413,
            "bundle_limit_exceeded",
            validate_bundle_write_request,
            payload_for(minimal_bundle(media=videos_ok)),
            registry_with(videos_ok, overrides),
            "tenant_a",
            expected_limit="content_bundle.media_total_max_bytes",
        )

    def test_media_text_limits(self):
        ref = {"media_id": "med_image_0001", "kind": "image"}
        registry = {("tenant_a", "med_image_0001"): default_media_record("med_image_0001", "image")}
        limits = LIMITS["content_bundle"]
        ok = dict(ref, alt_text="a" * limits["alt_text_max_chars"], caption="c" * limits["caption_max_chars"])
        validate_bundle_write_request(payload_for(minimal_bundle(media=[ok])), registry, "tenant_a")
        too_long_alt = dict(ref, alt_text="a" * (limits["alt_text_max_chars"] + 1))
        self.assertContractError(
            413,
            "bundle_limit_exceeded",
            validate_bundle_write_request,
            payload_for(minimal_bundle(media=[too_long_alt])),
            registry,
            "tenant_a",
            expected_limit="content_bundle.alt_text_max_chars",
        )
        too_long_caption = dict(ref, caption="c" * (limits["caption_max_chars"] + 1))
        self.assertContractError(
            413,
            "bundle_limit_exceeded",
            validate_bundle_write_request,
            payload_for(minimal_bundle(media=[too_long_caption])),
            registry,
            "tenant_a",
            expected_limit="content_bundle.caption_max_chars",
        )

    def test_media_refs_reject_external_urls(self):
        media_props = BUNDLE_SCHEMA["$defs"]["mediaRef"]["properties"]
        self.assertNotIn("url", media_props)
        self.assertNotIn("source_url", media_props)
        self.assertFalse(BUNDLE_SCHEMA["$defs"]["mediaRef"]["additionalProperties"])

    def test_locale_accepts_bcp47_extensions_and_rejects_invalid_tags(self):
        reg = {}
        accepted = [
            "ja",
            "en",
            "zh-CN",
            "zh-Hans-CN",
            "en-u-ca-gregory",
            "ja-JP-u-ca-japanese",
            "de-CH-1996",
            "es-419",
            "x-private",
            "en-x-private",
            "sr-Latn-RS",
        ]
        for locale in accepted:
            with self.subTest(locale=locale):
                bundle = minimal_bundle(locale=locale)
                self.assertEqual(validate_schema(payload_for(bundle), openapi_schema("BundleWriteRequest")), [])
                validate_bundle_write_request(payload_for(bundle), reg, "tenant_a")
        rejected = [
            "日本語",
            "en_US",
            "a",
            "en-",
            "en--US",
            "en-u",
            "en-toolongsubtag",
            "1en",
        ]
        for locale in rejected:
            with self.subTest(locale=locale):
                bundle = minimal_bundle(locale=locale)
                self.assertContractError(
                    422,
                    "validation_error",
                    validate_bundle_write_request,
                    payload_for(bundle),
                    reg,
                    "tenant_a",
                )

    def test_schema_rejects_non_ascii_object_keys(self):
        reg = {}
        bundle = minimal_bundle()
        bundle["日本語"] = "x"
        self.assertContractError(
            422,
            "validation_error",
            validate_bundle_write_request,
            payload_for(bundle),
            reg,
            "tenant_a",
        )

    def test_schema_version_rejected_when_missing_or_unsupported(self):
        reg = {}
        missing = {"locale": "ja", "body": "本文"}
        self.assertContractError(
            422,
            "validation_error",
            validate_bundle_write_request,
            payload_for(missing),
            reg,
            "tenant_a",
        )
        unknown = minimal_bundle(schema_version="1.1")
        self.assertContractError(
            422,
            "unsupported_schema_version",
            validate_bundle_write_request,
            payload_for(unknown),
            reg,
            "tenant_a",
        )

    def test_identity_fields_not_defined_anywhere_in_bundle_schema(self):
        schema_text = validate_schema(
            {"schema_version": "1.0", "locale": "ja", "body": "本文", "tenant_id": "x"},
            expand_schema({"$ref": "#/components/schemas/ContentBundle"}),
        )
        self.assertTrue(schema_text)


if __name__ == "__main__":
    unittest.main()
