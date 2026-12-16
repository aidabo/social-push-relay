"""Executable reference model for the Push Relay v1 contract.

This module is test/contract tooling, not the production implementation. It encodes the
normative rules from docs/contract/ (canonical snapshot hashing, validation, approval and
idempotency decisions) so the contract tests can assert that the documents, OpenAPI, and
JSON Schema agree and that the decision tables are unambiguous.

Dependencies: jsonschema, PyYAML (see requirements-dev.txt).
"""

from __future__ import annotations

import copy
import datetime
import hashlib
import json
import re
import time
from pathlib import Path

import yaml
from jsonschema import Draft202012Validator

REPO_ROOT = Path(__file__).resolve().parents[2]
CONTRACT_DIR = REPO_ROOT / "docs" / "contract"

SNAPSHOT_DOMAIN = "social-push-relay/snapshot/v1\n"
SNAPSHOT_SCHEMA_VERSION = "1.0"


def load_json(path: Path):
    return json.loads(path.read_text(encoding="utf-8"))


LIMITS = load_json(CONTRACT_DIR / "limits.v1.json")
BUNDLE_SCHEMA = load_json(CONTRACT_DIR / "content-bundle.v1.schema.json")
ERRORS = load_json(CONTRACT_DIR / "errors.v1.json")
OPENAPI = yaml.safe_load((CONTRACT_DIR / "openapi.v1.yaml").read_text(encoding="utf-8"))
EXTERNAL_SCHEMAS = {
    "./content-bundle.v1.schema.json": BUNDLE_SCHEMA,
}


def utc_now() -> str:
    return datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _pointer(doc, ref: str):
    assert ref.startswith("#/"), ref
    cur = doc
    for raw in ref[2:].split("/"):
        part = raw.replace("~1", "/").replace("~0", "~")
        cur = cur[part]
    return cur


def expand_schema(node, base_doc=None):
    """Inline local and external $refs so jsonschema can validate examples without a registry."""
    if base_doc is None:
        base_doc = OPENAPI
    if isinstance(node, dict):
        if "$ref" in node:
            ref = node["$ref"]
            if ref.startswith("#/"):
                return expand_schema(_pointer(base_doc, ref), base_doc)
            if ref in EXTERNAL_SCHEMAS:
                ext = EXTERNAL_SCHEMAS[ref]
                return expand_schema(ext, ext)
            raise KeyError(f"unresolvable $ref: {ref}")
        out = {}
        for key, value in node.items():
            if key in {
                "example",
                "examples",
                "discriminator",
                "xml",
                "externalDocs",
                "writeOnly",
                "deprecated",
                "$id",
            }:
                continue
            out[key] = expand_schema(value, base_doc)
        return out
    if isinstance(node, list):
        return [expand_schema(item, base_doc) for item in node]
    return node


def openapi_schema(name: str):
    return expand_schema({"$ref": f"#/components/schemas/{name}"})


def validate_schema(instance, schema):
    validator = Draft202012Validator(schema)
    return sorted(validator.iter_errors(instance), key=lambda e: list(e.absolute_path))


def path_str(path) -> str:
    return ".".join(str(p) for p in path)


class ContractError(Exception):
    def __init__(self, status: int, code: str, details=None, message: str | None = None):
        self.status = status
        self.code = code
        self.details = details or {}
        registry = ERRORS["codes"].get(code)
        if registry is not None:
            assert registry["http_status"] == status, (code, status, registry["http_status"])
        default_message = registry["description"] if registry else code
        self.safe_message = (message or default_message)[:500]
        super().__init__(f"{status} {code}: {self.details}")

    def envelope(self, request_id: str = "req_01hxerror0001") -> dict:
        error = {
            "code": self.code,
            "message": self.safe_message,
            "request_id": request_id,
        }
        if self.details:
            error["details"] = self.details
        return {"error": error}


IDENTITY_FIELDS = {"tenant_id", "actor_id"}


def reject_identity_fields(value) -> None:
    found = []

    def walk(node):
        if isinstance(node, dict):
            for key, child in node.items():
                if key in IDENTITY_FIELDS:
                    found.append(key)
                walk(child)
        elif isinstance(node, list):
            for item in node:
                walk(item)

    walk(value)
    if found:
        raise ContractError(
            422,
            "identity_field_forbidden",
            {"fields": sorted(set(found))},
        )


