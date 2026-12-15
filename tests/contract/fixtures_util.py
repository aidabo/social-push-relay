"""Fixture helpers shared by the contract tests."""

from __future__ import annotations

import copy
import hashlib
import json
from pathlib import Path

from .contract_model import LIMITS, REPO_ROOT

FIXTURES_DIR = REPO_ROOT / "tests" / "contract" / "fixtures"


def load_fixture(name: str):
    return json.loads((FIXTURES_DIR / name).read_text(encoding="utf-8"))


def default_media_record(media_id: str, kind: str) -> dict:
    if kind == "image":
        content_type = "image/jpeg"
        byte_size = 1024
    elif kind == "video":
        content_type = "video/mp4"
        byte_size = 2048
    else:
        raise ValueError(kind)
    return {
        "media_id": media_id,
        "kind": kind,
        "content_type": content_type,
        "byte_size": byte_size,
        "sha256": "sha256:" + hashlib.sha256(f"fixture:{media_id}".encode()).hexdigest(),
        "status": "ready",
        "width": 1080,
        "height": 1080,
    }


def collect_media_refs(payload_or_bundle: dict) -> dict[str, str]:
    bundle = payload_or_bundle.get("bundle", payload_or_bundle)
    if not isinstance(bundle, dict):
        return {}
    refs = {}
    media = bundle.get("media")
    if isinstance(media, list):
        for item in media:
            if isinstance(item, dict) and isinstance(item.get("media_id"), str):
                kind = item.get("kind")
                if kind in ("image", "video"):
                    refs.setdefault(item["media_id"], kind)
    return refs


def build_media_registry(payload_or_bundle: dict, tenant_id: str = "tenant_a") -> dict:
    registry = {}
    for media_id, kind in collect_media_refs(payload_or_bundle).items():
        registry[(tenant_id, media_id)] = default_media_record(media_id, kind)
    return registry


def apply_media_setup(registry: dict, setup: dict | None, tenant_id: str = "tenant_a") -> dict:
    registry = copy.deepcopy(registry)
    if not setup:
        return registry
    for media_id in setup.get("remove", []):
        registry.pop((tenant_id, media_id), None)
    for media_id in setup.get("tenant_b", []):
        record = registry.pop((tenant_id, media_id), None)
        if record is None:
            record = default_media_record(media_id, "image")
        registry[("tenant_b", media_id)] = record
    for media_id, patch in setup.get("overrides", {}).items():
        key = (tenant_id, media_id)
        if key not in registry:
            registry[key] = default_media_record(media_id, "image")
        registry[key].update(patch)
    return registry


__all__ = [
    "LIMITS",
    "FIXTURES_DIR",
    "load_fixture",
    "default_media_record",
    "collect_media_refs",
    "build_media_registry",
    "apply_media_setup",
]
