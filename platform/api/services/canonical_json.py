"""Deterministic canonical UTF-8 JSON and candidate identity helpers."""
from __future__ import annotations

import hashlib
import json
import math
from typing import Any


class ContractValidationError(ValueError):
    """Raised when a payload violates the canonical JSON contract."""


CANDIDATE_IDENTITY_DOMAIN = "bms.frustratometer.parent-candidate.v1"


def _check_canonical_value(value: Any, path: str = "$") -> None:
    if value is None or isinstance(value, (str, bool, int)):
        return
    if isinstance(value, float):
        if not math.isfinite(value):
            raise ContractValidationError(f"non-finite number at {path}")
        return
    if isinstance(value, list):
        for index, item in enumerate(value):
            _check_canonical_value(item, f"{path}[{index}]")
        return
    if isinstance(value, dict):
        for key, item in value.items():
            if not isinstance(key, str):
                raise ContractValidationError(f"non-string object key at {path}")
            _check_canonical_value(item, f"{path}.{key}")
        return
    raise ContractValidationError(
        f"unsupported canonical JSON value at {path}: {type(value).__name__}"
    )


def canonical_json_bytes(value: Any) -> bytes:
    """Render the deterministic UTF-8 JSON profile used across BMS contracts."""
    _check_canonical_value(value)
    try:
        return json.dumps(
            value,
            ensure_ascii=False,
            sort_keys=True,
            separators=(",", ":"),
            allow_nan=False,
        ).encode("utf-8")
    except (TypeError, ValueError) as exc:
        raise ContractValidationError(f"value is not canonical JSON: {exc}") from exc


def canonical_json_loads(payload: str | bytes) -> Any:
    """Parse JSON while rejecting duplicate keys and non-finite constants."""
    def reject_duplicates(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
        result: dict[str, Any] = {}
        for key, value in pairs:
            if key in result:
                raise ContractValidationError(f"duplicate JSON object key: {key}")
            result[key] = value
        return result

    def reject_constant(value: str) -> None:
        raise ContractValidationError(f"non-finite JSON number: {value}")

    try:
        value = json.loads(
            payload,
            object_pairs_hook=reject_duplicates,
            parse_constant=reject_constant,
        )
    except ContractValidationError:
        raise
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise ContractValidationError(f"invalid JSON: {exc}") from exc
    _check_canonical_value(value)
    return value


def canonical_sha256(value: Any) -> str:
    return hashlib.sha256(canonical_json_bytes(value)).hexdigest()


def _identity_bytes(*values: str) -> bytes:
    nul = chr(0)
    normalized: list[str] = [CANDIDATE_IDENTITY_DOMAIN]
    for value in values:
        text = str(value).strip()
        if not text or nul in text:
            raise ValueError("candidate identity fields must be non-empty and NUL-free")
        normalized.append(text)
    return nul.join(normalized).encode("utf-8")


def deterministic_candidate_id(
    *,
    parent_job_id: str,
    parent_workflow_id: str,
    producer_stage: str,
    producer_candidate_key: str,
) -> str:
    """Return the deterministic 36-character candidate ID shared across parent artifacts."""
    digest = hashlib.sha256(
        _identity_bytes(
            parent_job_id,
            parent_workflow_id,
            producer_stage,
            producer_candidate_key,
        )
    ).hexdigest()[:32]
    return "-".join(
        (digest[:8], digest[8:12], digest[12:16], digest[16:20], digest[20:])
    )