_FIELD_TO_LIMIT = {
    "body": "content_bundle.body_max_chars",
    "title": "content_bundle.title_max_chars",
    "locale": "content_bundle.locale_max_chars",
    "links": "content_bundle.links_max_items",
    "url": "content_bundle.link_url_max_chars",
    "label": "content_bundle.link_label_max_chars",
    "media": "content_bundle.media_max_items",
    "alt_text": "content_bundle.alt_text_max_chars",
    "caption": "content_bundle.caption_max_chars",
    "media_ids": "content_bundle.channel_override_media_ids_max_items",
    "targets": "targets.max_items",
}


def _limit_name_for(path_parts) -> str:
    parts = [str(p) for p in path_parts]
    if "channel_overrides" in parts:
        for name in ("media_ids", "body", "title", "links"):
            if name in parts:
                return _FIELD_TO_LIMIT[name]
    if "links" in parts or "url" in parts or "label" in parts:
        for name in ("url", "label", "links"):
            if name in parts:
                return _FIELD_TO_LIMIT[name]
    for part in reversed(parts):
        if part in _FIELD_TO_LIMIT:
            return _FIELD_TO_LIMIT[part]
    return "content_bundle"


def _map_bundle_schema_error(error) -> ContractError:
    path = list(error.absolute_path)
    field = path_str(path) or "$"
    if path and str(path[-1]) == "schema_version" and error.validator in {"const", "enum"}:
        return ContractError(422, "unsupported_schema_version", {"field": field})
    if error.validator in {"maxLength", "maxItems", "maximum"}:
        return ContractError(
            413,
            "bundle_limit_exceeded",
            {
                "field": field,
                "limit": _limit_name_for(path),
                "max": error.validator_value,
            },
        )
    return ContractError(422, "validation_error", {"field": field})


def _allowed_content_types(kind: str):
    return LIMITS["media"][kind]["content_types"]


def validate_media_upload_request(payload) -> dict:
    reject_identity_fields(payload)
    errors = validate_schema(payload, openapi_schema("MediaUploadRequest"))
    if errors:
        mapped = []
        for error in errors:
            path = list(error.absolute_path)
            field = path_str(path) or "$"
            if path and str(path[-1]) == "content_type" and error.validator == "enum":
                mapped.append(ContractError(422, "unsupported_media_type", {"field": field}))
            elif error.validator == "maximum":
                mapped.append(
                    ContractError(
                        413,
                        "media_too_large",
                        {"field": field, "limit": "media.video.max_bytes", "max": error.validator_value},
                    )
                )
            else:
                mapped.append(ContractError(422, "validation_error", {"field": field}))
        for item in mapped:
            if item.status == 413:
                raise item
        raise mapped[0]
    kind = payload["kind"]
    if payload["content_type"] not in _allowed_content_types(kind):
        raise ContractError(
            422,
            "unsupported_media_type",
            {"field": "content_type"},
        )
    max_bytes = LIMITS["media"][kind]["max_bytes"]
    if payload["byte_size"] > max_bytes:
        raise ContractError(
            413,
            "media_too_large",
            {"limit": f"media.{kind}.max_bytes", "max": max_bytes, "actual": payload["byte_size"]},
        )
    return copy.deepcopy(payload)


def validate_uploaded_content(declared: dict, content_type: str, body: bytes) -> dict:
    kind = declared["kind"]
    if content_type != declared["content_type"] or content_type not in _allowed_content_types(kind):
        raise ContractError(
            422,
            "unsupported_media_type",
            {"field": "Content-Type"},
        )
    max_bytes = LIMITS["media"][kind]["max_bytes"]
    if len(body) > max_bytes:
        raise ContractError(
            413,
            "media_too_large",
            {"limit": f"media.{kind}.max_bytes", "max": max_bytes, "actual": len(body)},
        )
    if len(body) != declared["byte_size"]:
        raise ContractError(
            422,
            "media_size_mismatch",
            {"expected": declared["byte_size"], "actual": len(body)},
        )
    digest = "sha256:" + hashlib.sha256(body).hexdigest()
    if digest != declared["sha256"]:
        raise ContractError(
            422,
            "media_digest_mismatch",
            {"field": "sha256"},
        )
    return {
        "media_id": declared.get("media_id"),
        "kind": kind,
        "content_type": content_type,
        "byte_size": len(body),
        "sha256": digest,
        "status": "ready",
    }


