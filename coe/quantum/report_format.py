"""Canonical Phase 4 JSON encoding shared by producers and publishers."""

import hashlib
import json
from math import isfinite


SCHEMA_VERSION = 1


def normalize(value):
    if isinstance(value, float):
        if not isfinite(value):
            raise ValueError("canonical results cannot contain nonfinite floats")
        rounded = round(value, 12)
        return 0 if rounded == 0 else rounded
    if isinstance(value, dict):
        return {key: normalize(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [normalize(item) for item in value]
    return value


def canonical_bytes(results: dict) -> bytes:
    return json.dumps(normalize(results), sort_keys=True, separators=(",", ":"),
                      allow_nan=False).encode("utf-8")


def determinism_hash(results: dict) -> str:
    return hashlib.sha256(canonical_bytes(results)).hexdigest()