def validate_bundle_write_request(payload, media_registry: dict, tenant_id: str) -> dict:
    """Validate {bundle, targets} and return normalized bundle, targets, resolved media."""
    reject_identity_fields(payload)
    errors = validate_schema(payload, openapi_schema("BundleWriteRequest"))
    if errors:
        mapped = [_map_bundle_schema_error(error) for error in errors]
        for item in mapped:
            if item.code == "unsupported_schema_version":
                raise item
        for item in mapped:
            if item.status == 413:
                raise item
        raise mapped[0]

    bundle = copy.deepcopy(payload["bundle"])
    targets = copy.deepcopy(payload["targets"])

    channels = [t["channel"] for t in targets]
    if len(channels) != len(set(channels)):
        raise ContractError(422, "validation_error", {"field": "targets", "reason": "duplicate_channel"})

    media_refs = bundle.get("media", [])
    media_ids = [m["media_id"] for m in media_refs]
    if len(media_ids) != len(set(media_ids)):
        raise ContractError(422, "validation_error", {"field": "bundle.media", "reason": "duplicate_media_id"})

    resolved = []
    for index, ref in enumerate(media_refs):
        record = media_registry.get((tenant_id, ref["media_id"]))
        if record is None:
            # Missing and other-tenant media are indistinguishable (404).
            raise ContractError(404, "not_found")
        if record.get("status") != "ready":
            raise ContractError(
                422,
                "media_not_ready",
                {"field": f"bundle.media.{index}.media_id", "status": record.get("status")},
            )
        if record.get("kind") != ref["kind"]:
            raise ContractError(
                422,
                "validation_error",
                {"field": f"bundle.media.{index}.kind", "reason": "media_kind_mismatch"},
            )
        if record.get("content_type") not in _allowed_content_types(record["kind"]):
            raise ContractError(
                422,
                "unsupported_media_type",
                {"field": f"bundle.media.{index}.media_id"},
            )
        resolved.append(
            {
                "media_id": record["media_id"],
                "kind": record["kind"],
                "content_type": record["content_type"],
                "byte_size": record["byte_size"],
                "sha256": record["sha256"],
            }
        )

    limits = LIMITS["content_bundle"]
    images = sum(1 for m in resolved if m["kind"] == "image")
    videos = sum(1 for m in resolved if m["kind"] == "video")
    if images > limits["images_max_items"]:
        raise ContractError(
            413,
            "bundle_limit_exceeded",
            {"limit": "content_bundle.images_max_items", "max": limits["images_max_items"], "actual": images},
        )
    if videos > limits["videos_max_items"]:
        raise ContractError(
            413,
            "bundle_limit_exceeded",
            {"limit": "content_bundle.videos_max_items", "max": limits["videos_max_items"], "actual": videos},
        )
    total_bytes = sum(m["byte_size"] for m in resolved)
    if total_bytes > limits["media_total_max_bytes"]:
        raise ContractError(
            413,
            "bundle_limit_exceeded",
            {
                "limit": "content_bundle.media_total_max_bytes",
                "max": limits["media_total_max_bytes"],
                "actual": total_bytes,
            },
        )

    media_id_set = set(media_ids)
    for channel, override in (bundle.get("channel_overrides") or {}).items():
        for media_id in override.get("media_ids", []):
            if media_id not in media_id_set:
                raise ContractError(
                    422,
                    "validation_error",
                    {
                        "field": f"bundle.channel_overrides.{channel}.media_ids",
                        "reason": "media_not_in_bundle",
                    },
                )

    targets.sort(key=lambda t: (t["channel"], t["account_id"]))
    resolved.sort(key=lambda m: m["media_id"])
    return {"bundle": bundle, "targets": targets, "media": resolved}


def canonical_json(value) -> str:
    """RFC 8785-subset canonical JSON: sorted ASCII keys, UTF-8, no insignificant whitespace.

    v1 snapshot documents contain only strings, integers, booleans, arrays, and objects with
    ASCII keys; no floating point values are permitted in hashed documents.
    """
    return json.dumps(
        value,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
        allow_nan=False,
    )


def _assert_ascii_keys(value) -> None:
    if isinstance(value, dict):
        for key, child in value.items():
            if not isinstance(key, str) or not key.isascii():
                raise ContractError(
                    422,
                    "validation_error",
                    {"field": "keys", "reason": "ascii_keys_required"},
                )
            _assert_ascii_keys(child)
    elif isinstance(value, list):
        for item in value:
            _assert_ascii_keys(item)


def snapshot_document(bundle: dict, resolved_media: list, targets: list) -> dict:
    _assert_ascii_keys(bundle)
    media = [
        {
            "media_id": item["media_id"],
            "kind": item["kind"],
            "content_type": item["content_type"],
            "byte_size": item["byte_size"],
            "sha256": item["sha256"],
        }
        for item in resolved_media
    ]
    media.sort(key=lambda m: m["media_id"])
    norm_targets = [
        {"channel": t["channel"], "account_id": t["account_id"]} for t in targets
    ]
    norm_targets.sort(key=lambda t: (t["channel"], t["account_id"]))
    return {
        "snapshot_schema_version": SNAPSHOT_SCHEMA_VERSION,
        "bundle": copy.deepcopy(bundle),
        "media": media,
        "targets": norm_targets,
    }


def compute_snapshot_hash(bundle: dict, resolved_media: list, targets: list) -> str:
    document = snapshot_document(bundle, resolved_media, targets)
    payload = SNAPSHOT_DOMAIN.encode("utf-8") + canonical_json(document).encode("utf-8")
    return "sha256:" + hashlib.sha256(payload).hexdigest()


class BundleStore:
    """Reference model of immutable snapshots and approval state."""

    def __init__(self):
        self.bundles: dict[str, dict] = {}
        self.snapshots: dict[str, dict] = {}
        self._seq = {"bdl": 0, "snp": 0, "apr": 0}

    def _next(self, prefix: str) -> str:
        self._seq[prefix] += 1
        return f"{prefix}_{self._seq[prefix]:08d}"

    def _view(self, record: dict) -> dict:
        view = {
            "snapshot_id": record["snapshot_id"],
            "bundle_id": record["bundle_id"],
            "revision": record["revision"],
            "snapshot_hash": record["snapshot_hash"],
            "snapshot_schema_version": record["snapshot_schema_version"],
            "approval_status": record["approval_status"],
            "targets": copy.deepcopy(record["targets"]),
            "media": copy.deepcopy(record["media"]),
            "bundle": copy.deepcopy(record["bundle"]),
            "created_at": record["created_at"],
        }
        if record.get("approval_id"):
            view["approval_id"] = record["approval_id"]
        return view

    def _store_snapshot(
        self,
        tenant_id: str,
        bundle_id: str,
        revision: int,
        validated: dict,
        created_at: str,
    ) -> dict:
        snapshot_id = self._next("snp")
        snapshot_hash = compute_snapshot_hash(
            validated["bundle"], validated["media"], validated["targets"]
        )
        record = {
            "tenant_id": tenant_id,
            "snapshot_id": snapshot_id,
            "bundle_id": bundle_id,
            "revision": revision,
            "snapshot_hash": snapshot_hash,
            "snapshot_schema_version": SNAPSHOT_SCHEMA_VERSION,
            "approval_status": "pending",
            "targets": copy.deepcopy(validated["targets"]),
            "media": copy.deepcopy(validated["media"]),
            "bundle": copy.deepcopy(validated["bundle"]),
            "created_at": created_at,
        }
        self.snapshots[snapshot_id] = record
        return record

    def create_bundle(self, tenant_id: str, payload, media_registry: dict) -> dict:
        validated = validate_bundle_write_request(payload, media_registry, tenant_id)
        bundle_id = self._next("bdl")
        created_at = utc_now()
        bundle = {
            "bundle_id": bundle_id,
            "tenant_id": tenant_id,
            "created_at": created_at,
            "snapshot_ids": [],
        }
        self.bundles[bundle_id] = bundle
        record = self._store_snapshot(tenant_id, bundle_id, 1, validated, created_at)
        bundle["snapshot_ids"].append(record["snapshot_id"])
        return self._view(record)

    def create_revision(self, tenant_id: str, bundle_id: str, payload, media_registry: dict) -> dict:
        bundle = self.bundles.get(bundle_id)
        if bundle is None or bundle["tenant_id"] != tenant_id:
            raise ContractError(404, "not_found")
        validated = validate_bundle_write_request(payload, media_registry, tenant_id)
        for snapshot_id in bundle["snapshot_ids"]:
            old = self.snapshots[snapshot_id]
            if old["approval_status"] in {"approved", "pending"}:
                old["approval_status"] = "superseded"
        revision = self.snapshots[bundle["snapshot_ids"][-1]]["revision"] + 1
        record = self._store_snapshot(tenant_id, bundle_id, revision, validated, utc_now())
        bundle["snapshot_ids"].append(record["snapshot_id"])
        return self._view(record)

    def issue_approval(
        self,
        tenant_id: str,
        snapshot_id: str,
        approver_id: str | None = None,
        author_id: str | None = None,
    ) -> str:
        record = self.snapshots.get(snapshot_id)
        if record is None or record["tenant_id"] != tenant_id:
            raise ContractError(404, "not_found")
        if record["approval_status"] == "superseded":
            raise ContractError(409, "snapshot_superseded")
        if author_id is not None and approver_id == author_id:
            raise ContractError(403, "self_approval_forbidden")
        approval_id = self._next("apr")
        record["approval_id"] = approval_id
        record["approval_status"] = "approved"
        return approval_id

    def reject_snapshot(self, tenant_id: str, snapshot_id: str) -> None:
        record = self.snapshots.get(snapshot_id)
        if record is None or record["tenant_id"] != tenant_id:
            raise ContractError(404, "not_found")
        if record["approval_status"] != "pending":
            raise ContractError(
                409,
                "approval_required",
                {"approval_status": record["approval_status"]},
            )
        record["approval_status"] = "rejected"

    def patch_snapshot(self, tenant_id: str, snapshot_id: str) -> None:
        record = self.snapshots.get(snapshot_id)
        if record is None or record["tenant_id"] != tenant_id:
            raise ContractError(404, "not_found")
        raise ContractError(409, "snapshot_immutable")

    def get_snapshot(self, tenant_id: str, snapshot_id: str) -> dict:
        record = self.snapshots.get(snapshot_id)
        if record is None or record["tenant_id"] != tenant_id:
            raise ContractError(404, "not_found")
        return self._view(record)

    def get_bundle(self, tenant_id: str, bundle_id: str) -> dict:
        bundle = self.bundles.get(bundle_id)
        if bundle is None or bundle["tenant_id"] != tenant_id:
            raise ContractError(404, "not_found")
        latest = self.snapshots[bundle["snapshot_ids"][-1]]
        return {
            "bundle_id": bundle_id,
            "latest_snapshot_id": latest["snapshot_id"],
            "latest_snapshot_hash": latest["snapshot_hash"],
            "latest_approval_status": latest["approval_status"],
            "latest_revision": latest["revision"],
            "created_at": bundle["created_at"],
        }


_IDEMPOTENCY_RE = re.compile(LIMITS["idempotency_key"]["pattern"])

CHILD_STATUSES = (
    "pending",
    "running",
    "succeeded",
    "failed",
    "expired",
    "canceled",
    "unknown",
)


def aggregate_parent_status(child_statuses: list) -> str:
    """Deterministic parent job status aggregation (docs/contract/job-status.md)."""
    if not child_statuses:
        raise ValueError("child_statuses must not be empty")
    if all(status == child_statuses[0] for status in child_statuses):
        return child_statuses[0]
    if any(status in ("pending", "running") for status in child_statuses):
        return "running"
    # All children are terminal and mixed.
    if "unknown" in child_statuses:
        return "unknown"
    if "succeeded" in child_statuses:
        return "partially_succeeded"
    if "failed" in child_statuses:
        return "failed"
    if "canceled" in child_statuses:
        return "canceled"
    return "expired"


class JobService:
    """Reference model of push job creation, approval binding and idempotency."""

    def __init__(self, bundles: BundleStore):
        self.bundles = bundles
        self.idempotency: dict[tuple[str, str], dict] = {}
        self.jobs: dict[str, dict] = {}
        self.used_approvals: set[tuple[str, str, str]] = set()
        self._seq = {"job": 0, "chd": 0}

    def _next(self, prefix: str) -> str:
        self._seq[prefix] += 1
        return f"{prefix}_{self._seq[prefix]:08d}"

    @staticmethod
    def _header(headers: dict, name: str):
        for key, value in (headers or {}).items():
            if str(key).lower() == name.lower():
                return value
        return None

    def create_job(self, tenant_id: str, headers: dict, payload) -> dict:
        reject_identity_fields(payload)
        key = self._header(headers, "Idempotency-Key")
        if (
            not isinstance(key, str)
            or not (LIMITS["idempotency_key"]["min_length"] <= len(key) <= LIMITS["idempotency_key"]["max_length"])
            or not _IDEMPOTENCY_RE.match(key)
        ):
            raise ContractError(422, "validation_error", {"field": "Idempotency-Key"})

        errors = validate_schema(payload, openapi_schema("CreateJobRequest"))
        if errors:
            raise ContractError(
                422,
                "validation_error",
                {"field": path_str(errors[0].absolute_path) or "$"},
            )

        snapshot = self.bundles.get_snapshot(tenant_id, payload["snapshot_id"])
        if payload["snapshot_hash"] != snapshot["snapshot_hash"]:
            raise ContractError(409, "snapshot_hash_mismatch")

        fingerprint = snapshot["snapshot_hash"]
        existing = self.idempotency.get((tenant_id, key))
        if existing is not None:
            if existing["fingerprint"] != fingerprint:
                raise ContractError(409, "idempotency_key_conflict")
            job = copy.deepcopy(self.jobs[existing["job_id"]]["public"])
            return {"job": job, "replayed": True}

        if snapshot["approval_status"] == "superseded":
            raise ContractError(409, "snapshot_superseded")
        if snapshot["approval_status"] != "approved":
            raise ContractError(
                409,
                "approval_required",
                {"approval_status": snapshot["approval_status"]},
            )
        approval_id = snapshot.get("approval_id")
        if not approval_id:
            raise ContractError(409, "approval_required")

        for target in snapshot["targets"]:
            if (tenant_id, approval_id, target["channel"]) in self.used_approvals:
                raise ContractError(
                    409,
                    "approval_already_used",
                    {"channel": target["channel"]},
                )

        now = utc_now()
        job_id = self._next("job")
        children = []
        for target in snapshot["targets"]:
            child_id = self._next("chd")
            children.append(
                {
                    "child_job_id": child_id,
                    "channel": target["channel"],
                    "account_id": target["account_id"],
                    "status": "pending",
                    "attempts": 0,
                    "created_at": now,
                    "updated_at": now,
                }
            )
            self.used_approvals.add((tenant_id, approval_id, target["channel"]))
        public = {
            "job_id": job_id,
            "snapshot_id": snapshot["snapshot_id"],
            "snapshot_hash": snapshot["snapshot_hash"],
            "approval_id": approval_id,
            "status": "pending",
            "children": children,
            "created_at": now,
            "updated_at": now,
        }
        self.jobs[job_id] = {
            "tenant_id": tenant_id,
            "fingerprint": fingerprint,
            "public": public,
        }
        # Persisting the idempotency record and job happens atomically with job creation.
        self.idempotency[(tenant_id, key)] = {
            "fingerprint": fingerprint,
            "job_id": job_id,
        }
        return {"job": copy.deepcopy(public), "replayed": False}

    def update_child(
        self,
        tenant_id: str,
        job_id: str,
        child_job_id: str,
        status: str,
        *,
        external_id: str | None = None,
        external_url: str | None = None,
        error: dict | None = None,
        unknown_reason: str | None = None,
        attempts: int | None = None,
    ) -> dict:
        record = self.jobs.get(job_id)
        if record is None or record["tenant_id"] != tenant_id:
            raise ContractError(404, "not_found")
        public = record["public"]
        target_child = None
        for child in public["children"]:
            if child["child_job_id"] == child_job_id:
                target_child = child
                break
        if target_child is None:
            raise ContractError(404, "not_found")
        if status not in CHILD_STATUSES:
            raise ContractError(422, "validation_error", {"field": "status"})
        now = utc_now()
        target_child["status"] = status
        target_child["updated_at"] = now
        if external_id is not None:
            target_child["external_id"] = external_id
        if external_url is not None:
            target_child["external_url"] = external_url
        if error is not None:
            target_child["error"] = error
        if unknown_reason is not None:
            target_child["unknown_reason"] = unknown_reason
        if attempts is not None:
            target_child["attempts"] = attempts
        public["status"] = aggregate_parent_status(
            [child["status"] for child in public["children"]]
        )
        public["updated_at"] = now
        return copy.deepcopy(public)

    def get_job(self, tenant_id: str, job_id: str) -> dict:
        record = self.jobs.get(job_id)
        if record is None or record["tenant_id"] != tenant_id:
            raise ContractError(404, "not_found")
        return copy.deepcopy(record["public"])

    def list_jobs(self, tenant_id: str, status: str | None = None, snapshot_id: str | None = None) -> list:
        items = []
        for record in self.jobs.values():
            if record["tenant_id"] != tenant_id:
                continue
            public = record["public"]
            if status is not None and public["status"] != status:
                continue
            if snapshot_id is not None and public["snapshot_id"] != snapshot_id:
                continue
            items.append(copy.deepcopy(public))
        return items


class AuthModel:
    """Reference model of tenant-scoped client credentials, bearer tokens, and upload tokens."""

    def __init__(self, clients: dict | None = None):
        self.clients = clients or {}
        self.tokens: dict[str, dict] = {}
        self.upload_tokens: dict[str, dict] = {}
        self._seq = 0

    @staticmethod
    def _header(headers: dict, name: str):
        for key, value in (headers or {}).items():
            if str(key).lower() == name.lower():
                return value
        return None

    def issue_token(self, client_id: str, client_secret: str, now: float | None = None) -> dict:
        now = time.time() if now is None else now
        client = self.clients.get(client_id)
        if not client or client.get("disabled") or client.get("client_secret") != client_secret:
            raise ContractError(401, "invalid_client")
        ttl = min(client.get("ttl_seconds", 900), LIMITS["auth"]["access_token_max_ttl_seconds"])
        self._seq += 1
        token = f"tok_{client_id}_{self._seq:08d}"
        self.tokens[token] = {
            "tenant_id": client["tenant_id"],
            "client_id": client_id,
            "expires_at": now + ttl,
        }
        return {"access_token": token, "token_type": "Bearer", "expires_in": ttl}

    def authenticate(self, headers: dict, now: float | None = None) -> str:
        now = time.time() if now is None else now
        auth = self._header(headers, "Authorization")
        if not isinstance(auth, str) or not auth.startswith("Bearer "):
            raise ContractError(401, "unauthenticated")
        token = auth[len("Bearer ") :].strip()
        record = self.tokens.get(token)
        if record is None or record.get("revoked") or record["expires_at"] <= now:
            raise ContractError(401, "unauthenticated")
        return record["tenant_id"]

    @staticmethod
    def require_same_tenant(caller_tenant: str, resource_tenant: str) -> None:
        if caller_tenant != resource_tenant:
            raise ContractError(404, "not_found")

    def issue_upload_token(
        self,
        *,
        tenant_id: str,
        upload_id: str,
        media_id: str,
        kind: str,
        content_type: str,
        byte_size: int,
        sha256: str,
        ttl: int | None = None,
        now: float | None = None,
    ) -> dict:
        now = time.time() if now is None else now
        max_ttl = LIMITS["auth"]["upload_token_max_ttl_seconds"]
        ttl = min(ttl or max_ttl, max_ttl)
        self._seq += 1
        token = f"upt_{upload_id}_{self._seq:08d}"
        self.upload_tokens[token] = {
            "tenant_id": tenant_id,
            "upload_id": upload_id,
            "media_id": media_id,
            "kind": kind,
            "content_type": content_type,
            "byte_size": byte_size,
            "sha256": sha256,
            "expires_at": now + ttl,
            "used": False,
        }
        return {"upload_token": token, "expires_at": now + ttl}

    def authenticate_upload(
        self, headers: dict, upload_id: str, now: float | None = None
    ) -> dict:
        now = time.time() if now is None else now
        auth = self._header(headers, "Authorization")
        if not isinstance(auth, str) or not auth.startswith("Bearer "):
            raise ContractError(401, "unauthenticated")
        token = auth[len("Bearer ") :].strip()
        claim = self.upload_tokens.get(token)
        if claim is None or claim["expires_at"] <= now:
            raise ContractError(401, "unauthenticated")
        if claim["upload_id"] != upload_id:
            raise ContractError(404, "not_found")
        if claim["used"]:
            raise ContractError(409, "upload_already_completed")
        return claim
