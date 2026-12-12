"""ONT instrument-run preflight/control service.

This service deliberately separates live acquisition readiness from existing
file-analysis jobs. It only reports start readiness when real host-agent/MinKNOW
state supports it; it does not fabricate protocol options or device positions.

The BMS run ledger is BMS-owned durable state. Host-agent calls remain the sole
instrument-control seam; this module does not make a non-live host agent capable
of starting, stopping, or polling physical hardware.
"""

from __future__ import annotations

import ast
import asyncio
from datetime import datetime, timedelta, timezone
import gzip
import hashlib
import inspect
import json
import logging
import math
import os
from pathlib import Path
import re
import stat
import tempfile
from typing import Any
import urllib.parse
from uuid import uuid4

from sqlalchemy import delete, select, text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from database import OntInstrumentRun, OntInstrumentRunEvent, OntInstrumentRunPreflight, OntProtocolOptionReceipt, async_session
from paths import get_inputs_dir
from services.host_agent_client import HostAgentRequestError, get_ont_position, get_ont_status, request_host_agent
from services.ont_device_control import (
    SUPPORTED_DEVICE_TYPES,
    _DEVICE_TYPE_MAP,
    _public_flow_cell,
    _public_mk1d_device,
    _public_ont_device,
    _public_pqc_result,
    _public_temperature,
    _safe_enum,
    _safe_float,
    _safe_host_error_detail,
    _safe_int,
    _safe_protocol_id,
    _safe_short_str,
    _safe_text,
)
from services.ont_raw_signal import (
    live_conversion_enabled,
    live_pod5_identity_snapshot,
    register_live_pod5_chunks,
    register_native_pod5_generation,
    stable_live_pod5_paths,
)

logger = logging.getLogger(__name__)


RUN_STATES = frozenset({"armed", "starting", "running", "paused", "stopping", "stopped", "completed", "failed", "unknown"})
TERMINAL_RUN_STATES = frozenset({"stopped", "completed", "failed"})
TERMINAL_ARTIFACT_MANIFEST_SCHEMA = "bms.ont.instrument-terminal-artifacts.v1"
TERMINAL_ARTIFACT_MANIFEST_SCHEMA_VERSION = 1
TERMINAL_ARTIFACT_KINDS = frozenset({"fastq", "pod5", "bam"})
_TERMINAL_ARTIFACT_MANIFEST_FIELDS = frozenset(
    {
        "schema",
        "schema_version",
        "run_id",
        "minknow_run_id_sha256",
        "terminal_state",
        "observed_generation",
        "artifacts",
    }
)
_TERMINAL_ARTIFACT_FIELDS = frozenset({"kind", "path", "bytes", "sha256"})
MAX_RECORDED_OUTPUT_FILES = 100_000
MAX_INLINE_SHA256_BYTES = 16 * 1024 * 1024
_ALLOWED_STATE_EDGES: dict[str, frozenset[str]] = {
    "armed": frozenset({"armed", "starting", "failed", "unknown"}),
    "starting": frozenset({"starting", "running", "paused", "stopping", "stopped", "completed", "failed", "unknown"}),
    "running": frozenset({"running", "paused", "stopping", "stopped", "completed", "failed", "unknown"}),
    "paused": frozenset({"paused", "running", "stopping", "stopped", "completed", "failed", "unknown"}),
    "stopping": frozenset({"stopping", "stopped", "completed", "failed", "unknown"}),
    "stopped": frozenset({"stopped"}),
    "completed": frozenset({"completed"}),
    "failed": frozenset({"failed"}),
    "unknown": RUN_STATES,
}


class InstrumentRunStateTransitionError(ValueError):
    """Raised when a persisted run would leave an allowed lifecycle edge."""


def _new_run_id() -> str:
    return f"ont-run-{uuid4().hex}"


def _new_event_id() -> str:
    return f"ont-run-event-{uuid4().hex}"


def _new_option_id() -> str:
    return f"ont-option-{uuid4().hex}"


def _new_preflight_id() -> str:
    return f"ont-preflight-{uuid4().hex}"


def _canonical_digest(value: Any) -> str:
    encoded = json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=True).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def _flow_cell_identity(position: dict[str, Any]) -> str:
    flow_cell = position.get("flow_cell") if isinstance(position, dict) else None
    if not isinstance(flow_cell, dict) or flow_cell.get("present") is not True:
        return _canonical_digest({"present": False})
    return _canonical_digest(
        {
            "present": True,
            "flow_cell_id": flow_cell.get("flow_cell_id") or flow_cell.get("user_specified_flow_cell_id"),
            "product_code": flow_cell.get("product_code") or flow_cell.get("user_specified_product_code"),
            "channel_count": flow_cell.get("channel_count"),
            "sample_rate": flow_cell.get("sample_rate"),
        }
    )


def _sanitize_label(value: Any, fallback: str) -> str:
    text = str(value or "").strip()
    return text[:160] if text else fallback


# Single-source ONT run-setup validation bounds shared by API router and service
MIN_QSCORE_MIN = 0.0
MIN_QSCORE_MAX = 30.0
MIN_DUPLEX_QSCORE_MIN = 0.0
MIN_DUPLEX_QSCORE_MAX = 30.0
BARCODE_ALIAS_MAX_LEN = 64
RUN_HOURS_MAX = 168.0
ALLOWED_MIN_READ_LENGTHS = frozenset({20, 200, 1000})
MUX_SCAN_PERIOD_MIN = 0.0
MUX_SCAN_PERIOD_MAX = 24.0
GROUP_CHANGE_PERIOD_MIN = 0.5
GROUP_CHANGE_PERIOD_MAX = 48.0
START_BIAS_VOLTAGE_MIN = -300
START_BIAS_VOLTAGE_MAX = -100
START_BIAS_VOLTAGE_STEP = 5
OUTPUT_SUBDIR_MAX_LEN = 120
BULK_CHANNEL_KEYS = frozenset({
    "raw",
    "unprocessed_raw",
    "events",
    "reads",
    "read_table",
    "multiplex",
    "mux_table",
    "channel_states",
})
BULK_BOOL_KEYS = frozenset({
    "device_metadata",
    "device_commands",
    "dynamic_analysis_config",
    "force_all_read_metrics",
})
BULK_ALLOWED_KEYS = BULK_CHANNEL_KEYS | BULK_BOOL_KEYS
BULK_KEY_ALIASES: dict[str, str] = {"read_table": "reads", "mux_table": "multiplex"}

_KIT_RE = re.compile(r"^[A-Z0-9][A-Z0-9-]{2,63}$")
_PROTOCOL_ID_RE = re.compile(r"^[A-Za-z0-9_.:/@-]{1,200}$")
_BARCODE_NAME_RE = re.compile(r"^[A-Za-z0-9_-]{1,32}$")
_BARCODE_ALIAS_RE = re.compile(rf"^[A-Za-z0-9_-]{{1,{BARCODE_ALIAS_MAX_LEN}}}$")
_OUTPUT_SUBDIR_RE = re.compile(rf"^[A-Za-z0-9._-]{{1,{OUTPUT_SUBDIR_MAX_LEN}}}$")
_SAFE_IDENT_RE = re.compile(r"^[A-Za-z0-9_.-]{1,64}$")
_SAFE_RUN_ID_RE = re.compile(r"^[A-Za-z0-9._:-]{1,128}$")
_BARCODE_SAMPLE_TYPES = frozenset({"test_sample", "positive_control", "negative_control", "no_template_control"})
_STOP_DATA_ACTIONS = frozenset({"default", "finish_processing", "keep_all_data"})
_REPORT_FORMATS = frozenset({"html", "json"})


def validate_bulk_file_content_entry(raw: Any) -> str:
    """Validate one MinKNOW bulk_file_content key or key=literal specification."""
    token = str(raw or "").strip()
    if not token or len(token) > 96:
        raise ValueError("output.bulk_file_content contains an invalid entry")
    if "=" in token:
        raw_label, raw_val = token.split("=", 1)
        label = raw_label.strip()
        if label not in BULK_ALLOWED_KEYS:
            raise ValueError(f"output.bulk_file_content contains unsupported key: {label}")
        canonical = BULK_KEY_ALIASES.get(label, label)
        try:
            parsed = ast.literal_eval(raw_val.strip())
        except (ValueError, SyntaxError) as exc:
            raise ValueError(f"output.bulk_file_content has invalid literal for {label}") from exc
        if canonical in BULK_BOOL_KEYS:
            if not isinstance(parsed, bool):
                raise ValueError(f"output.bulk_file_content '{canonical}' expects a boolean literal")
            return f"{canonical}={parsed}"
        if (
            not isinstance(parsed, list)
            or not parsed
            or not all(
                isinstance(rng, list)
                and len(rng) == 2
                and all(isinstance(v, int) and not isinstance(v, bool) for v in rng)
                and 1 <= rng[0] <= rng[1] <= 3000
                for rng in parsed
            )
        ):
            raise ValueError(f"output.bulk_file_content '{canonical}' expects [[start,end]] channel ranges")
        compact = "[" + ",".join(f"[{rng[0]},{rng[1]}]" for rng in parsed) + "]"
        return f"{canonical}={compact}"
    if token not in BULK_ALLOWED_KEYS:
        raise ValueError(f"output.bulk_file_content contains unsupported key: {token}")
    return BULK_KEY_ALIASES.get(token, token)

_RUN_UNTIL_INT_CRITERIA: dict[str, tuple[int, int | None]] = {
    "runtime_seconds": (1, 604800),
    "estimated_bases": (1, None),
    "passed_basecalled_bases": (1, None),
    "number_available_pores": (0, None),
    "read_count": (1, None),
    "barcode_read_count": (1, None),
}
_RUN_UNTIL_FLOAT_CRITERIA: dict[str, tuple[float, float | None, bool]] = {
    # (min_val, max_val, min_inclusive)
    "available_pores_percent": (0.0, 100.0, True),
    "coverage": (0.0, None, False),
    "barcode_coverage": (0.0, None, False),
    "bed_coverage": (0.0, None, False),
    "bed_barcode_coverage": (0.0, None, False),
}
_ALL_RUN_UNTIL_CRITERIA_KEYS = frozenset(_RUN_UNTIL_INT_CRITERIA) | frozenset(_RUN_UNTIL_FLOAT_CRITERIA)


def _sanitize_available_barcoding_kits(raw: Any) -> list[dict[str, Any]]:
    if not isinstance(raw, list):
        return []
    result: list[dict[str, Any]] = []
    for item in raw[:200]:
        if not isinstance(item, dict):
            continue
        kit_id = str(item.get("id") or "").strip()
        if not _KIT_RE.fullmatch(kit_id):
            continue
        barcodes = [
            str(b).strip()
            for b in (item.get("barcodes") or [])[:384]
            if isinstance(b, str) and _BARCODE_NAME_RE.fullmatch(b.strip())
        ]
        count = _safe_int(item.get("barcode_count"))
        if count is None:
            count = len(barcodes)
        result.append(
            {
                "id": kit_id,
                "barcode_count": max(0, count),
                "barcodes": barcodes,
                "both_ends_supported": item.get("both_ends_supported") is True,
            }
        )
    return result


def _sanitize_kit_catalog(raw: Any) -> list[dict[str, Any]]:
    if not isinstance(raw, list):
        return []
    result: list[dict[str, Any]] = []
    for item in raw[:300]:
        if not isinstance(item, dict):
            continue
        kit_id = str(item.get("id") or "").strip()
        if not _KIT_RE.fullmatch(kit_id):
            continue
        filters = [
            label
            for label in (_safe_short_str(f, max_len=64) for f in (item.get("filters") or [])[:32])
            if label
        ]
        expansion_kits = [
            str(x).strip()
            for x in (item.get("expansion_kits") or [])[:64]
            if _KIT_RE.fullmatch(str(x).strip())
        ]
        result.append(
            {
                "id": kit_id,
                "filters": filters,
                "is_barcoding": item.get("is_barcoding") is True,
                "expansion_kits": expansion_kits,
                "barcode_count": _safe_int(item.get("barcode_count")),
            }
        )
    return result


def _sanitize_expansion_kit_catalog(raw: Any) -> list[dict[str, Any]]:
    if not isinstance(raw, list):
        return []
    result: list[dict[str, Any]] = []
    for item in raw[:200]:
        if not isinstance(item, dict):
            continue
        kit_id = str(item.get("id") or "").strip()
        if not _KIT_RE.fullmatch(kit_id):
            continue
        result.append(
            {
                "id": kit_id,
                "is_barcoding": item.get("is_barcoding") is True,
                "barcode_count": _safe_int(item.get("barcode_count")),
            }
        )
    return result


def _sanitize_available_protocols(raw: Any) -> list[dict[str, Any]]:
    if not isinstance(raw, list):
        return []
    result: list[dict[str, Any]] = []
    for item in raw[:100]:
        if not isinstance(item, dict):
            continue
        identifier = _safe_protocol_id(item.get("identifier"))
        if not identifier:
            continue
        result.append(
            {
                "identifier": identifier,
                "name": _sanitize_label(item.get("name"), identifier),
                "experiment_type": _safe_short_str(item.get("experiment_type"), max_len=64) or "sequencing",
                "speed": _safe_int(item.get("speed")),
                "sample_rate": _safe_int(item.get("sample_rate")),
            }
        )
    return result


def _sanitize_output_subdirectories(raw: Any) -> list[str]:
    if not isinstance(raw, list):
        return []
    result: list[str] = []
    for item in raw[:200]:
        name = str(item or "").strip()
        if name and name not in {".", ".."} and _OUTPUT_SUBDIR_RE.fullmatch(name) and name not in result:
            result.append(name)
    return result


def _sanitize_model_versions(raw_versions: Any) -> list[str]:
    if not isinstance(raw_versions, list):
        return []
    result: list[str] = []
    for item in raw_versions[:32]:
        raw = item.get("version") if isinstance(item, dict) else item
        text = str(raw or "").strip()
        if "@" in text:
            text = text.rsplit("@", 1)[-1]
        text = text.lstrip("@")
        if text and re.fullmatch(r"[A-Za-z0-9._-]{1,32}", text) and text not in result:
            result.append(text)
    return result


def _option_snapshot(
    position: str,
    host_payload: dict[str, Any],
    *,
    expansion_kits: list[str] | None = None,
    requested_protocol_id: str | None = None,
) -> dict[str, Any]:
    """Retain host-authoritative details server-side; never return them to callers."""
    raw_selected_exp = host_payload.get("selected_expansion_kits")
    if isinstance(raw_selected_exp, list):
        selected_exp = [str(item).strip() for item in raw_selected_exp if _KIT_RE.fullmatch(str(item).strip())]
    else:
        selected_exp = list(expansion_kits or [])
    flow_cell = host_payload.get("flow_cell") if isinstance(host_payload.get("flow_cell"), dict) else {"present": False}
    barcoding_kits_for_sel = [
        str(item).strip()
        for item in (host_payload.get("barcoding_kits_for_selection") or [])
        if _KIT_RE.fullmatch(str(item).strip())
    ]
    barcode_names = [
        str(item).strip()
        for item in (host_payload.get("barcode_names") or [])[:384]
        if isinstance(item, str) and _BARCODE_NAME_RE.fullmatch(item.strip())
    ]
    snapshot: dict[str, Any] = {
        "position": position,
        "protocol_id": host_payload.get("protocol_id"),
        "kit": host_payload.get("kit"),
        "expansion_kits": selected_exp,
        "basecalling_enabled": host_payload.get("basecalling_enabled") is True,
        "basecalling_options": host_payload.get("basecalling_options") if isinstance(host_payload.get("basecalling_options"), dict) else {},
        "output_directories": host_payload.get("output_directories") if isinstance(host_payload.get("output_directories"), dict) else {},
        "flow_cell": flow_cell,
    }
    if requested_protocol_id:
        snapshot["requested_protocol_id"] = requested_protocol_id
    if barcoding_kits_for_sel:
        snapshot["barcoding_kits_for_selection"] = barcoding_kits_for_sel
    if barcode_names:
        snapshot["barcode_names"] = barcode_names
    if host_payload.get("barcoding_supported") is True:
        snapshot["barcoding_supported"] = True
    available_bc_kits = _sanitize_available_barcoding_kits(host_payload.get("available_barcoding_kits"))
    if available_bc_kits:
        snapshot["available_barcoding_kits"] = available_bc_kits
    if host_payload.get("is_flongle") is True:
        snapshot["is_flongle"] = True
    channel_count = _safe_int(flow_cell.get("channel_count")) or _safe_int(host_payload.get("channel_count"))
    if channel_count is not None and channel_count > 0:
        snapshot["channel_count"] = channel_count
    return snapshot


def _basecalling_models(snapshot: Any) -> list[dict[str, Any]]:
    options = snapshot.get("basecalling_options") if isinstance(snapshot, dict) else None
    models = options.get("models") if isinstance(options, dict) else None
    return [model for model in models or [] if isinstance(model, dict) and model.get("name") and model.get("variant")]


def _default_simplex_model(snapshot: Any) -> str | None:
    options = snapshot.get("basecalling_options") if isinstance(snapshot, dict) else None
    names = options.get("simplex_models") if isinstance(options, dict) else None
    return str(names[0]) if names else None


def _public_basecalling_choices(snapshot: Any) -> list[dict[str, Any]]:
    """Accuracy tiers and modification names MinKNOW offers for this kit; model names stay server-side."""
    default = _default_simplex_model(snapshot)
    return [
        {
            "quality": str(model["variant"]),
            "default": model["name"] == default,
            "default_min_qscore": model.get("min_qscore"),
            "versions": _sanitize_model_versions(model.get("versions")),
            "duplex_supported": model.get("duplex_supported") is True,
            "modified_bases": [
                {"id": str(item["variant"]), "canonical_base": item.get("canonical_base"), "context": item.get("context")}
                for item in model.get("modified_models") or [] if isinstance(item, dict) and item.get("variant")
            ],
        }
        for model in _basecalling_models(snapshot)
    ]


_BASECALLING_ALLOWED_KEYS = frozenset(
    {
        "enabled",
        "quality",
        "model_version",
        "duplex",
        "modified_bases",
        "min_qscore",
        "min_duplex_qscore",
        "min_read_length",
        "min_bases",
        "max_bases",
        "estimate_poly_a",
    }
)


def _basecalling_choice(value: Any, snapshot: Any) -> dict[str, Any] | None:
    """Resolve the chosen accuracy, modifications, filtering and read-quality options to MinKNOW's own model names."""
    if not value:
        return None
    if not isinstance(value, dict) or set(value) - _BASECALLING_ALLOWED_KEYS:
        raise ValueError(
            "basecalling accepts quality, model_version, duplex, modified_bases, min_qscore, filtering, and poly_a options"
        )
    if "enabled" in value:
        if not isinstance(value["enabled"], bool):
            raise ValueError("basecalling.enabled must be boolean")
        if value["enabled"] is False:
            if isinstance(snapshot, dict) and snapshot.get("basecalling_enabled") is True:
                raise ValueError("basecalling.enabled does not match the protocol option receipt")
            return {"enabled": False}
    if not isinstance(snapshot, dict) or snapshot.get("basecalling_enabled") is not True:
        raise ValueError("basecalling is off for this run")
    models = _basecalling_models(snapshot)
    quality = value.get("quality")
    if quality is None:
        default = _default_simplex_model(snapshot)
        model = next((item for item in models if item["name"] == default), None)
    else:
        model = next((item for item in models if item["variant"] == str(quality).strip().lower()), None)
    if model is None:
        raise ValueError("MinKNOW offers no basecalling model of that accuracy for this kit and flow cell")
    simplex_model = str(model["name"])
    model_version = value.get("model_version")
    if model_version is not None:
        if not isinstance(model_version, str) or not re.fullmatch(r"[A-Za-z0-9._-]{1,32}", model_version.strip()):
            raise ValueError("model_version must be a valid version label")
        cleaned_version = model_version.strip().lstrip("@")
        available_versions = _sanitize_model_versions(model.get("versions"))
        if available_versions and cleaned_version not in available_versions:
            raise ValueError(f"MinKNOW does not offer version {cleaned_version} for {str(model['variant']).upper()} basecalling")
        version_models = model.get("version_models")
        if isinstance(version_models, dict) and version_models.get(cleaned_version):
            simplex_model = str(version_models[cleaned_version])
        model_version = cleaned_version
    duplex = value.get("duplex")
    if duplex is not None and not isinstance(duplex, bool):
        raise ValueError("duplex must be boolean")
    if duplex is True and model.get("duplex_supported") is False:
        raise ValueError("duplex basecalling is not supported for this accuracy model")
    chosen: list[dict[str, Any]] = []
    for name in value.get("modified_bases") or []:
        match = next(
            (
                item
                for item in model.get("modified_models") or []
                if isinstance(item, dict) and item.get("variant") == name
            ),
            None,
        )
        if match is None:
            raise ValueError(
                f"MinKNOW offers no {name} modification model for {str(model['variant']).upper()} basecalling with this kit"
            )
        if any(
            (item.get("canonical_base") or item["name"]) == (match.get("canonical_base") or match["name"])
            for item in chosen
        ):
            raise ValueError("choose one modification model per base")
        chosen.append(match)
    min_qscore = value.get("min_qscore")
    if min_qscore is None:
        min_qscore = model.get("min_qscore")
    elif isinstance(min_qscore, bool) or not isinstance(min_qscore, (int, float)) or not math.isfinite(float(min_qscore)) or not MIN_QSCORE_MIN <= float(min_qscore) <= MIN_QSCORE_MAX:
        raise ValueError(f"min_qscore must be a number from {int(MIN_QSCORE_MIN)} to {int(MIN_QSCORE_MAX)}")
    min_duplex_qscore = value.get("min_duplex_qscore")
    if min_duplex_qscore is not None:
        if isinstance(min_duplex_qscore, bool) or not isinstance(min_duplex_qscore, (int, float)) or not math.isfinite(float(min_duplex_qscore)) or not MIN_DUPLEX_QSCORE_MIN <= float(min_duplex_qscore) <= MIN_DUPLEX_QSCORE_MAX:
            raise ValueError(f"min_duplex_qscore must be a number from {int(MIN_DUPLEX_QSCORE_MIN)} to {int(MIN_DUPLEX_QSCORE_MAX)}")
    min_read_length = value.get("min_read_length")
    if min_read_length is not None:
        if isinstance(min_read_length, bool) or not isinstance(min_read_length, int) or min_read_length not in ALLOWED_MIN_READ_LENGTHS:
            raise ValueError("min_read_length must be 20, 200, or 1000")
    min_bases = value.get("min_bases")
    if min_bases is not None:
        if isinstance(min_bases, bool) or not isinstance(min_bases, int) or min_bases < 0:
            raise ValueError("min_bases must be a non-negative integer")
    max_bases = value.get("max_bases")
    if max_bases is not None:
        if isinstance(max_bases, bool) or not isinstance(max_bases, int) or max_bases < 0:
            raise ValueError("max_bases must be a non-negative integer")
    if min_bases is not None and max_bases is not None and max_bases > 0 and min_bases > max_bases:
        raise ValueError("min_bases must be less than or equal to max_bases")
    estimate_poly_a = value.get("estimate_poly_a")
    if estimate_poly_a is not None and not isinstance(estimate_poly_a, bool):
        raise ValueError("estimate_poly_a must be boolean")

    result: dict[str, Any] = {
        "quality": str(model["variant"]),
        "simplex_model": simplex_model,
        "modified_bases": [str(item["variant"]) for item in chosen],
        "modified_models": [str(item["name"]) for item in chosen],
        "min_qscore": min_qscore,
    }
    if model_version is not None:
        result["model_version"] = model_version
    if duplex is not None:
        result["duplex"] = duplex
        if duplex is True:
            stereo_list = model.get("stereo_models") if isinstance(model.get("stereo_models"), list) else []
            stereo = (
                model.get("stereo_model")
                or (stereo_list[0] if stereo_list else None)
                or (snapshot.get("basecalling_options") or {}).get("stereo_model")
            )
            if stereo:
                result["stereo_model"] = str(stereo)
    if min_duplex_qscore is not None:
        result["min_duplex_qscore"] = min_duplex_qscore
    if min_read_length is not None:
        result["min_read_length"] = min_read_length
    if min_bases is not None:
        result["min_bases"] = min_bases
    if max_bases is not None:
        result["max_bases"] = max_bases
    if estimate_poly_a is not None:
        result["estimate_poly_a"] = estimate_poly_a
    return result


def _resolve_uploaded_input_file(raw_value: Any, *, label: str) -> str | None:
    """Resolve one BMS-uploaded ``inputs/...`` path to a verified absolute regular file."""
    from paths import resolve_allowed_path  # noqa: PLC0415

    relative = str(raw_value or "").strip()
    if not relative:
        return None
    if not relative.startswith("inputs/"):
        raise ValueError(f"{label} files must be uploaded to BMS first")
    path = resolve_allowed_path(relative)
    if not path.is_file():
        raise ValueError(f"{label} file was not found: {Path(relative).name}")
    return str(path)


_MOLBIO_REF_ID_RE = re.compile(r"^[A-Za-z0-9._-]{1,64}$")


async def resolve_molbio_reference_fasta(
    sequence_id: str,
    revision_id: str | None = None,
    *,
    label: str = "reference",
) -> tuple[str, dict[str, Any]]:
    """Resolve a MolBio sequence (+ optional revision) to a deterministic staged DNA FASTA file."""
    from molbio_database import molbio_session  # noqa: PLC0415
    from molbio_models import MolecularRevision, NucleotideSequence  # noqa: PLC0415
    from paths import get_inputs_dir  # noqa: PLC0415
    from services.nucleotide_validation import canonicalize_nucleotide_sequence  # noqa: PLC0415

    seq_id = str(sequence_id or "").strip()
    if not seq_id or not _MOLBIO_REF_ID_RE.fullmatch(seq_id):
        raise ValueError(f"{label} MolBio sequence ID is invalid")
    rev_id = str(revision_id or "").strip() or None
    if rev_id is not None and not _MOLBIO_REF_ID_RE.fullmatch(rev_id):
        raise ValueError(f"{label} MolBio revision ID is invalid")

    async with molbio_session() as msession:
        seq_row = (
            await msession.execute(select(NucleotideSequence).where(NucleotideSequence.id == seq_id))
        ).scalar_one_or_none()
        rev_row = None
        if rev_id is not None:
            rev_row = (
                await msession.execute(
                    select(MolecularRevision).where(
                        MolecularRevision.id == rev_id,
                        MolecularRevision.document_id == seq_id,
                    )
                )
            ).scalar_one_or_none()
            if rev_row is None:
                raise ValueError(f"{label} MolBio revision {rev_id} was not found for sequence {seq_id}")
        else:
            if seq_row is None:
                raise ValueError(f"{label} MolBio sequence {seq_id} was not found")
            rev_row = (
                await msession.execute(
                    select(MolecularRevision)
                    .where(MolecularRevision.document_id == seq_id)
                    .order_by(MolecularRevision.revision_number.desc())
                    .limit(1)
                )
            ).scalar_one_or_none()

    if rev_row is not None and isinstance(rev_row.snapshot, dict) and rev_row.snapshot.get("sequence"):
        snap = rev_row.snapshot
        seq_type = str(snap.get("sequence_type") or (seq_row.sequence_type if seq_row else "dna")).lower()
        raw_bases = str(snap.get("sequence") or "")
        seq_name = str(snap.get("name") or (seq_row.name if seq_row else seq_id))
        resolved_rev_id = rev_row.id
    elif seq_row is not None:
        seq_type = str(seq_row.sequence_type or "dna").lower()
        raw_bases = str(seq_row.sequence or "")
        seq_name = str(seq_row.name or seq_id)
        resolved_rev_id = rev_row.id if rev_row is not None else None
    else:
        raise ValueError(f"{label} MolBio sequence {seq_id} was not found")

    canonical = canonicalize_nucleotide_sequence(raw_bases, seq_type, allow_empty=False)
    dna_bases = canonical.replace("U", "T")
    safe_header = re.sub(r"[^A-Za-z0-9._-]+", "_", seq_name.strip())[:80] or f"molbio_{seq_id}"
    fasta_bytes = (">" + safe_header + chr(10) + dna_bases + chr(10)).encode("ascii")
    digest = hashlib.sha256(fasta_bytes).hexdigest()
    safe_file_id = re.sub(r"[^A-Za-z0-9._-]+", "_", seq_id)[:48]
    target_dir = get_inputs_dir() / "ont-molbio-references"
    target_path = target_dir / f"{safe_file_id}_{digest[:16]}.fasta"

    def _stage_fasta() -> str:
        target_dir.mkdir(parents=True, exist_ok=True)
        if not target_path.exists():
            fd, tmp = tempfile.mkstemp(prefix=".molbio_ref.", dir=str(target_dir))
            try:
                with os.fdopen(fd, "wb") as handle:
                    handle.write(fasta_bytes)
                    handle.flush()
                    os.fchmod(handle.fileno(), 0o644)
                os.replace(tmp, target_path)
            except BaseException:
                try:
                    os.unlink(tmp)
                except OSError:
                    pass
                raise
        return str(target_path.resolve())

    staged = await asyncio.to_thread(_stage_fasta)
    return staged, {
        "sequence_id": seq_id,
        "revision_id": resolved_rev_id,
        "name": _safe_short_str(seq_name, max_len=128) or safe_header,
        "length": len(dna_bases),
        "sha256": digest,
    }


_BARCODING_ALLOWED_KEYS = frozenset(
    {"enabled", "kits", "trim_barcodes", "barcodes_both_ends", "ignore_unspecified_barcodes"}
)


def _barcoding_choice(value: Any, snapshot: Any) -> dict[str, Any] | None:
    if value is None:
        return None
    if not isinstance(value, dict) or set(value) - _BARCODING_ALLOWED_KEYS:
        raise ValueError("barcoding accepts enabled, kits, trim_barcodes, barcodes_both_ends, and ignore_unspecified_barcodes")
    result: dict[str, Any] = {}
    if "enabled" in value and value["enabled"] is not None:
        if not isinstance(value["enabled"], bool):
            raise ValueError("barcoding.enabled must be boolean")
        result["enabled"] = value["enabled"]
        if value["enabled"] is False:
            return {"enabled": False}
    if "kits" in value and value["kits"] is not None:
        raw_kits = value["kits"]
        if not isinstance(raw_kits, list) or len(raw_kits) > 16:
            raise ValueError("barcoding.kits must be a list of up to 16 ONT kit codes")
        kits: list[str] = []
        known_kits: set[str] = set(_barcoding_kits())
        if isinstance(snapshot, dict):
            if snapshot.get("kit"):
                known_kits.add(str(snapshot["kit"]))
            for k in snapshot.get("expansion_kits") or []:
                known_kits.add(str(k))
            for k in snapshot.get("barcoding_kits_for_selection") or []:
                known_kits.add(str(k))
            for entry in snapshot.get("available_barcoding_kits") or []:
                if isinstance(entry, dict) and entry.get("id"):
                    known_kits.add(str(entry["id"]))
        for item in raw_kits:
            kit_code = str(item or "").strip()
            if not _KIT_RE.fullmatch(kit_code):
                raise ValueError("barcoding.kits must contain valid ONT kit codes")
            if known_kits and kit_code not in known_kits:
                raise ValueError(f"unsupported barcoding kit: {kit_code}")
            if kit_code not in kits:
                kits.append(kit_code)
        result["kits"] = kits
    for flag in ("trim_barcodes", "barcodes_both_ends", "ignore_unspecified_barcodes"):
        if flag in value and value[flag] is not None:
            if not isinstance(value[flag], bool):
                raise ValueError(f"barcoding.{flag} must be boolean")
            result[flag] = value[flag]
    return result or None


_ALIGNMENT_ALLOWED_KEYS = frozenset(
    {
        "reference_path",
        "reference_molbio_sequence_id",
        "reference_molbio_revision_id",
        "bed_path",
        "filter_unaligned",
    }
)


def _alignment_choice(
    value: Any,
    snapshot: Any,
    *,
    resolved_molbio_ref: tuple[str, dict[str, Any]] | None = None,
) -> dict[str, Any] | None:
    if not value:
        return None
    if not isinstance(value, dict) or set(value) - _ALIGNMENT_ALLOWED_KEYS:
        raise ValueError("alignment accepts reference_path or reference_molbio_sequence_id, bed_path, and filter_unaligned")
    if isinstance(snapshot, dict) and snapshot.get("basecalling_enabled") is not True:
        raise ValueError("live alignment requires basecalling to be enabled")
    reference = None
    molbio_meta: dict[str, Any] | None = None
    if resolved_molbio_ref is not None:
        reference, molbio_meta = resolved_molbio_ref
    elif value.get("reference_path"):
        reference = _resolve_uploaded_input_file(value.get("reference_path"), label="alignment")
    if not reference:
        raise ValueError("alignment requires a reference_path uploaded to BMS or a MolBio sequence reference")
    bed = _resolve_uploaded_input_file(value.get("bed_path"), label="alignment")
    result: dict[str, Any] = {"reference_path": reference}
    if molbio_meta is not None:
        result["reference_molbio_sequence_id"] = molbio_meta["sequence_id"]
        if molbio_meta.get("revision_id"):
            result["reference_molbio_revision_id"] = molbio_meta["revision_id"]
        result["reference_molbio_name"] = molbio_meta["name"]
    if bed:
        result["bed_path"] = bed
    if "filter_unaligned" in value and value["filter_unaligned"] is not None:
        if not isinstance(value["filter_unaligned"], bool):
            raise ValueError("alignment.filter_unaligned must be boolean")
        result["filter_unaligned"] = value["filter_unaligned"]
    return result


_ADAPTIVE_SAMPLING_ALLOWED_KEYS = frozenset(
    {
        "mode",
        "reference_path",
        "reference_molbio_sequence_id",
        "reference_molbio_revision_id",
        "bed_path",
        "first_channel",
        "last_channel",
        "skip_rejected_reads",
        "barcode_balance_barcodes",
        "barcode_balance_after_seconds",
        "barcode_balance_min_percent",
    }
)


def _adaptive_sampling_choice(
    value: Any,
    *,
    resolved_molbio_ref: tuple[str, dict[str, Any]] | None = None,
) -> dict[str, Any] | None:
    """The adaptive sampling mode and its uploaded or MolBio-staged files, as absolute paths for the MinKNOW bridge."""
    if not value:
        return None
    if not isinstance(value, dict) or set(value) - _ADAPTIVE_SAMPLING_ALLOWED_KEYS:
        raise ValueError("adaptive_sampling accepts mode, reference_path or reference_molbio_sequence_id, bed_path, channel range, and barcode balance options")
    mode = str(value.get("mode") or "")
    if mode not in {"enrich", "deplete", "barcode_balance"}:
        raise ValueError("adaptive sampling mode must be enrich, deplete or barcode_balance")
    result: dict[str, Any] = {"mode": mode}
    if mode != "barcode_balance":
        reference = None
        molbio_meta: dict[str, Any] | None = None
        if resolved_molbio_ref is not None:
            reference, molbio_meta = resolved_molbio_ref
        elif value.get("reference_path"):
            reference = _resolve_uploaded_input_file(value.get("reference_path"), label="adaptive sampling")
        if not reference:
            raise ValueError("enrich and deplete need a reference FASTA or MolBio sequence reference")
        result["reference_path"] = reference
        if molbio_meta is not None:
            result["reference_molbio_sequence_id"] = molbio_meta["sequence_id"]
            if molbio_meta.get("revision_id"):
                result["reference_molbio_revision_id"] = molbio_meta["revision_id"]
            result["reference_molbio_name"] = molbio_meta["name"]
        bed = _resolve_uploaded_input_file(value.get("bed_path"), label="adaptive sampling")
        if bed:
            result["bed_path"] = bed
    first_channel = value.get("first_channel")
    last_channel = value.get("last_channel")
    if first_channel is not None:
        if isinstance(first_channel, bool) or not isinstance(first_channel, int) or not 1 <= first_channel <= 3000:
            raise ValueError("adaptive_sampling.first_channel must be an integer from 1 to 3000")
        result["first_channel"] = first_channel
    if last_channel is not None:
        if isinstance(last_channel, bool) or not isinstance(last_channel, int) or not 1 <= last_channel <= 3000:
            raise ValueError("adaptive_sampling.last_channel must be an integer from 1 to 3000")
        result["last_channel"] = last_channel
    if first_channel is not None and last_channel is not None and first_channel > last_channel:
        raise ValueError("adaptive_sampling.first_channel must be less than or equal to last_channel")
    if "skip_rejected_reads" in value and value["skip_rejected_reads"] is not None:
        if not isinstance(value["skip_rejected_reads"], bool):
            raise ValueError("adaptive_sampling.skip_rejected_reads must be boolean")
        result["skip_rejected_reads"] = value["skip_rejected_reads"]
    if "barcode_balance_barcodes" in value and value["barcode_balance_barcodes"] is not None:
        raw_barcodes = value["barcode_balance_barcodes"]
        if not isinstance(raw_barcodes, list) or len(raw_barcodes) > 384:
            raise ValueError("adaptive_sampling.barcode_balance_barcodes must be a list of barcode names")
        barcodes: list[str] = []
        for item in raw_barcodes:
            name = str(item or "").strip()
            if not _BARCODE_NAME_RE.fullmatch(name):
                raise ValueError("adaptive_sampling.barcode_balance_barcodes contains an invalid barcode name")
            if name not in barcodes:
                barcodes.append(name)
        result["barcode_balance_barcodes"] = barcodes
    if "barcode_balance_after_seconds" in value and value["barcode_balance_after_seconds"] is not None:
        after_s = value["barcode_balance_after_seconds"]
        if isinstance(after_s, bool) or not isinstance(after_s, int) or not 0 <= after_s <= 86400:
            raise ValueError("adaptive_sampling.barcode_balance_after_seconds must be an integer from 0 to 86400")
        result["barcode_balance_after_seconds"] = after_s
    if "barcode_balance_min_percent" in value and value["barcode_balance_min_percent"] is not None:
        min_pct = value["barcode_balance_min_percent"]
        if isinstance(min_pct, bool) or not isinstance(min_pct, int) or not 0 <= min_pct <= 100:
            raise ValueError("adaptive_sampling.barcode_balance_min_percent must be an integer from 0 to 100")
        result["barcode_balance_min_percent"] = min_pct
    return result


_SEQUENCING_ALLOWED_KEYS = frozenset(
    {
        "active_channel_selection",
        "mux_scan_period",
        "pore_reserve",
        "group_change_period",
        "start_bias_voltage",
        "simulation_path",
    }
)


def _sequencing_choice(value: Any) -> dict[str, Any] | None:
    if not value:
        return None
    if not isinstance(value, dict) or set(value) - _SEQUENCING_ALLOWED_KEYS:
        raise ValueError("sequencing accepts active_channel_selection, mux_scan_period, pore_reserve, group_change_period, start_bias_voltage, and simulation_path")
    result: dict[str, Any] = {}
    for flag in ("active_channel_selection", "pore_reserve"):
        if flag in value and value[flag] is not None:
            if not isinstance(value[flag], bool):
                raise ValueError(f"sequencing.{flag} must be boolean")
            result[flag] = value[flag]
    if "mux_scan_period" in value and value["mux_scan_period"] is not None:
        period = value["mux_scan_period"]
        if isinstance(period, bool) or not isinstance(period, (int, float)) or not math.isfinite(float(period)) or not 0 <= float(period) <= 24:
            raise ValueError("sequencing.mux_scan_period must be a number from 0 to 24")
        result["mux_scan_period"] = float(period)
    if "group_change_period" in value and value["group_change_period"] is not None:
        gperiod = value["group_change_period"]
        if isinstance(gperiod, bool) or not isinstance(gperiod, (int, float)) or not math.isfinite(float(gperiod)) or not 0.5 <= float(gperiod) <= 48:
            raise ValueError("sequencing.group_change_period must be a number from 0.5 to 48")
        result["group_change_period"] = float(gperiod)
    if "start_bias_voltage" in value and value["start_bias_voltage"] is not None:
        voltage = value["start_bias_voltage"]
        if isinstance(voltage, bool) or not isinstance(voltage, int) or not -300 <= voltage <= -100 or voltage % 5 != 0:
            raise ValueError("sequencing.start_bias_voltage must be an integer from -300 to -100 in steps of 5")
        result["start_bias_voltage"] = voltage
    if "simulation_path" in value and value["simulation_path"] is not None:
        sim_path = _resolve_uploaded_input_file(value.get("simulation_path"), label="simulation")
        if sim_path:
            result["simulation_path"] = sim_path
    return result or None


def _validate_run_until_criteria(raw: Any, *, section: str) -> dict[str, Any]:
    if not isinstance(raw, dict):
        raise ValueError(f"{section} must be an object")
    unknown = set(raw) - _ALL_RUN_UNTIL_CRITERIA_KEYS
    if unknown:
        raise ValueError(f"{section} contains unsupported criteria")
    normalized: dict[str, Any] = {}
    for key, (min_val, max_val) in _RUN_UNTIL_INT_CRITERIA.items():
        if key not in raw or raw[key] is None:
            continue
        val = raw[key]
        if isinstance(val, bool) or not isinstance(val, int) or val < min_val or (max_val is not None and val > max_val):
            raise ValueError(f"{section}.{key} is outside the allowed integer range")
        normalized[key] = val
    for key, (min_val, max_val, min_inclusive) in _RUN_UNTIL_FLOAT_CRITERIA.items():
        if key not in raw or raw[key] is None:
            continue
        val = raw[key]
        if isinstance(val, bool) or not isinstance(val, (int, float)) or not math.isfinite(float(val)):
            raise ValueError(f"{section}.{key} must be a finite number")
        fval = float(val)
        if (fval < min_val if min_inclusive else fval <= min_val) or (max_val is not None and fval > max_val):
            raise ValueError(f"{section}.{key} is outside the allowed range")
        normalized[key] = fval
    return normalized


def _run_until_choice(value: Any) -> dict[str, Any] | None:
    if value is None:
        return None
    if not isinstance(value, dict) or set(value) - {"stop_criteria", "pause_criteria"}:
        raise ValueError("run_until accepts only stop_criteria and pause_criteria")
    result: dict[str, Any] = {}
    for section in ("stop_criteria", "pause_criteria"):
        if section in value and value[section] is not None:
            criteria = _validate_run_until_criteria(value[section], section=section)
            if criteria:
                result[section] = criteria
    return result or None


_OUTPUT_BOOL_KEYS = frozenset(
    {
        "pod5",
        "fastq",
        "fastq_compress",
        "bam",
        "bam_only_primary_alignment",
        "split_files_by_barcode",
        "split_pod5_files_by_barcode",
        "generate_bulk_file",
    }
)
_OUTPUT_INT_LIMITS: dict[str, tuple[int, int | None]] = {
    "pod5_reads_per_file": (1, 1_000_000),
    "pod5_bases_per_batch": (1, None),
    "pod5_batch_duration": (1, 86400),
    "fastq_reads_per_file": (1, 1_000_000),
    "fastq_bases_per_batch": (1, None),
    "fastq_batch_duration": (1, 86400),
    "bam_reads_per_file": (1, 1_000_000),
    "bam_bases_per_batch": (1, None),
    "bam_batch_duration": (1, 86400),
}
_OUTPUT_ALLOWED_KEYS = _OUTPUT_BOOL_KEYS | frozenset(_OUTPUT_INT_LIMITS) | frozenset({"bulk_file_content", "output_subdirectory"})


def _output_choice(value: Any) -> dict[str, Any] | None:
    if not value:
        return None
    if not isinstance(value, dict) or set(value) - _OUTPUT_ALLOWED_KEYS:
        raise ValueError("output contains unsupported fields")
    result: dict[str, Any] = {}
    for key in _OUTPUT_BOOL_KEYS:
        if key in value and value[key] is not None:
            if not isinstance(value[key], bool):
                raise ValueError(f"output.{key} must be boolean")
            result[key] = value[key]
    for key, (min_val, max_val) in _OUTPUT_INT_LIMITS.items():
        if key in value and value[key] is not None:
            val = value[key]
            if isinstance(val, bool) or not isinstance(val, int) or val < min_val or (max_val is not None and val > max_val):
                raise ValueError(f"output.{key} is outside the allowed integer range")
            result[key] = val
    for prefix in ("pod5", "fastq", "bam"):
        if f"{prefix}_reads_per_file" in result and f"{prefix}_bases_per_batch" in result:
            raise ValueError(f"output.{prefix}_reads_per_file and output.{prefix}_bases_per_batch are mutually exclusive")
    if "bulk_file_content" in value and value["bulk_file_content"] is not None:
        raw_content = value["bulk_file_content"]
        if not isinstance(raw_content, list) or len(raw_content) > 32:
            raise ValueError("output.bulk_file_content must be a list of up to 32 entries")
        cleaned: list[str] = []
        for item in raw_content:
            token = validate_bulk_file_content_entry(item)
            if token not in cleaned:
                cleaned.append(token)
        result["bulk_file_content"] = cleaned
    if "output_subdirectory" in value and value["output_subdirectory"] is not None:
        subdir = str(value["output_subdirectory"]).strip()
        if subdir:
            if subdir in {".", ".."} or not _OUTPUT_SUBDIR_RE.fullmatch(subdir):
                raise ValueError("output.output_subdirectory must be a safe folder name (letters, numbers, ., _, -)")
            result["output_subdirectory"] = subdir
    return result or None



_SUPPORTED_DEVICE_TYPE_IDS = frozenset(
    str(item["id"]).strip().lower()
    for item in SUPPORTED_DEVICE_TYPES
    if isinstance(item, dict) and str(item.get("id") or "").strip()
)


def _is_supported_device_type(device_type: Any) -> bool:
    raw = str(device_type or "").strip().lower()
    if not raw:
        return False
    normalized = _DEVICE_TYPE_MAP.get(raw, raw)
    return normalized in _SUPPORTED_DEVICE_TYPE_IDS


_REPORT_DEFENSIVE_PATH_RE = re.compile(
    r"(?<![A-Za-z0-9_:/.-])/(?:var/(?:lib|log|run|tmp|spool|cache)|opt/(?:ont|minknow|local)|home/[A-Za-z0-9._-]+|etc/[A-Za-z0-9._-]+|tmp/[A-Za-z0-9._-]+|mnt/[A-Za-z0-9._-]+|usr/(?:local|share|lib|bin)|srv/[A-Za-z0-9._-]+|root/[A-Za-z0-9._-]+|Users/[A-Za-z0-9._-]+|Volumes/[A-Za-z0-9._-]+|private/(?:var|tmp|etc))(?:/[^\s\"'<>`,)}\]\\]*)*|[A-Za-z]:\\(?:[^\s\"'<>`,)}\]\\]+)"
)
_REPORT_REDACTED_PATH = "<redacted-path>"


def _scrub_report_json_value(value: Any) -> Any:
    if isinstance(value, str):
        return _REPORT_DEFENSIVE_PATH_RE.sub(_REPORT_REDACTED_PATH, value)
    if isinstance(value, list):
        return [_scrub_report_json_value(item) for item in value]
    if isinstance(value, dict):
        return {
            (_REPORT_DEFENSIVE_PATH_RE.sub(_REPORT_REDACTED_PATH, k) if isinstance(k, str) else k): _scrub_report_json_value(v)
            for k, v in value.items()
        }
    return value


def _scrub_report_content(content: str, *, report_format: str | None = None) -> str:
    """Defense-in-depth host-path redaction (authoritative structural scrubber lives in ont_minknow_telemetry)."""
    if not content:
        return ""
    fmt = str(report_format or "").strip().lower()
    if fmt == "json" or (not fmt and content.lstrip().startswith(("{", "["))):
        try:
            return json.dumps(_scrub_report_json_value(json.loads(content)), ensure_ascii=False, separators=(",", ":"))
        except json.JSONDecodeError:
            pass
    return _REPORT_DEFENSIVE_PATH_RE.sub(_REPORT_REDACTED_PATH, content)


def _catalog_blockers(host_payload: dict[str, Any]) -> list[str]:
    public_reasons = {
        "flowcell_absent",
        "position_already_running",
        "kit_missing",
        "basecalling_model_missing",
        "output_directory_missing",
        "protocol_unavailable",
        "unsupported_device_type",
    }
    blockers: list[str] = []
    for item in host_payload.get("blockers") or []:
        reason = str(item)
        public_reason = reason if reason in public_reasons else "host_preflight_unavailable"
        if public_reason not in blockers:
            blockers.append(public_reason)
    if "device_type" in host_payload and not _is_supported_device_type(host_payload.get("device_type")):
        if "unsupported_device_type" not in blockers:
            blockers.append("unsupported_device_type")
    if not str(host_payload.get("protocol_id") or "").strip() and "protocol_unavailable" not in blockers:
        blockers.append("protocol_unavailable")
    return blockers


def _normalize_position_payload(payload: dict[str, Any]) -> dict[str, Any]:
    nested = payload.get("position") if isinstance(payload, dict) else None
    return nested if isinstance(nested, dict) else payload


def _utc_now() -> datetime:
    return datetime.now(timezone.utc).replace(tzinfo=None)


def _json_datetime(value: datetime) -> str:
    normalized = value
    if normalized.tzinfo is not None:
        normalized = normalized.astimezone(timezone.utc).replace(tzinfo=None)
    return f"{normalized.isoformat(timespec='microseconds')}Z"


def _flowcell_present(position: dict[str, Any]) -> bool:
    flow_cell = position.get("flow_cell") if isinstance(position, dict) else None
    return isinstance(flow_cell, dict) and flow_cell.get("present") is True


def build_start_preflight(
    *,
    position: dict[str, Any],
    kit: str | None,
    basecalling_enabled: bool = True,
    basecalling_options: dict[str, Any] | None = None,
    output_directories: dict[str, Any] | None = None,
    protocol_id: str | None = None,
) -> dict[str, Any]:
    blockers: list[str] = []
    if "device_type" in position and not _is_supported_device_type(position.get("device_type")):
        blockers.append("unsupported_device_type")
    if not _flowcell_present(position):
        blockers.append("flowcell_absent")
    if bool(position.get("running")):
        blockers.append("position_already_running")
    if not str(kit or "").strip():
        blockers.append("kit_missing")
    if basecalling_enabled and not (basecalling_options or {}).get("simplex_models"):
        blockers.append("basecalling_model_missing")
    if not output_directories:
        blockers.append("output_directory_missing")

    return {
        "position": position.get("position"),
        "device_type": position.get("device_type"),
        "can_start": not blockers,
        "blockers": blockers,
        "protocol_id": protocol_id,
        "kit": kit,
        "basecalling_enabled": bool(basecalling_enabled),
        "basecalling_options": basecalling_options or {},
        "output_directories": output_directories or {},
        "flow_cell": position.get("flow_cell") or {"present": False},
        "fake_or_demo_devices": False,
    }


def refresh_position_state(position: str) -> dict[str, Any]:
    quoted = urllib.parse.quote(str(position), safe="")
    try:
        host_payload = request_host_agent("POST", f"/ont/positions/{quoted}/refresh", {"confirm_refresh": True})
    except HostAgentRequestError as exc:
        if exc.status_code == 404:
            raise KeyError(position) from exc
        raise
    if not isinstance(host_payload, dict):
        raise RuntimeError(f"host-agent returned non-object refresh payload: {host_payload!r}")
    safe_position = _public_ont_device(_normalize_position_payload(host_payload))
    if safe_position is None:
        raise ValueError("position refresh returned an invalid position payload")
    return {
        "action": "refresh",
        "detail": "Re-read the ONT position state without a power cycle.",
        "position": safe_position,
        "fake_or_demo_devices": False,
    }


def restart_position(position: str, *, confirm_restart: bool, force: bool = False) -> dict[str, Any]:
    if confirm_restart is not True:
        raise ValueError("confirm_restart=true is required before requesting an ONT instrument restart")
    if not isinstance(force, bool):
        raise ValueError("force must be boolean")
    quoted = urllib.parse.quote(str(position), safe="")
    body: dict[str, Any] = {"confirm_restart": True}
    if force is True:
        body["force"] = True
    try:
        host_payload = request_host_agent(
            "POST",
            f"/ont/positions/{quoted}/restart",
            body,
        )
    except HostAgentRequestError as exc:
        if exc.status_code == 404:
            raise KeyError(position) from exc
        raise
    if not isinstance(host_payload, dict):
        raise RuntimeError(f"host-agent returned non-object restart payload: {host_payload!r}")
    return {
        "action": "restart",
        "detail": _sanitize_label(host_payload.get("detail"), "ONT restart request completed."),
        "position": position,
        "accepted": host_payload.get("accepted") is True,
        "fake_or_demo_devices": False,
    }


def _sanitize_output_directories_map(raw: Any) -> dict[str, str]:
    if not isinstance(raw, dict):
        return {}
    cleaned: dict[str, str] = {}
    for key in ("output", "reads", "log"):
        val = raw.get(key)
        if isinstance(val, str):
            text = val.strip()
            if text and len(text) <= 500 and "\x00" not in text and "\n" not in text and "\r" not in text:
                cleaned[key] = text
    return cleaned


def get_position_output_directories(position: str) -> dict[str, Any]:
    quoted = urllib.parse.quote(str(position), safe="")
    try:
        host_payload = request_host_agent("GET", f"/ont/positions/{quoted}/output-directories", timeout=15.0)
    except HostAgentRequestError as exc:
        if exc.status_code == 404:
            raise KeyError(position) from exc
        raise
    if not isinstance(host_payload, dict):
        raise RuntimeError("host-agent returned non-object output-directories payload")
    return {
        "position": position,
        "output_directories": _sanitize_output_directories_map(host_payload.get("output_directories")),
        "fake_or_demo_devices": False,
    }


def set_position_reads_directory(position: str, *, path: str) -> dict[str, Any]:
    cleaned = str(path or "").strip()
    if not cleaned or "\x00" in cleaned or "\n" in cleaned or "\r" in cleaned or not os.path.isabs(cleaned):
        raise ValueError("path must be a non-empty absolute directory path")
    quoted = urllib.parse.quote(str(position), safe="")
    try:
        host_payload = request_host_agent(
            "POST",
            f"/ont/positions/{quoted}/reads-directory",
            {"path": cleaned},
            timeout=15.0,
        )
    except HostAgentRequestError as exc:
        if exc.status_code == 404:
            raise KeyError(position) from exc
        raise
    if not isinstance(host_payload, dict):
        raise RuntimeError("host-agent returned non-object reads-directory payload")
    dirs = _sanitize_output_directories_map(host_payload.get("output_directories"))
    reads_dir = host_payload.get("reads_directory")
    safe_reads = reads_dir.strip() if isinstance(reads_dir, str) and reads_dir.strip() and "\x00" not in reads_dir else dirs.get("reads", cleaned)
    return {
        "position": position,
        "reads_directory": safe_reads,
        "output_directories": dirs,
        "fake_or_demo_devices": False,
    }


def clear_position_protocol_history(
    position: str,
    *,
    protocol_ids: list[str] | None = None,
    clear_all: bool = False,
) -> dict[str, Any]:
    if not isinstance(clear_all, bool):
        raise ValueError("clear_all must be boolean")
    body: dict[str, Any] = {"clear_all": clear_all}
    if not clear_all:
        cleaned_ids = [str(item).strip() for item in (protocol_ids or []) if isinstance(item, str) and str(item).strip()]
        if not cleaned_ids:
            raise ValueError("Provide non-empty protocol_ids or set clear_all=true")
        body["protocol_ids"] = cleaned_ids
    quoted = urllib.parse.quote(str(position), safe="")
    try:
        host_payload = request_host_agent(
            "POST",
            f"/ont/positions/{quoted}/clear-history",
            body,
            timeout=20.0,
        )
    except HostAgentRequestError as exc:
        if exc.status_code == 404:
            raise KeyError(position) from exc
        raise
    if not isinstance(host_payload, dict):
        raise RuntimeError("host-agent returned non-object clear-history payload")
    raw_cleared = host_payload.get("cleared_protocol_ids")
    cleared = [
        str(item).strip()
        for item in (raw_cleared if isinstance(raw_cleared, list) else [])
        if isinstance(item, str) and item.strip()
    ]
    return {
        "position": position,
        "cleared_protocol_ids": cleared,
        "cleared_count": _safe_int(host_payload.get("cleared_count")) if _safe_int(host_payload.get("cleared_count")) is not None else len(cleared),
        "fake_or_demo_devices": False,
    }


def send_position_log_note(
    position: str,
    *,
    message: str,
    severity: str = "info",
    identifier: str | None = None,
) -> dict[str, Any]:
    cleaned_msg = str(message or "").strip()
    if not cleaned_msg or len(cleaned_msg) > 2000:
        raise ValueError("message must be 1 to 2000 characters")
    sev = str(severity or "info").strip().lower()
    if sev not in {"info", "warning", "error"}:
        raise ValueError("severity must be 'info', 'warning', or 'error'")
    body: dict[str, Any] = {"message": cleaned_msg, "severity": sev}
    if identifier is not None:
        cleaned_id = str(identifier).strip()
        if not cleaned_id or len(cleaned_id) > 128:
            raise ValueError("identifier must be 1 to 128 characters")
        body["identifier"] = cleaned_id
    quoted = urllib.parse.quote(str(position), safe="")
    try:
        host_payload = request_host_agent(
            "POST",
            f"/ont/positions/{quoted}/log-note",
            body,
            timeout=15.0,
        )
    except HostAgentRequestError as exc:
        if exc.status_code == 404:
            raise KeyError(position) from exc
        raise
    if not isinstance(host_payload, dict):
        raise RuntimeError("host-agent returned non-object log-note payload")
    return {
        "position": position,
        "sent": host_payload.get("sent", True) is not False,
        "severity": _safe_enum(host_payload.get("severity")) or sev,
        "identifier": _safe_short_str(host_payload.get("identifier"), max_len=128) or body.get("identifier", "bms.operator_note"),
        "fake_or_demo_devices": False,
    }


def dump_position_state(position: str) -> dict[str, Any]:
    quoted = urllib.parse.quote(str(position), safe="")
    try:
        host_payload = request_host_agent(
            "POST",
            f"/ont/positions/{quoted}/dump-state",
            {},
            timeout=15.0,
        )
    except HostAgentRequestError as exc:
        if exc.status_code == 404:
            raise KeyError(position) from exc
        raise
    if not isinstance(host_payload, dict):
        raise RuntimeError("host-agent returned non-object dump-state payload")
    return {
        "position": position,
        "dumped": host_payload.get("dumped", True) is not False,
        "detail": _sanitize_label(host_payload.get("detail"), "Device state diagnostic dump triggered in MinKNOW log."),
        "fake_or_demo_devices": False,
    }


def set_position_bias_voltage(position: str, *, bias_voltage: float) -> dict[str, Any]:
    if isinstance(bias_voltage, bool) or not isinstance(bias_voltage, (int, float)) or not math.isfinite(float(bias_voltage)):
        raise ValueError("bias_voltage must be a finite number between -300 and 300 mV")
    val = float(bias_voltage)
    if not -300.0 <= val <= 300.0:
        raise ValueError("bias_voltage must be between -300 and 300 mV")
    quoted = urllib.parse.quote(str(position), safe="")
    try:
        host_payload = request_host_agent(
            "POST",
            f"/ont/positions/{quoted}/bias-voltage",
            {"bias_voltage": val},
            timeout=15.0,
        )
    except HostAgentRequestError as exc:
        if exc.status_code == 404:
            raise KeyError(position) from exc
        raise
    if not isinstance(host_payload, dict):
        raise RuntimeError("host-agent returned non-object bias-voltage payload")
    observed = _safe_float(host_payload.get("bias_voltage"))
    return {
        "position": position,
        "bias_voltage": observed if observed is not None else val,
        "fake_or_demo_devices": False,
    }


def set_position_sample_rate(position: str, *, sample_rate: int) -> dict[str, Any]:
    if isinstance(sample_rate, bool) or not isinstance(sample_rate, int) or not 1000 <= sample_rate <= 20000:
        raise ValueError("sample_rate must be an integer between 1000 and 20000 Hz")
    quoted = urllib.parse.quote(str(position), safe="")
    try:
        host_payload = request_host_agent(
            "POST",
            f"/ont/positions/{quoted}/sample-rate",
            {"sample_rate": sample_rate},
            timeout=15.0,
        )
    except HostAgentRequestError as exc:
        if exc.status_code == 404:
            raise KeyError(position) from exc
        raise
    if not isinstance(host_payload, dict):
        raise RuntimeError("host-agent returned non-object sample-rate payload")
    real_sr = _safe_int(host_payload.get("real_sample_rate"))
    return {
        "position": position,
        "sample_rate": sample_rate,
        "real_sample_rate": real_sr if real_sr is not None else sample_rate,
        "fake_or_demo_devices": False,
    }


def reset_position_device_settings(position: str, *, confirm: bool) -> dict[str, Any]:
    if confirm is not True:
        raise ValueError("confirm must be literal true")
    quoted = urllib.parse.quote(str(position), safe="")
    try:
        host_payload = request_host_agent(
            "POST",
            f"/ont/positions/{quoted}/reset-settings",
            {"confirm": True},
            timeout=20.0,
        )
    except HostAgentRequestError as exc:
        if exc.status_code == 404:
            raise KeyError(position) from exc
        raise
    if not isinstance(host_payload, dict):
        raise RuntimeError("host-agent returned non-object reset-settings payload")
    return {
        "position": position,
        "reset": host_payload.get("reset", True) is not False,
        "detail": _sanitize_label(host_payload.get("detail"), "MinKNOW device settings reset to defaults."),
        "fake_or_demo_devices": False,
    }


def get_position_analysis_state(position: str) -> dict[str, Any]:
    quoted = urllib.parse.quote(str(position), safe="")
    try:
        host_payload = request_host_agent(
            "GET",
            f"/ont/positions/{quoted}/analysis-state",
            timeout=15.0,
        )
    except HostAgentRequestError as exc:
        if exc.status_code == 404:
            raise KeyError(position) from exc
        raise
    if not isinstance(host_payload, dict):
        raise RuntimeError("host-agent returned non-object analysis-state payload")
    return {
        "position": position,
        "analysis_enabled": host_payload.get("analysis_enabled") is True,
        "basecalling_enabled": host_payload.get("basecalling_enabled") is True,
        "fake_or_demo_devices": False,
    }


def set_position_analysis_state(position: str, *, enable: bool) -> dict[str, Any]:
    if not isinstance(enable, bool):
        raise ValueError("enable must be boolean")
    quoted = urllib.parse.quote(str(position), safe="")
    try:
        host_payload = request_host_agent(
            "POST",
            f"/ont/positions/{quoted}/analysis-state",
            {"enable": enable},
            timeout=15.0,
        )
    except HostAgentRequestError as exc:
        if exc.status_code == 404:
            raise KeyError(position) from exc
        raise
    if not isinstance(host_payload, dict):
        raise RuntimeError("host-agent returned non-object analysis-state payload")
    bc = host_payload.get("basecalling_enabled")
    return {
        "position": position,
        "analysis_enabled": host_payload.get("analysis_enabled", enable) is True,
        "basecalling_enabled": bc if isinstance(bc, bool) else None,
        "fake_or_demo_devices": False,
    }


def set_position_temperature(position: str, *, temperature: float) -> dict[str, Any]:
    if isinstance(temperature, bool) or not isinstance(temperature, (int, float)) or not math.isfinite(float(temperature)):
        raise ValueError("temperature must be a finite number from 15.0 to 45.0")
    value = float(temperature)
    if not 15.0 <= value <= 45.0:
        raise ValueError("temperature must be between 15.0 and 45.0 °C")
    quoted = urllib.parse.quote(str(position), safe="")
    try:
        host_payload = request_host_agent(
            "POST",
            f"/ont/positions/{quoted}/temperature",
            {"temperature": value},
            timeout=15.0,
        )
    except HostAgentRequestError as exc:
        if exc.status_code == 404:
            raise KeyError(position) from exc
        raise
    if not isinstance(host_payload, dict):
        raise RuntimeError("host-agent returned non-object temperature payload")
    raw_temp = host_payload.get("temperature") if isinstance(host_payload.get("temperature"), dict) else host_payload
    return {
        "position": position,
        "temperature": _public_temperature(raw_temp),
        "detail": _sanitize_label(host_payload.get("detail"), f"Target temperature set to {value:g} °C."),
        "fake_or_demo_devices": False,
    }


def set_position_flow_cell_identity(
    position: str,
    *,
    flow_cell_id: str | None = None,
    product_code: str | None = None,
) -> dict[str, Any]:
    body: dict[str, Any] = {}
    if flow_cell_id is not None:
        cleaned_fc = str(flow_cell_id).strip()
        if cleaned_fc and not _SAFE_IDENT_RE.fullmatch(cleaned_fc):
            raise ValueError("flow_cell_id must be 1-64 characters of letters, numbers, ., _, or -")
        body["flow_cell_id"] = cleaned_fc
    if product_code is not None:
        cleaned_pc = str(product_code).strip()
        if cleaned_pc and not _SAFE_IDENT_RE.fullmatch(cleaned_pc):
            raise ValueError("product_code must be 1-64 characters of letters, numbers, ., _, or -")
        body["product_code"] = cleaned_pc
    if not body:
        raise ValueError("provide flow_cell_id and/or product_code")
    quoted = urllib.parse.quote(str(position), safe="")
    try:
        host_payload = request_host_agent(
            "POST",
            f"/ont/positions/{quoted}/flow-cell-identity",
            body,
            timeout=15.0,
        )
    except HostAgentRequestError as exc:
        if exc.status_code == 404:
            raise KeyError(position) from exc
        raise
    if not isinstance(host_payload, dict):
        raise RuntimeError("host-agent returned non-object flow-cell identity payload")
    raw_fc = host_payload.get("flow_cell") if isinstance(host_payload.get("flow_cell"), dict) else host_payload
    return {
        "position": position,
        "flow_cell": _public_flow_cell(raw_fc),
        "detail": _sanitize_label(host_payload.get("detail"), "Updated user-specified flow cell identity."),
        "fake_or_demo_devices": False,
    }


def increment_position_flow_cell_wash(position: str, *, confirm_increment: bool) -> dict[str, Any]:
    if confirm_increment is not True:
        raise ValueError("confirm_increment=true is required before incrementing flow cell wash count")
    quoted = urllib.parse.quote(str(position), safe="")
    try:
        host_payload = request_host_agent(
            "POST",
            f"/ont/positions/{quoted}/flow-cell-wash",
            {"confirm_increment": True},
            timeout=15.0,
        )
    except HostAgentRequestError as exc:
        if exc.status_code == 404:
            raise KeyError(position) from exc
        raise
    if not isinstance(host_payload, dict):
        raise RuntimeError("host-agent returned non-object flow-cell wash payload")
    raw_fc = host_payload.get("flow_cell") if isinstance(host_payload.get("flow_cell"), dict) else host_payload
    return {
        "position": position,
        "flow_cell": _public_flow_cell(raw_fc),
        "detail": _sanitize_label(host_payload.get("detail"), "Incremented flow cell wash count."),
        "fake_or_demo_devices": False,
    }


def start_flow_cell_check(position: str, *, confirm_start: bool) -> dict[str, Any]:
    if confirm_start is not True:
        raise ValueError("confirm_start=true is required before starting a flow cell check")
    quoted = urllib.parse.quote(str(position), safe="")
    try:
        host_payload = request_host_agent(
            "POST",
            f"/ont/positions/{quoted}/flow-cell-check",
            {"confirm_start": True},
            timeout=30.0,
        )
    except HostAgentRequestError as exc:
        if exc.status_code == 404:
            raise KeyError(position) from exc
        raise
    if not isinstance(host_payload, dict):
        raise RuntimeError("host-agent returned non-object flow-cell-check payload")
    return {
        "run_id": _safe_short_str(host_payload.get("run_id"), max_len=128) or "",
        "position": position,
        "flow_cell_id": _safe_short_str(host_payload.get("flow_cell_id"), max_len=64),
        "product_code": _safe_short_str(host_payload.get("product_code"), max_len=64),
        "status": _safe_enum(host_payload.get("status")) or "starting",
        "fake_or_demo_devices": False,
    }


def list_flow_cell_checks(position: str) -> dict[str, Any]:
    quoted = urllib.parse.quote(str(position), safe="")
    try:
        host_payload = request_host_agent("GET", f"/ont/positions/{quoted}/flow-cell-checks", timeout=20.0)
    except HostAgentRequestError as exc:
        if exc.status_code == 404:
            raise KeyError(position) from exc
        raise
    if not isinstance(host_payload, dict):
        raise RuntimeError("host-agent returned non-object flow-cell-checks payload")
    checks: list[dict[str, Any]] = []
    for item in (host_payload.get("checks") or [])[:100]:
        if not isinstance(item, dict):
            continue
        run_id = _safe_short_str(item.get("run_id"), max_len=128)
        if not run_id:
            continue
        pore_count = _safe_int(item.get("total_pore_count"))
        checks.append(
            {
                "run_id": run_id,
                "flow_cell_id": _safe_short_str(item.get("flow_cell_id"), max_len=64),
                "product_code": _safe_short_str(item.get("product_code"), max_len=64),
                "passed": item.get("passed") is True,
                "total_pore_count": pore_count if pore_count is not None else 0,
                "started_at": _safe_int(item.get("started_at")),
                "completed_at": _safe_int(item.get("completed_at")),
                "state": _safe_enum(item.get("state")) or "unknown",
            }
        )
    return {
        "position": position,
        "checks": checks,
        "fake_or_demo_devices": False,
    }


def start_hardware_check(position: str, *, confirm_start: bool) -> dict[str, Any]:
    if confirm_start is not True:
        raise ValueError("confirm_start=true is required before starting a hardware check")
    quoted = urllib.parse.quote(str(position), safe="")
    try:
        host_payload = request_host_agent(
            "POST",
            f"/ont/positions/{quoted}/hardware-check",
            {"confirm_start": True},
            timeout=30.0,
        )
    except HostAgentRequestError as exc:
        if exc.status_code == 404:
            raise KeyError(position) from exc
        raise
    if not isinstance(host_payload, dict):
        raise RuntimeError("host-agent returned non-object hardware-check payload")
    return {
        "hardware_check_id": _safe_short_str(host_payload.get("hardware_check_id") or host_payload.get("run_id"), max_len=128) or "",
        "position": position,
        "status": _safe_enum(host_payload.get("status")) or "running",
        "fake_or_demo_devices": False,
    }


def stop_hardware_check(check_id: str, *, confirm_stop: bool) -> dict[str, Any]:
    if confirm_stop is not True:
        raise ValueError("confirm_stop=true is required before stopping a hardware check")
    cleaned = str(check_id or "").strip()
    if not _SAFE_RUN_ID_RE.fullmatch(cleaned):
        raise ValueError("invalid hardware_check_id")
    quoted = urllib.parse.quote(cleaned, safe="")
    try:
        host_payload = request_host_agent(
            "POST",
            f"/ont/hardware-checks/{quoted}/stop",
            {"confirm_stop": True},
            timeout=20.0,
        )
    except HostAgentRequestError as exc:
        if exc.status_code == 404:
            raise KeyError(cleaned) from exc
        raise
    if not isinstance(host_payload, dict):
        raise RuntimeError("host-agent returned non-object hardware-check stop payload")
    return {
        "hardware_check_id": cleaned,
        "status": _safe_enum(host_payload.get("status")) or "stopping",
        "stopped": host_payload.get("stopped", True) is not False,
        "detail": _sanitize_label(host_payload.get("detail"), "Hardware check stop requested."),
        "fake_or_demo_devices": False,
    }


def list_hardware_checks(position: str | None = None) -> dict[str, Any]:
    query = {"position": position.strip()} if position and position.strip() else None
    host_payload = request_host_agent("GET", "/ont/hardware-checks", query=query, timeout=20.0)
    if not isinstance(host_payload, dict):
        raise RuntimeError("host-agent returned non-object hardware-checks payload")
    checks: list[dict[str, Any]] = []
    for item in (host_payload.get("hardware_checks") or [])[:50]:
        if not isinstance(item, dict):
            continue
        cid = _safe_short_str(item.get("hardware_check_id") or item.get("id"), max_len=128)
        if not cid:
            continue
        positions: list[dict[str, Any]] = []
        for pos in (item.get("positions") or [])[:64]:
            if not isinstance(pos, dict):
                continue
            positions.append(
                {
                    "position_id": _safe_short_str(pos.get("position_id"), max_len=64) or "",
                    "device_type": _safe_short_str(pos.get("device_type"), max_len=32) or "unknown",
                    "status": _safe_enum(pos.get("status")) or "unknown",
                    "failure_reason": _safe_text(pos.get("failure_reason"), max_len=240) or "",
                    "adapter_id": _safe_short_str(pos.get("adapter_id"), max_len=64),
                }
            )
        overall = item.get("overall_result")
        progress_pct = _safe_int(item.get("progress_percent"))
        eta_s = _safe_int(item.get("progress_eta_seconds"))
        checks.append(
            {
                "hardware_check_id": cid,
                "state": _safe_enum(item.get("state")) or "unknown",
                "progress_percent": progress_pct if progress_pct is not None else 0,
                "progress_eta_seconds": eta_s if eta_s is not None else 0,
                "overall_result": overall if isinstance(overall, bool) else None,
                "started_at": _safe_int(item.get("started_at")),
                "completed_at": _safe_int(item.get("completed_at")),
                "positions": positions,
            }
        )
    return {
        "hardware_checks": checks,
        "fake_or_demo_devices": False,
    }


def get_hardware_check_report(check_id: str) -> dict[str, Any]:
    cleaned = str(check_id or "").strip()
    if not _SAFE_RUN_ID_RE.fullmatch(cleaned):
        raise ValueError("invalid hardware_check_id")
    quoted = urllib.parse.quote(cleaned, safe="")
    try:
        host_payload = request_host_agent("GET", f"/ont/hardware-checks/{quoted}/report", timeout=30.0)
    except HostAgentRequestError as exc:
        if exc.status_code == 404:
            raise KeyError(cleaned) from exc
        raise
    if not isinstance(host_payload, dict):
        raise RuntimeError("host-agent returned non-object hardware-check report payload")
    rep_fmt = _safe_short_str(host_payload.get("format"), max_len=16) or "json"
    return {
        "hardware_check_id": cleaned,
        "format": rep_fmt,
        "content": _scrub_report_content(str(host_payload.get("content") or ""), report_format=rep_fmt),
        "fake_or_demo_devices": False,
    }


async def validate_reference_inputs(
    *,
    reference_path: str | None = None,
    reference_molbio_sequence_id: str | None = None,
    reference_molbio_revision_id: str | None = None,
    bed_path: str | None = None,
) -> dict[str, Any]:
    """Validate either an uploaded reference file or a MolBio library sequence against MinKNOW."""
    molbio_meta: dict[str, Any] | None = None
    if reference_molbio_sequence_id and not (reference_path and str(reference_path).strip()):
        staged_path, molbio_meta = await resolve_molbio_reference_fasta(
            reference_molbio_sequence_id,
            reference_molbio_revision_id,
            label="reference",
        )
        body: dict[str, Any] = {"reference_path": staged_path}
        if bed_path is not None and str(bed_path).strip():
            resolved_bed = _resolve_uploaded_input_file(bed_path, label="BED")
            if resolved_bed:
                body["bed_path"] = resolved_bed
        host_payload = await asyncio.to_thread(request_host_agent, "POST", "/ont/validate-reference", body, timeout=30.0)
        if not isinstance(host_payload, dict):
            raise RuntimeError("host-agent returned non-object reference validation payload")
        out = _format_reference_validation_response(host_payload)
        out["molbio_reference"] = molbio_meta
        return out
    if not reference_path or not str(reference_path).strip():
        raise ValueError("Provide reference_path or reference_molbio_sequence_id")
    return await asyncio.to_thread(validate_reference_files, reference_path=reference_path, bed_path=bed_path)


def _format_reference_validation_response(host_payload: dict[str, Any]) -> dict[str, Any]:
    ref_raw = host_payload.get("reference") if isinstance(host_payload.get("reference"), dict) else {}
    bed_raw = host_payload.get("bed") if isinstance(host_payload.get("bed"), dict) else None
    ref_valid = ref_raw.get("valid") is True
    ref_error = _safe_text(ref_raw.get("error"), max_len=280)
    if not ref_valid and ref_raw.get("error") is not None and not ref_error:
        ref_error = "Reference validation failed"
    bed_out = None
    if bed_raw is not None:
        bed_valid = bed_raw.get("valid") is True
        bed_error = _safe_text(bed_raw.get("error"), max_len=280)
        if not bed_valid and bed_raw.get("error") is not None and not bed_error:
            bed_error = "BED validation failed"
        bed_out = {
            "valid": bed_valid,
            "error": bed_error,
        }
    return {
        "valid": host_payload.get("valid") is True,
        "reference": {
            "valid": ref_valid,
            "sequence_count": _safe_int(ref_raw.get("sequence_count")),
            "total_length": _safe_int(ref_raw.get("total_length")),
            "error": ref_error,
        },
        "bed": bed_out,
    }


def validate_reference_files(*, reference_path: str, bed_path: str | None = None) -> dict[str, Any]:
    """Validate uploaded reference FASTA/MMI and optional BED via MinKNOW manager."""
    resolved_ref = _resolve_uploaded_input_file(reference_path, label="reference")
    if not resolved_ref:
        raise ValueError("reference_path is required")
    body: dict[str, Any] = {"reference_path": resolved_ref}
    if bed_path is not None and str(bed_path).strip():
        resolved_bed = _resolve_uploaded_input_file(bed_path, label="BED")
        if resolved_bed:
            body["bed_path"] = resolved_bed
    host_payload = request_host_agent("POST", "/ont/validate-reference", body, timeout=30.0)
    if not isinstance(host_payload, dict):
        raise RuntimeError("host-agent returned non-object reference validation payload")
    ref_raw = host_payload.get("reference") if isinstance(host_payload.get("reference"), dict) else {}
    bed_raw = host_payload.get("bed") if isinstance(host_payload.get("bed"), dict) else None
    ref_valid = ref_raw.get("valid") is True
    ref_error = _safe_text(ref_raw.get("error"), max_len=280)
    if not ref_valid and ref_raw.get("error") is not None and not ref_error:
        ref_error = "Reference validation failed"
    bed_out = None
    if bed_raw is not None:
        bed_valid = bed_raw.get("valid") is True
        bed_error = _safe_text(bed_raw.get("error"), max_len=280)
        if not bed_valid and bed_raw.get("error") is not None and not bed_error:
            bed_error = "BED validation failed"
        bed_out = {
            "valid": bed_valid,
            "error": bed_error,
        }
    return {
        "valid": host_payload.get("valid") is True,
        "reference": {
            "valid": ref_valid,
            "sequence_count": _safe_int(ref_raw.get("sequence_count")),
            "total_length": _safe_int(ref_raw.get("total_length")),
            "error": ref_error,
        },
        "bed": bed_out,
    }


def _normalized_state(value: Any, *, fallback: str | None = None) -> str:
    raw = str(value or "").strip().lower()
    if not raw and fallback:
        return fallback
    aliases = {
        "active": "running",
        "paused": "paused",
        "phase_paused": "paused",
        "protocol_paused": "paused",
        "protocol_state_paused": "paused",
        "pausing": "paused",
        "phase_pausing": "paused",
        "complete": "completed",
        "stop": "stopped",
        "stopped_by_operator": "stopped",
        "error": "failed",
    }
    state = aliases.get(raw, raw)
    if state not in RUN_STATES:
        raise ValueError(f"unrecognized ONT instrument run state: {value!r}")
    return state


def _validate_state_edge(previous: str, next_state: str) -> None:
    if next_state not in _ALLOWED_STATE_EDGES[previous]:
        raise InstrumentRunStateTransitionError(
            f"invalid ONT instrument run state transition: {previous!r} -> {next_state!r}"
        )


def _lexical_absolute_path(value: Any) -> Path | None:
    raw = str(value or "").strip()
    if not raw or len(raw) > 2048 or not os.path.isabs(raw):
        return None
    if any(component in {".", ".."} for component in raw.split(os.sep)):
        return None
    return Path(os.path.abspath(raw))


def _approved_output_roots(record: OntInstrumentRun) -> tuple[Path, ...]:
    """Return only explicit MinKNOW output/read roots bound to this run."""
    configured = record.output_directories if isinstance(record.output_directories, dict) else {}
    roots: list[Path] = []
    for key in ("output", "reads"):
        root = _lexical_absolute_path(configured.get(key))
        if root is not None and root not in roots:
            roots.append(root)
    return tuple(roots)


def terminal_artifact_roots(record: OntInstrumentRun, *server_roots: Path) -> tuple[Path, ...]:
    """Roots a sealed terminal manifest may reference for this exact run.

    Manifest artifacts are admitted below the run's own MinKNOW output/read
    roots when the manifest is sealed. Receivers must accept that same bound
    set (plus their server-owned roots), never an arbitrary host path.
    """
    roots: list[Path] = []
    for root in (*server_roots, *_approved_output_roots(record)):
        candidate = Path(root)
        if candidate not in roots:
            roots.append(candidate)
    return tuple(roots)


def _open_absolute_directory_nofollow(path: Path) -> int:
    flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC
    current_fd = os.open(os.sep, flags)
    try:
        for component in path.parts[1:]:
            next_fd = os.open(component, flags, dir_fd=current_fd)
            os.close(current_fd)
            current_fd = next_fd
        return current_fd
    except Exception:
        os.close(current_fd)
        raise


def _open_approved_regular_file(path_value: Any, approved_roots: tuple[Path, ...]) -> tuple[int, Path]:
    """Open one path relative to a pinned approved-root descriptor without following links."""
    candidate = _lexical_absolute_path(path_value)
    if candidate is None:
        raise ValueError("ONT artifact path is not a canonical absolute path")
    for root in approved_roots:
        try:
            relative = candidate.relative_to(root)
        except ValueError:
            continue
        if not relative.parts:
            continue
        root_fd = _open_absolute_directory_nofollow(root)
        parent_fd = root_fd
        try:
            for component in relative.parts[:-1]:
                child_fd = os.open(
                    component,
                    os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC,
                    dir_fd=parent_fd,
                )
                if parent_fd != root_fd:
                    os.close(parent_fd)
                parent_fd = child_fd
            file_fd = os.open(
                relative.parts[-1],
                os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC,
                dir_fd=parent_fd,
            )
            if not stat.S_ISREG(os.fstat(file_fd).st_mode):
                os.close(file_fd)
                raise ValueError("ONT artifact is not a regular file")
            return file_fd, candidate
        finally:
            if parent_fd != root_fd:
                os.close(parent_fd)
            os.close(root_fd)
    raise ValueError("ONT artifact is outside configured MinKNOW output roots")


def _stat_approved_regular_file(path_value: Any, approved_roots: tuple[Path, ...]) -> tuple[os.stat_result, Path]:
    """Stat one path relative to a pinned approved-root descriptor without following links."""
    candidate = _lexical_absolute_path(path_value)
    if candidate is None:
        raise ValueError("ONT artifact path is not a canonical absolute path")
    for root in approved_roots:
        try:
            relative = candidate.relative_to(root)
        except ValueError:
            continue
        if not relative.parts:
            continue
        root_fd = _open_absolute_directory_nofollow(root)
        parent_fd = root_fd
        try:
            for component in relative.parts[:-1]:
                child_fd = os.open(
                    component,
                    os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC,
                    dir_fd=parent_fd,
                )
                if parent_fd != root_fd:
                    os.close(parent_fd)
                parent_fd = child_fd
            st = os.stat(relative.parts[-1], dir_fd=parent_fd, follow_symlinks=False)
            if not stat.S_ISREG(st.st_mode):
                raise ValueError("ONT artifact is not a regular file")
            return st, candidate
        finally:
            if parent_fd != root_fd:
                os.close(parent_fd)
            os.close(root_fd)
    raise ValueError("ONT artifact is outside configured MinKNOW output roots")


def _existing_output_files(
    raw_files: Any,
    *,
    approved_roots: tuple[Path, ...] = (),
) -> dict[str, list[str]]:
    """Accept only symlink-safe regular files beneath explicit MinKNOW roots."""
    normalized: dict[str, list[str]] = {"fastq": [], "pod5": [], "bam": []}
    if not isinstance(raw_files, dict):
        return normalized
    for kind in normalized:
        values = raw_files.get(kind) or []
        if isinstance(values, str):
            values = [values]
        if not isinstance(values, list):
            continue
        for value in values[:MAX_RECORDED_OUTPUT_FILES]:
            if not isinstance(value, str) or not value.strip() or len(value) > 2048:
                continue
            try:
                _st, admitted_path = _stat_approved_regular_file(value, approved_roots)
            except (OSError, ValueError):
                continue
            else:
                normalized[kind].append(str(admitted_path))
    for kind, paths in normalized.items():
        normalized[kind] = sorted(set(paths))
    return normalized


def _sha256_descriptor(file_fd: int) -> tuple[str, int]:
    digest = hashlib.sha256()
    byte_count = 0
    while chunk := os.read(file_fd, 1024 * 1024):
        digest.update(chunk)
        byte_count += len(chunk)
    return digest.hexdigest(), byte_count


def _stat_fingerprint(kind: str, st: os.stat_result) -> str:
    payload = f"stat-v1:{kind}:{int(st.st_size)}:{int(st.st_mtime_ns)}:{int(st.st_ino)}".encode("utf-8")
    return hashlib.sha256(payload).hexdigest()


def _terminal_artifact_manifest(
    record: OntInstrumentRun | None = None,
    *,
    run_id: str | None = None,
    minknow_run_id: str | None = None,
    state: str,
    observed_generation: int,
    output_files: dict[str, list[str]],
    approved_roots: tuple[Path, ...],
) -> tuple[dict[str, Any], str]:
    """Bind one terminal host observation to verified readable output files.

    Small FASTQ files (<= MAX_INLINE_SHA256_BYTES) record full content SHA-256;
    large FASTQ, POD5, and BAM files record O(1) stat metadata fingerprints so
    terminal sealing never blocks on multi-GB synchronous hashing.
    """
    resolved_run_id = run_id if run_id is not None else (record.id if record is not None else "")
    resolved_minknow_id = minknow_run_id if minknow_run_id is not None else (record.minknow_run_id if record is not None else "")
    artifacts: list[dict[str, Any]] = []
    for kind in ("fastq", "pod5", "bam"):
        for raw_path in output_files.get(kind, []):
            try:
                st, admitted_path = _stat_approved_regular_file(raw_path, approved_roots)
                if kind in {"fastq", "pod5"} and st.st_size <= MAX_INLINE_SHA256_BYTES:
                    file_fd, admitted_path = _open_approved_regular_file(raw_path, approved_roots)
                    try:
                        artifact_sha256, artifact_bytes = _sha256_descriptor(file_fd)
                    finally:
                        os.close(file_fd)
                    artifacts.append(
                        {
                            "kind": kind,
                            "path": str(admitted_path),
                            "bytes": artifact_bytes,
                            "sha256": artifact_sha256,
                        }
                    )
                else:
                    artifacts.append(
                        {
                            "kind": kind,
                            "path": str(admitted_path),
                            "bytes": int(st.st_size),
                            "sha256": _stat_fingerprint(kind, st),
                        }
                    )
            except (OSError, ValueError):
                # A host snapshot can race output retention. Preserve terminal
                # state but withhold that unavailable artifact from handoff.
                continue
    artifacts.sort(key=lambda artifact: (str(artifact["kind"]), str(artifact["path"])))
    manifest = {
        "schema": TERMINAL_ARTIFACT_MANIFEST_SCHEMA,
        "schema_version": TERMINAL_ARTIFACT_MANIFEST_SCHEMA_VERSION,
        "run_id": resolved_run_id,
        "minknow_run_id_sha256": hashlib.sha256((resolved_minknow_id or "").encode("utf-8")).hexdigest(),
        "terminal_state": state,
        "observed_generation": observed_generation,
        "artifacts": artifacts,
    }
    return manifest, _canonical_digest(manifest)


def _is_sha256(value: Any) -> bool:
    return isinstance(value, str) and len(value) == 64 and all(character in "0123456789abcdef" for character in value)


def _valid_terminal_manifest(record: OntInstrumentRun) -> tuple[dict[str, Any], list[dict[str, Any]]] | None:
    """Return only the canonical, digest-bound terminal evidence for this exact run."""
    manifest = record.terminal_artifact_manifest
    digest = record.terminal_artifact_manifest_sha256
    if not isinstance(manifest, dict) or not _is_sha256(digest) or _canonical_digest(manifest) != digest:
        return None
    if set(manifest) != _TERMINAL_ARTIFACT_MANIFEST_FIELDS:
        return None
    observed_generation = manifest.get("observed_generation")
    if (
        manifest.get("schema") != TERMINAL_ARTIFACT_MANIFEST_SCHEMA
        or manifest.get("schema_version") != TERMINAL_ARTIFACT_MANIFEST_SCHEMA_VERSION
        or manifest.get("run_id") != record.id
        or record.state not in TERMINAL_RUN_STATES
        or manifest.get("terminal_state") != record.state
        or isinstance(observed_generation, bool)
        or not isinstance(observed_generation, int)
        or observed_generation != record.observed_generation
        or observed_generation < 1
        or manifest.get("minknow_run_id_sha256")
        != hashlib.sha256((record.minknow_run_id or "").encode("utf-8")).hexdigest()
    ):
        return None
    raw_artifacts = manifest.get("artifacts")
    if not isinstance(raw_artifacts, list) or not raw_artifacts:
        return None
    artifacts: list[dict[str, Any]] = []
    seen_artifacts: set[tuple[str, str]] = set()
    previous_order: tuple[str, str] | None = None
    for artifact in raw_artifacts:
        if not isinstance(artifact, dict) or set(artifact) != _TERMINAL_ARTIFACT_FIELDS:
            return None
        kind = artifact.get("kind")
        path = artifact.get("path")
        size = artifact.get("bytes")
        artifact_digest = artifact.get("sha256")
        if (
            kind not in TERMINAL_ARTIFACT_KINDS
            or not isinstance(path, str)
            or not path
            or isinstance(size, bool)
            or not isinstance(size, int)
            or size < 0
            or not _is_sha256(artifact_digest)
        ):
            return None
        artifact_key = (kind, path)
        if artifact_key in seen_artifacts or (previous_order is not None and artifact_key <= previous_order):
            return None
        seen_artifacts.add(artifact_key)
        previous_order = artifact_key
        artifacts.append(artifact)
    return manifest, artifacts


def _fastq_bucket(path_value: str) -> str:
    parts = {part.lower() for part in Path(path_value).parent.parts}
    if "fastq_pass" in parts:
        return "pass"
    if "fastq_fail" in parts:
        return "fail"
    if "fastq_skip" in parts:
        return "skip"
    return "other"


def _select_pass_fastq_artifacts(
    artifacts: list[dict[str, Any]],
    *,
    barcode: str | None = None,
) -> list[dict[str, Any]]:
    """Select passing FASTQ artifacts, never substituting fastq_fail or fastq_skip."""
    fastqs = [item for item in artifacts if isinstance(item, dict) and item.get("kind") == "fastq"]
    if not fastqs:
        return []
    pass_fastqs = [item for item in fastqs if _fastq_bucket(str(item.get("path") or "")) == "pass"]
    if pass_fastqs:
        eligible = pass_fastqs
    else:
        eligible = [item for item in fastqs if _fastq_bucket(str(item.get("path") or "")) == "other"]
    if barcode is not None and str(barcode).strip():
        target_bc = str(barcode).strip().lower()
        eligible = [
            item
            for item in eligible
            if target_bc in {part.lower() for part in Path(str(item.get("path") or "")).parent.parts}
        ]
    return sorted(eligible, key=lambda item: str(item.get("path") or ""))


def _manifest_has_fastq(record: OntInstrumentRun) -> bool:
    validated = _valid_terminal_manifest(record)
    return bool(validated and _select_pass_fastq_artifacts(validated[1]))


def _terminal_manifest_response(record: OntInstrumentRun) -> dict[str, Any] | None:
    validated = _valid_terminal_manifest(record)
    if validated is None:
        return None
    manifest, artifacts = validated
    digest = record.terminal_artifact_manifest_sha256
    return {
        "sha256": digest,
        "terminal_state": manifest.get("terminal_state"),
        "artifact_counts": {kind: sum(1 for artifact in artifacts if isinstance(artifact, dict) and artifact.get("kind") == kind) for kind in ("fastq", "pod5", "bam")},
    }


async def _events_for_run(session: AsyncSession, run_id: str) -> list[OntInstrumentRunEvent]:
    result = await session.execute(
        select(OntInstrumentRunEvent)
        .where(OntInstrumentRunEvent.run_id == run_id)
        .order_by(OntInstrumentRunEvent.observed_generation)
    )
    return list(result.scalars())


def _event_response(event: OntInstrumentRunEvent) -> dict[str, Any]:
    return {
        "id": event.id,
        "event_type": event.event_type,
        "state": event.state,
        "status": event.state,
        "observed_at": _json_datetime(event.observed_at),
        "observed_generation": event.observed_generation,
    }


async def _preflight_for_run(session: AsyncSession, run_id: str) -> OntInstrumentRunPreflight | None:
    return (
        await session.execute(select(OntInstrumentRunPreflight).where(OntInstrumentRunPreflight.run_id == run_id))
    ).scalar_one_or_none()


def _preflight_response(preflight: OntInstrumentRunPreflight | None) -> dict[str, Any] | None:
    if preflight is None:
        return None
    return {
        "id": preflight.id,
        "selected_option_id": preflight.selected_option_id,
        "flow_cell_identity": preflight.flow_cell_identity_sha256,
        "source_digest": preflight.source_digest,
        "capability_digest": preflight.capability_digest,
        "expires_at": _json_datetime(preflight.expires_at),
        "invalidated_at": _json_datetime(preflight.invalidated_at) if preflight.invalidated_at else None,
        "invalidation_reason": preflight.invalidation_reason,
    }


def _output_summary(output_files: dict[str, Any] | None) -> dict[str, int]:
    """Return only safe output availability/count labels, never filesystem paths."""
    files = output_files if isinstance(output_files, dict) else {}
    return {
        kind: len(files.get(kind) or []) if isinstance(files.get(kind), list) else 0
        for kind in ("fastq", "pod5", "bam")
    }


def _terminal_manifest_digest_for_generation(
    record: OntInstrumentRun,
    observed_generation: int,
) -> str | None:
    manifest_present = record.terminal_artifact_manifest is not None
    digest_present = record.terminal_artifact_manifest_sha256 is not None
    if not manifest_present and not digest_present:
        return None
    if manifest_present != digest_present:
        raise ValueError("persisted ONT terminal manifest authority is incomplete")
    validated = _valid_terminal_manifest(record)
    if validated is None:
        raise ValueError("persisted ONT terminal manifest authority is invalid")
    manifest, _artifacts = validated
    if manifest["observed_generation"] != observed_generation:
        return None
    return record.terminal_artifact_manifest_sha256


async def _run_summary_response(
    session: AsyncSession,
    record: OntInstrumentRun,
) -> dict[str, Any]:
    return {
        "run_id": record.id,
        "position_id": record.position_id,
        "status": record.state,
        "can_stop": bool(record.minknow_run_id) and record.state in {"starting", "running", "paused", "unknown"},
        "can_pause": bool(record.minknow_run_id) and record.state == "running",
        "can_resume": bool(record.minknow_run_id) and record.state == "paused",
        "observed_at": _json_datetime(record.observed_at),
        "observed_generation": record.observed_generation,
        "created_at": _json_datetime(record.created_at),
        "sample_id": record.sample_id,
        "experiment_group": record.experiment_group,
        "output_counts": _output_summary(record.output_files),
        "terminal_manifest_sha256": _terminal_manifest_digest_for_generation(
            record, record.observed_generation
        ),
        "reopen_destination": {
            "surface": "ont-instrument-run-generation",
            "params": {
                "run_id": record.id,
                "observed_generation": record.observed_generation,
            },
        },
    }


async def _run_response(session: AsyncSession, record: OntInstrumentRun) -> dict[str, Any]:
    events = await _events_for_run(session, record.id)
    preflight = await _preflight_for_run(session, record.id)
    return {
        "id": record.id,
        "position": record.position_id,
        "state": record.state,
        "status": record.state,
        "can_stop": bool(record.minknow_run_id) and record.state in {"starting", "running", "paused", "unknown"},
        "can_pause": bool(record.minknow_run_id) and record.state == "running",
        "can_resume": bool(record.minknow_run_id) and record.state == "paused",
        "observed_at": _json_datetime(record.observed_at),
        "observed_generation": record.observed_generation,
        "sample_id": record.sample_id,
        "experiment_group": record.experiment_group,
        "output_summary": _output_summary(record.output_files),
        "handoff_ready": record.state in {"completed", "stopped"} and _manifest_has_fastq(record),
        "terminal_artifact_manifest": _terminal_manifest_response(record),
        "preflight": _preflight_response(preflight),
        "selected_option_id": preflight.selected_option_id if preflight else None,
        "flow_cell_identity": preflight.flow_cell_identity_sha256 if preflight else None,
        "auto_handoff": _run_auto_handoff_state(events, record),
        "events": [_event_response(event) for event in events],
        "fake_or_demo_devices": False,
    }


async def _load_run(session: AsyncSession, run_id: str) -> OntInstrumentRun:
    record = await session.get(OntInstrumentRun, run_id)
    if record is None:
        raise KeyError(run_id)
    return record


async def _append_observation(
    session: AsyncSession,
    record: OntInstrumentRun,
    *,
    event_type: str,
    state: str,
    minknow_payload: dict[str, Any] | None,
    output_files: dict[str, list[str]] | None = None,
    allow_unmanifested_terminal_correction: bool = False,
) -> None:
    if allow_unmanifested_terminal_correction:
        if (
            record.state not in TERMINAL_RUN_STATES
            or state != "running"
            or record.terminal_artifact_manifest is not None
            or record.terminal_artifact_manifest_sha256 is not None
        ):
            raise RuntimeError("terminal correction requires unmanifested terminal state and live running evidence")
    else:
        _validate_state_edge(record.state, state)
    observed_at = _utc_now()
    next_generation = record.observed_generation + 1
    normalized_output_files = output_files if output_files is not None else (record.output_files or {"fastq": [], "pod5": [], "bam": []})
    record.state = state
    record.observed_at = observed_at
    record.observed_generation = next_generation
    record.last_minknow_payload = minknow_payload
    record.output_files = normalized_output_files
    if state in TERMINAL_RUN_STATES:
        existing_manifest = record.terminal_artifact_manifest
        existing_digest = record.terminal_artifact_manifest_sha256
        if existing_manifest is None and existing_digest is None and state in {"completed", "stopped"}:
            manifest, manifest_sha256 = await asyncio.to_thread(
                _terminal_artifact_manifest,
                run_id=record.id,
                minknow_run_id=record.minknow_run_id,
                state=state,
                observed_generation=next_generation,
                output_files=normalized_output_files,
                approved_roots=_approved_output_roots(record),
            )
            if manifest["artifacts"]:
                record.terminal_artifact_manifest = manifest
                record.terminal_artifact_manifest_sha256 = manifest_sha256
        elif existing_manifest is not None or existing_digest is not None:
            if _valid_terminal_manifest(record) is None:
                raise RuntimeError("stored terminal artifact manifest is invalid and cannot be rewritten")
        record.handoff_ready = state in {"completed", "stopped"} and _manifest_has_fastq(record)
    else:
        record.handoff_ready = False
    session.add(
        OntInstrumentRunEvent(
            id=_new_event_id(),
            run_id=record.id,
            event_type=event_type,
            state=state,
            observed_at=observed_at,
            observed_generation=next_generation,
            minknow_payload=minknow_payload,
            output_files=normalized_output_files,
        )
    )


async def reset_ont_run_store() -> None:
    """Test-only compatibility helper that clears durable ledger rows, not memory."""
    async with async_session() as session:
        await session.execute(delete(OntInstrumentRunPreflight))
        await session.execute(delete(OntProtocolOptionReceipt))
        await session.execute(delete(OntInstrumentRunEvent))
        await session.execute(delete(OntInstrumentRun))
        await session.commit()


DEFAULT_RUN_HOURS = 24.0
MAX_RUN_HOURS = 168.0


def _parse_expansion_kits(expansion_kits: list[str] | str | None) -> list[str]:
    if expansion_kits is None:
        return []
    raw_items = expansion_kits.split(",") if isinstance(expansion_kits, str) else list(expansion_kits)
    parsed: list[str] = []
    for item in raw_items:
        code = str(item or "").strip()
        if not code:
            continue
        if not _KIT_RE.fullmatch(code):
            raise ValueError(f"expansion_kits contains invalid ONT kit code: {code!r}")
        if code not in parsed:
            parsed.append(code)
    if len(parsed) > 16:
        raise ValueError("at most 16 expansion kits may be selected")
    return parsed


def _call_get_position_protocol_options(
    position: str,
    kit: str | None = None,
    *,
    expansion_kits: list[str] | None = None,
    protocol_id: str | None = None,
    basecalling_enabled: bool = True,
) -> dict[str, Any]:
    """Invoke get_position_protocol_options while tolerating legacy 2/3-arg test stubs."""
    fn = get_position_protocol_options
    sig = inspect.signature(fn)
    params = sig.parameters
    has_varkw = any(p.kind == inspect.Parameter.VAR_KEYWORD for p in params.values())
    kwargs: dict[str, Any] = {}
    if has_varkw or "expansion_kits" in params:
        kwargs["expansion_kits"] = expansion_kits
    if has_varkw or "protocol_id" in params:
        kwargs["protocol_id"] = protocol_id
    if has_varkw or "basecalling_enabled" in params:
        kwargs["basecalling_enabled"] = basecalling_enabled
    return fn(position, kit, **kwargs)


def _derive_barcoding_kits_for_selection(snapshot: dict[str, Any]) -> list[str]:
    explicit = snapshot.get("barcoding_kits_for_selection")
    if isinstance(explicit, list) and explicit:
        return [str(k) for k in explicit if _KIT_RE.fullmatch(str(k))]
    known = set(_barcoding_kits())
    for entry in snapshot.get("available_barcoding_kits") or []:
        if isinstance(entry, dict) and entry.get("id"):
            known.add(str(entry["id"]))
    derived: list[str] = []
    kit = snapshot.get("kit")
    if kit and str(kit) in known:
        derived.append(str(kit))
    for exp in snapshot.get("expansion_kits") or []:
        if str(exp) in known and str(exp) not in derived:
            derived.append(str(exp))
    return derived


def _derive_barcode_names(snapshot: dict[str, Any], selected_barcoding_kits: list[str]) -> list[str]:
    explicit = snapshot.get("barcode_names")
    if isinstance(explicit, list) and explicit:
        return [str(b) for b in explicit[:384]]
    by_kit = {
        str(entry["id"]): list(entry.get("barcodes") or [])
        for entry in (snapshot.get("available_barcoding_kits") or [])
        if isinstance(entry, dict) and entry.get("id")
    }
    names: list[str] = []
    for kit_id in selected_barcoding_kits:
        for b in by_kit.get(kit_id) or []:
            if b not in names:
                names.append(b)
    if names:
        return names[:384]
    if selected_barcoding_kits:
        first_kit = selected_barcoding_kits[0]
        limit = 24 if first_kit.endswith("-24") else 96
        return [f"barcode{idx:02d}" for idx in range(1, limit + 1)]
    return []


async def issue_position_protocol_catalog(
    position: str,
    *,
    kit: str | None = None,
    expansion_kits: list[str] | str | None = None,
    protocol_id: str | None = None,
    basecalling_enabled: bool = True,
    run_hours: float = DEFAULT_RUN_HOURS,
) -> dict[str, Any]:
    """Return a still-valid identical-context receipt, or persist a new live option.

    The host-agent response is intentionally treated as sensitive server-side
    protocol capability data. Only labels and opaque handles leave the API.
    """
    if kit is not None and not _KIT_RE.fullmatch(kit):
        raise ValueError("kit must be an ONT kit code such as SQK-LSK114")
    parsed_expansion_kits = _parse_expansion_kits(expansion_kits)
    cleaned_protocol_id: str | None = None
    if protocol_id is not None and str(protocol_id).strip():
        cleaned_protocol_id = _safe_protocol_id(protocol_id)
        if not cleaned_protocol_id:
            raise ValueError("protocol_id must be a valid MinKNOW protocol identifier")
    if not isinstance(basecalling_enabled, bool):
        raise ValueError("basecalling_enabled must be boolean")
    if isinstance(run_hours, bool) or not 0 < float(run_hours) <= MAX_RUN_HOURS:
        raise ValueError(f"run_hours must be greater than 0 and at most {int(MAX_RUN_HOURS)}")
    host_payload = await asyncio.to_thread(
        _call_get_position_protocol_options,
        position,
        kit,
        expansion_kits=parsed_expansion_kits or None,
        protocol_id=cleaned_protocol_id,
        basecalling_enabled=basecalling_enabled,
    )
    if not isinstance(host_payload, dict):
        raise RuntimeError(f"host-agent returned non-object protocol options payload: {host_payload!r}")
    blockers = _catalog_blockers(host_payload)
    flow_cell_present = _flowcell_present(host_payload)
    basecalling_evidence_valid = isinstance(host_payload.get("basecalling_enabled"), bool)
    can_start = (
        host_payload.get("can_start") is True
        and flow_cell_present
        and basecalling_evidence_valid
        and not blockers
    )
    raw_selected_exp = host_payload.get("selected_expansion_kits")
    selected_expansion_kits = (
        [str(item).strip() for item in raw_selected_exp if _KIT_RE.fullmatch(str(item).strip())]
        if isinstance(raw_selected_exp, list)
        else list(parsed_expansion_kits)
    )
    safe_flow_cell = _public_flow_cell(host_payload.get("flow_cell"))
    safe_response: dict[str, Any] = {
        "position": position,
        "can_start": can_start,
        "blockers": blockers,
        "flow_cell_present": flow_cell_present,
        "flow_cell": safe_flow_cell,
        "basecalling_enabled": host_payload.get("basecalling_enabled") is True,
        "kit": kit,
        "available_kits": [
            str(item) for item in (host_payload.get("available_kits") or []) if _KIT_RE.fullmatch(str(item))
        ][:200],
        "kit_catalog": _sanitize_kit_catalog(host_payload.get("kit_catalog")),
        "expansion_kit_catalog": _sanitize_expansion_kit_catalog(host_payload.get("expansion_kit_catalog")),
        "available_barcoding_kits": _sanitize_available_barcoding_kits(host_payload.get("available_barcoding_kits")),
        "available_protocols": _sanitize_available_protocols(host_payload.get("available_protocols")),
        "selected_expansion_kits": selected_expansion_kits,
        "output_subdirectories": _sanitize_output_subdirectories(host_payload.get("output_subdirectories")),
        "run_hours": float(run_hours),
        "options": [],
        "fake_or_demo_devices": False,
    }
    if not _is_supported_device_type(host_payload.get("device_type")):
        safe_response["can_start"] = False
        safe_response["blockers"] = ["unsupported_device_type"]
        return safe_response
    if not can_start:
        return safe_response

    snapshot = {
        **_option_snapshot(
            position,
            host_payload,
            expansion_kits=selected_expansion_kits,
            requested_protocol_id=cleaned_protocol_id,
        ),
        "run_hours": float(run_hours),
    }
    source_digest = _canonical_digest(snapshot)
    capability_digest = _canonical_digest(
        {
            "protocol_id": snapshot["protocol_id"],
            "kit": snapshot["kit"],
            "expansion_kits": snapshot["expansion_kits"],
            "basecalling_enabled": snapshot["basecalling_enabled"],
            "basecalling_options": snapshot["basecalling_options"],
        }
    )
    flow_cell_identity = _flow_cell_identity(host_payload)
    async with async_session() as session:
        # Serialize lookup/issuance with intent consumption across API processes.
        # Live discovery above never runs under the SQLite writer reservation.
        await session.execute(text("BEGIN IMMEDIATE"))
        now = _utc_now()
        receipt = (
            await session.execute(
                select(OntProtocolOptionReceipt).where(
                    OntProtocolOptionReceipt.position_id == position,
                    OntProtocolOptionReceipt.flow_cell_identity_sha256 == flow_cell_identity,
                    OntProtocolOptionReceipt.source_digest == source_digest,
                    OntProtocolOptionReceipt.capability_digest == capability_digest,
                    OntProtocolOptionReceipt.consumed_at.is_(None),
                    OntProtocolOptionReceipt.expires_at > now,
                )
                .order_by(OntProtocolOptionReceipt.created_at.desc(), OntProtocolOptionReceipt.id.desc())
                .limit(1)
            )
        ).scalar_one_or_none()
        if receipt is None:
            receipt = OntProtocolOptionReceipt(
                id=_new_preflight_id(),
                option_id=_new_option_id(),
                position_id=position,
                flow_cell_identity_sha256=flow_cell_identity,
                source_digest=source_digest,
                capability_digest=capability_digest,
                source_snapshot=snapshot,
                expires_at=now + timedelta(minutes=10),
                created_at=now,
            )
            session.add(receipt)
            await session.commit()
        # Copy public fields before a read-only transaction closes/rolls back;
        # reused ORM rows expire on rollback. Never renew or rewrite a receipt.
        option_id = receipt.option_id
        receipt_id = receipt.id
        expires_at = receipt.expires_at
    barcoding_kits_for_selection = _derive_barcoding_kits_for_selection(snapshot)
    barcode_names = _derive_barcode_names(snapshot, barcoding_kits_for_selection)
    product_code = str(safe_flow_cell.get("user_specified_product_code") or safe_flow_cell.get("product_code") or "").upper()
    is_flongle = snapshot.get("is_flongle") is True or "FLG" in product_code
    channel_count = snapshot.get("channel_count") or safe_flow_cell.get("channel_count")
    safe_response["options"] = [
        {
            "option_id": option_id,
            "option_receipt_id": receipt_id,
            "expires_at": _json_datetime(expires_at),
            "protocol_label": _sanitize_label(
                f"{snapshot['kit']} sequencing · {float(run_hours):g} h", "MinKNOW sequencing protocol",
            ),
            "basecalling_enabled": snapshot["basecalling_enabled"],
            "basecalling_choices": _public_basecalling_choices(snapshot) if snapshot["basecalling_enabled"] else [],
            "barcoding_supported": snapshot.get("barcoding_supported") is True or bool(barcoding_kits_for_selection),
            "barcoding_kits_for_selection": barcoding_kits_for_selection,
            "barcode_names": barcode_names,
            "is_flongle": is_flongle,
            "channel_count": channel_count,
            "output_policy_id": f"ont-output-policy-{source_digest[:16]}",
            "output_policy_label": "MinKNOW-managed output policy",
        }
    ]
    return safe_response


def _bounded_metadata(payload: dict[str, Any], key: str) -> str | None:
    value = payload.get(key)
    if value is None:
        return None
    if not isinstance(value, str):
        raise ValueError(f"{key} must be a string")
    normalized = value.strip()
    if len(normalized) > 255:
        raise ValueError(f"{key} must be at most 255 characters")
    return normalized or None


def _barcoding_kits() -> frozenset[str]:
    from services.ont_ngs_contract import accepted_barcode_kits  # noqa: PLC0415
    return accepted_barcode_kits()


def _barcode_samples(
    value: Any,
    kit: Any,
    *,
    snapshot: dict[str, Any] | None = None,
    barcoding_choice: dict[str, Any] | None = None,
) -> list[dict[str, str]]:
    """Barcode and sample-name pairs for a run on a barcoding kit (up to 384 barcodes)."""
    if not value:
        return []
    if not isinstance(value, list) or len(value) > 384:
        raise ValueError("barcode_samples accepts at most 384 entries")
    snap = snapshot if isinstance(snapshot, dict) else {}
    selected_kits: list[str] = []
    if isinstance(barcoding_choice, dict) and barcoding_choice.get("enabled") is False:
        raise ValueError("barcode sample names cannot be supplied when barcoding is disabled")
    if isinstance(barcoding_choice, dict) and isinstance(barcoding_choice.get("kits"), list):
        selected_kits.extend(str(k) for k in barcoding_choice["kits"] if str(k).strip())
    if not selected_kits:
        selected_kits = _derive_barcoding_kits_for_selection(snap)
    if not selected_kits and kit in _barcoding_kits():
        selected_kits = [str(kit)]
    if not selected_kits and snap.get("barcoding_supported") is not True:
        raise ValueError("barcode sample names need a barcoding kit")

    allowed_names: set[str] = set()
    for name in _derive_barcode_names(snap, selected_kits):
        allowed_names.add(name)
    limit = 24 if (selected_kits and all(k.endswith("-24") for k in selected_kits)) else 384
    if not allowed_names:
        limit = 24 if str(kit).endswith("-24") else (96 if kit in _barcoding_kits() else 384)

    samples: list[dict[str, str]] = []
    for item in value:
        if not isinstance(item, dict):
            raise ValueError("each barcode sample entry must be an object")
        if set(item) - {"barcode", "alias", "sample_type"}:
            raise ValueError("barcode sample entries accept only barcode, alias, and optional sample_type")
        barcode = str(item.get("barcode") or "").strip()
        alias = str(item.get("alias") or "").strip()
        sample_type = item.get("sample_type")
        if sample_type is not None:
            sample_type = str(sample_type).strip()
            if sample_type not in _BARCODE_SAMPLE_TYPES:
                raise ValueError("barcode sample_type must be test_sample, positive_control, negative_control, or no_template_control")
        if allowed_names:
            barcode_ok = barcode in allowed_names
        else:
            match = re.fullmatch(r"barcode([0-9]{2,3})", barcode)
            barcode_ok = bool(match) and 1 <= int(match.group(1)) <= limit
        if (
            not barcode_ok
            or not _BARCODE_ALIAS_RE.fullmatch(alias)
            or re.fullmatch(r"barcode[0-9]+", alias)
            or alias == "unclassified"
            or any(barcode == seen["barcode"] or alias == seen["alias"] for seen in samples)
        ):
            raise ValueError(
                f"barcode sample names must pair valid barcodes (up to {limit}) with unique names of letters, numbers, _ or -"
            )
        entry: dict[str, str] = {"barcode": barcode, "alias": alias}
        if sample_type is not None:
            entry["sample_type"] = sample_type
        samples.append(entry)
    return sorted(samples, key=lambda item: item["barcode"])


def _preflight_armed_payload(events: list[OntInstrumentRunEvent]) -> dict[str, Any]:
    for event in events:
        if event.event_type == "preflight_armed" and isinstance(event.minknow_payload, dict):
            return event.minknow_payload
    return {}


def _run_barcode_samples(events: list[OntInstrumentRunEvent]) -> list[dict[str, str]]:
    payload = _preflight_armed_payload(events)
    if payload.get("barcode_samples"):
        return list(payload["barcode_samples"])
    return []


def _run_basecalling_choice(events: list[OntInstrumentRunEvent]) -> dict[str, Any] | None:
    payload = _preflight_armed_payload(events)
    if isinstance(payload.get("basecalling"), dict):
        return dict(payload["basecalling"])
    return None


def _run_barcoding_choice(events: list[OntInstrumentRunEvent]) -> dict[str, Any] | None:
    payload = _preflight_armed_payload(events)
    if isinstance(payload.get("barcoding"), dict):
        return dict(payload["barcoding"])
    return None


def _run_alignment_choice(events: list[OntInstrumentRunEvent]) -> dict[str, Any] | None:
    payload = _preflight_armed_payload(events)
    if isinstance(payload.get("alignment"), dict):
        return dict(payload["alignment"])
    return None


def _run_adaptive_sampling(events: list[OntInstrumentRunEvent]) -> dict[str, Any] | None:
    payload = _preflight_armed_payload(events)
    if isinstance(payload.get("adaptive_sampling"), dict):
        return dict(payload["adaptive_sampling"])
    return None


def _run_sequencing_choice(events: list[OntInstrumentRunEvent]) -> dict[str, Any] | None:
    payload = _preflight_armed_payload(events)
    if isinstance(payload.get("sequencing"), dict):
        return dict(payload["sequencing"])
    return None


def _run_until_choice_from_events(events: list[OntInstrumentRunEvent]) -> dict[str, Any] | None:
    payload = _preflight_armed_payload(events)
    if isinstance(payload.get("run_until"), dict):
        return dict(payload["run_until"])
    return None


def _run_output_choice(events: list[OntInstrumentRunEvent]) -> dict[str, Any] | None:
    payload = _preflight_armed_payload(events)
    if isinstance(payload.get("output"), dict):
        return dict(payload["output"])
    return None


def _run_pool_output(events: list[OntInstrumentRunEvent]) -> bool | None:
    payload = _preflight_armed_payload(events)
    val = payload.get("pool_output")
    return val if isinstance(val, bool) else None


def _allowed_relative(path: Path) -> str:
    """The path as the ONT form submits it: below a named data root when it lies in one."""
    from paths import get_allowed_roots  # noqa: PLC0415
    roots = get_allowed_roots()
    for key in ("sequencer_runs", "inputs"):
        if key in roots:
            try:
                return f"{key}/{path.relative_to(roots[key].resolve()).as_posix()}"
            except ValueError:
                continue
    return str(path)


def _pod5_bucket(path_value: str) -> str:
    parts = {part.lower() for part in Path(path_value).parent.parts}
    if "pod5_pass" in parts:
        return "pass"
    if "pod5_skip" in parts:
        return "skip"
    if "pod5_fail" in parts:
        return "fail"
    return "other"


def _common_parent_dir(paths: list[str]) -> Path | None:
    if not paths:
        return None
    return Path(os.path.commonpath([str(Path(path).parent) for path in paths]))


async def build_barcode_basecall_handoff(run_id: str) -> dict[str, Any]:
    """What the ONT form needs to basecall and demultiplex a finished run: its POD5 folder, kit and sample names."""
    async with async_session() as session:
        record = await _load_run(session, run_id)
        if record.state not in {"completed", "stopped"}:
            raise ValueError("the run must finish (completed or stopped) before it is basecalled here")
        pod5 = [str(path) for path in (record.output_files or {}).get("pod5") or []]
        if not pod5:
            raise ValueError("this run has no POD5 files on record")
        pass_pod5 = [p for p in pod5 if _pod5_bucket(p) == "pass"]
        skip_pod5 = [p for p in pod5 if _pod5_bucket(p) == "skip"]
        fail_pod5 = [p for p in pod5 if _pod5_bucket(p) == "fail"]
        other_pod5 = [p for p in pod5 if _pod5_bucket(p) == "other"]
        pod5_pass_dir = _common_parent_dir(pass_pod5)
        pod5_skip_dir = _common_parent_dir(skip_pod5)
        pod5_fail_dir = _common_parent_dir(fail_pod5)
        pod5_other_dir = _common_parent_dir(other_pod5)
        pod5_root = _common_parent_dir(pod5)
        primary_folder = pod5_pass_dir or pod5_skip_dir or pod5_other_dir or pod5_root
        assert primary_folder is not None and pod5_root is not None

        events = await _events_for_run(session, run_id)
        preflight = await _preflight_for_run(session, run_id)
        barcoding_choice = _run_barcoding_choice(events) or {}
        barcode_kits: list[str] = []
        raw_choice_kits = barcoding_choice.get("kits")
        if isinstance(raw_choice_kits, list):
            for k in raw_choice_kits:
                cleaned = str(k or "").strip()
                if cleaned and cleaned not in barcode_kits:
                    barcode_kits.append(cleaned)
        if not barcode_kits and preflight is not None and isinstance(preflight.snapshot, dict):
            for k in preflight.snapshot.get("barcoding_kits_for_selection") or []:
                cleaned = str(k or "").strip()
                if cleaned and cleaned not in barcode_kits:
                    barcode_kits.append(cleaned)
        if not barcode_kits and record.kit in _barcoding_kits():
            barcode_kits.append(str(record.kit))
        kit = barcode_kits[0] if barcode_kits else None
        recorded_samples = _run_barcode_samples(events)
        samples = recorded_samples if (kit or recorded_samples) else []
    sheet = None
    if samples:
        # Run identifiers are left blank; the basecall reads them from the POD5 files.
        directory = get_inputs_dir() / "ont-sample-sheets" / uuid4().hex
        directory.mkdir(parents=True)
        sheet = directory / "samples.csv"
        sheet.write_text("experiment_id,kit,flow_cell_id,position_id,barcode,alias\n" + "".join(
            f",{kit or ''},,,{item['barcode']},{item['alias']}\n" for item in samples), encoding="utf-8")
    return {
        "run_id": run_id,
        "pod5_dir": _allowed_relative(primary_folder),
        "pod5_pass_dir": _allowed_relative(pod5_pass_dir) if pod5_pass_dir else None,
        "pod5_skip_dir": _allowed_relative(pod5_skip_dir) if pod5_skip_dir else None,
        "pod5_fail_dir": _allowed_relative(pod5_fail_dir) if pod5_fail_dir else None,
        "pod5_root": _allowed_relative(pod5_root),
        "barcode_kit": kit,
        "barcode_kits": barcode_kits,
        "barcode_samples": samples,
        "sample_sheet": _allowed_relative(sheet.resolve()) if sheet else None,
        "fake_or_demo_devices": False,
    }


_AUTO_HANDOFF_MODES = frozenset({"plasmid_qc", "barcode_basecall"})
_AUTO_HANDOFF_ALLOWED_KEYS = frozenset(
    {
        "enabled",
        "mode",
        "workflow_preset",
        "reference_molbio_sequence_id",
        "reference_molbio_revision_id",
        "barcode",
    }
)


def _auto_handoff_choice(value: Any) -> dict[str, Any] | None:
    if value is None:
        return None
    if not isinstance(value, dict) or set(value) - _AUTO_HANDOFF_ALLOWED_KEYS:
        raise ValueError("auto_handoff accepts enabled, mode, workflow_preset, reference_molbio_sequence_id, reference_molbio_revision_id, and barcode")
    enabled = value.get("enabled")
    if not isinstance(enabled, bool):
        raise ValueError("auto_handoff.enabled must be boolean")
    mode = str(value.get("mode") or "plasmid_qc").strip().lower()
    if mode not in _AUTO_HANDOFF_MODES:
        raise ValueError("auto_handoff.mode must be 'plasmid_qc' or 'barcode_basecall'")
    result: dict[str, Any] = {"enabled": enabled, "mode": mode}
    preset = _safe_short_str(value.get("workflow_preset"), max_len=64)
    if preset:
        result["workflow_preset"] = preset
    seq_id = _safe_short_str(value.get("reference_molbio_sequence_id"), max_len=64)
    if seq_id:
        if not _MOLBIO_REF_ID_RE.fullmatch(seq_id):
            raise ValueError("auto_handoff.reference_molbio_sequence_id is invalid")
        result["reference_molbio_sequence_id"] = seq_id
    rev_id = _safe_short_str(value.get("reference_molbio_revision_id"), max_len=64)
    if rev_id:
        if not _MOLBIO_REF_ID_RE.fullmatch(rev_id):
            raise ValueError("auto_handoff.reference_molbio_revision_id is invalid")
        result["reference_molbio_revision_id"] = rev_id
    bc = _safe_short_str(value.get("barcode"), max_len=64)
    if bc:
        result["barcode"] = bc
    return result


def _run_auto_handoff_state(
    events: list[OntInstrumentRunEvent],
    record: OntInstrumentRun,
) -> dict[str, Any] | None:
    config: dict[str, Any] | None = None
    for event in events:
        payload = event.minknow_payload if isinstance(event.minknow_payload, dict) else {}
        if isinstance(payload.get("auto_handoff"), dict):
            config = dict(payload["auto_handoff"])
    last_payload = record.last_minknow_payload if isinstance(record.last_minknow_payload, dict) else {}
    if isinstance(last_payload.get("auto_handoff_config"), dict):
        config = dict(last_payload["auto_handoff_config"])
    if config is None:
        return None
    result = last_payload.get("auto_handoff_result") if isinstance(last_payload.get("auto_handoff_result"), dict) else None
    enabled = config.get("enabled") is True
    if not enabled:
        status = "disabled"
    elif result is not None:
        status = str(result.get("status") or "ready")
    else:
        status = "armed"
    return {
        "enabled": enabled,
        "mode": str(config.get("mode") or "plasmid_qc"),
        "workflow_preset": config.get("workflow_preset"),
        "reference_molbio_sequence_id": config.get("reference_molbio_sequence_id"),
        "reference_molbio_revision_id": config.get("reference_molbio_revision_id"),
        "barcode": config.get("barcode"),
        "status": status,
        "handoff_summary": result.get("handoff_summary") if result else None,
        "error": result.get("error") if result else None,
    }


_INTENT_ALLOWED_KEYS = frozenset(
    {
        "option_id",
        "option_receipt_id",
        "sample_id",
        "experiment_group",
        "pool_output",
        "barcode_samples",
        "basecalling",
        "barcoding",
        "alignment",
        "adaptive_sampling",
        "sequencing",
        "run_until",
        "output",
        "auto_handoff",
    }
)


async def create_run_intent(position: str, payload: dict[str, Any]) -> dict[str, Any]:
    """Consume one opaque option receipt into an ARMED durable ledger row."""
    if not isinstance(payload, dict) or set(payload) - _INTENT_ALLOWED_KEYS:
        raise ValueError("run intent accepts only opaque option receipt IDs and bounded sample/protocol metadata")
    option_id = str(payload.get("option_id") or "").strip()
    receipt_id = str(payload.get("option_receipt_id") or "").strip()
    if not option_id or not receipt_id:
        raise ValueError("opaque option_id and option_receipt_id are required")
    sample_id = _bounded_metadata(payload, "sample_id")
    experiment_group = _bounded_metadata(payload, "experiment_group")
    pool_output = payload.get("pool_output")
    if pool_output is not None and not isinstance(pool_output, bool):
        raise ValueError("pool_output must be boolean")
    auto_handoff_choice = _auto_handoff_choice(payload.get("auto_handoff"))

    # Resolve optional MolBio library references BEFORE opening the main DB write lock.
    resolved_align_molbio: tuple[str, dict[str, Any]] | None = None
    raw_align = payload.get("alignment")
    if isinstance(raw_align, dict) and raw_align.get("reference_molbio_sequence_id") and not raw_align.get("reference_path"):
        resolved_align_molbio = await resolve_molbio_reference_fasta(
            str(raw_align["reference_molbio_sequence_id"]),
            raw_align.get("reference_molbio_revision_id"),
            label="alignment",
        )
    resolved_adaptive_molbio: tuple[str, dict[str, Any]] | None = None
    raw_adaptive = payload.get("adaptive_sampling")
    if (
        isinstance(raw_adaptive, dict)
        and str(raw_adaptive.get("mode") or "") != "barcode_balance"
        and raw_adaptive.get("reference_molbio_sequence_id")
        and not raw_adaptive.get("reference_path")
    ):
        resolved_adaptive_molbio = await resolve_molbio_reference_fasta(
            str(raw_adaptive["reference_molbio_sequence_id"]),
            raw_adaptive.get("reference_molbio_revision_id"),
            label="adaptive sampling",
        )

    async with async_session() as session:
        # The shared opaque handle remains single-use even when several callers
        # selected it from passive catalog reads. Check expiry after lock wait.
        await session.execute(text("BEGIN IMMEDIATE"))
        now = _utc_now()
        receipt = (
            await session.execute(
                select(OntProtocolOptionReceipt).where(
                    OntProtocolOptionReceipt.id == receipt_id,
                    OntProtocolOptionReceipt.option_id == option_id,
                    OntProtocolOptionReceipt.position_id == position,
                )
            )
        ).scalar_one_or_none()
        if receipt is None or receipt.consumed_at is not None or receipt.expires_at <= now:
            raise ValueError("opaque option receipt is unknown, expired, or already consumed")
        snapshot = receipt.source_snapshot if isinstance(receipt.source_snapshot, dict) else {}
        basecalling_choice = _basecalling_choice(payload.get("basecalling"), snapshot)
        barcoding_choice = _barcoding_choice(payload.get("barcoding"), snapshot)
        barcode_samples = _barcode_samples(
            payload.get("barcode_samples"),
            snapshot.get("kit"),
            snapshot=snapshot,
            barcoding_choice=barcoding_choice,
        )
        alignment_choice = _alignment_choice(
            payload.get("alignment"), snapshot, resolved_molbio_ref=resolved_align_molbio
        )
        adaptive_choice = _adaptive_sampling_choice(
            payload.get("adaptive_sampling"), resolved_molbio_ref=resolved_adaptive_molbio
        )
        sequencing_choice = _sequencing_choice(payload.get("sequencing"))
        run_until_choice = _run_until_choice(payload.get("run_until"))
        output_choice = _output_choice(payload.get("output"))
        run_id = _new_run_id()
        record = OntInstrumentRun(
            id=run_id,
            position_id=position,
            minknow_run_id=None,
            state="armed",
            observed_at=now,
            observed_generation=1,
            sample_id=sample_id,
            experiment_group=experiment_group,
            kit=snapshot.get("kit"),
            output_directories=dict(snapshot.get("output_directories") or {}),
            output_files={"fastq": [], "pod5": [], "bam": []},
            handoff_ready=False,
            last_minknow_payload={"source_digest": receipt.source_digest, "event": "preflight_armed"},
        )
        preflight = OntInstrumentRunPreflight(
            id=_new_preflight_id(),
            run_id=run_id,
            option_receipt_id=receipt.id,
            selected_option_id=receipt.option_id,
            flow_cell_identity_sha256=receipt.flow_cell_identity_sha256,
            source_digest=receipt.source_digest,
            capability_digest=receipt.capability_digest,
            source_snapshot=receipt.source_snapshot,
            expires_at=receipt.expires_at,
            created_at=now,
        )
        armed_payload: dict[str, Any] = {
            "preflight_id": preflight.id,
            "source_digest": receipt.source_digest,
        }
        if pool_output is not None:
            armed_payload["pool_output"] = pool_output
        if barcode_samples:
            armed_payload["barcode_samples"] = barcode_samples
        if basecalling_choice:
            armed_payload["basecalling"] = basecalling_choice
        if barcoding_choice:
            armed_payload["barcoding"] = barcoding_choice
        if alignment_choice:
            armed_payload["alignment"] = alignment_choice
        if adaptive_choice:
            armed_payload["adaptive_sampling"] = adaptive_choice
        if sequencing_choice:
            armed_payload["sequencing"] = sequencing_choice
        if run_until_choice:
            armed_payload["run_until"] = run_until_choice
        if output_choice:
            armed_payload["output"] = output_choice
        if auto_handoff_choice:
            armed_payload["auto_handoff"] = auto_handoff_choice
        event = OntInstrumentRunEvent(
            id=_new_event_id(),
            run_id=run_id,
            event_type="preflight_armed",
            state="armed",
            observed_at=now,
            observed_generation=1,
            minknow_payload=armed_payload,
            output_files={"fastq": [], "pod5": [], "bam": []},
        )
        receipt.consumed_at = now
        session.add_all((record, preflight, event))
        await session.commit()
        return await _run_response(session, record)


_EXTENDED_BASECALLING_START_KEYS = (
    "model_version",
    "duplex",
    "stereo_model",
    "min_duplex_qscore",
    "min_read_length",
    "min_bases",
    "max_bases",
    "enable_read_splitting",
    "min_score_read_splitting",
    "estimate_poly_a",
)


async def validate_armed_intent_start(run_id: str, payload: dict[str, Any]) -> dict[str, Any]:
    """Revalidate an armed intent against the live position, then start it in MinKNOW."""
    if not isinstance(payload, dict) or set(payload) - {"confirm_start", "intent_generation"}:
        raise ValueError("start accepts only confirm_start and the current intent_generation")
    if payload.get("confirm_start") is not True:
        raise ValueError("confirm_start=true is required before validating a MinKNOW run intent")
    async with async_session() as session:
        record = await _load_run(session, run_id)
        preflight = await _preflight_for_run(session, run_id)
        if record.state != "armed" or preflight is None:
            raise ValueError("run is not an armed protocol intent")
        if payload.get("intent_generation") != record.observed_generation:
            raise ValueError("intent_generation does not match the current durable ledger generation")
        now = _utc_now()
        if preflight.expires_at <= now:
            preflight.invalidated_at = now
            preflight.invalidation_reason = "preflight_expired"
            await _append_observation(session, record, event_type="preflight_expired", state="armed", minknow_payload={"reason": "preflight_expired"})
            await session.commit()
            raise ValueError("protocol preflight receipt has expired")
        # The browser-facing position route is intentionally redacted. Re-read
        # the server-side protocol/options seam once with the exact saved
        # selection parameters so the durable receipt can be compared against
        # real flow-cell and capability data without sending it to the browser.
        stored_snapshot = preflight.source_snapshot if isinstance(preflight.source_snapshot, dict) else {}
        snapshot_kit = stored_snapshot.get("kit")
        snapshot_exp = list(stored_snapshot.get("expansion_kits") or [])
        snapshot_req_protocol = stored_snapshot.get("requested_protocol_id")
        snapshot_bc_enabled = stored_snapshot.get("basecalling_enabled") is True
        live = await asyncio.to_thread(
            _call_get_position_protocol_options,
            record.position_id,
            snapshot_kit,
            expansion_kits=snapshot_exp or None,
            protocol_id=snapshot_req_protocol,
            basecalling_enabled=snapshot_bc_enabled,
        )
        invalid_reason = None
        if not isinstance(live, dict):
            invalid_reason = "protocol_capability_unavailable"
        elif str(live.get("position") or record.position_id) != record.position_id:
            invalid_reason = "position_mismatch"
        elif not _is_supported_device_type(live.get("device_type")):
            invalid_reason = "unsupported_device_type"
        elif not _flowcell_present(live):
            invalid_reason = "flowcell_absent"
        elif _flow_cell_identity(live) != preflight.flow_cell_identity_sha256:
            invalid_reason = "flowcell_mismatch"
        elif (
            (live.get("running") is not None and live.get("running") is not False)
            or live.get("current_protocol")
        ):
            invalid_reason = "position_protocol_changed"
        elif (
            live.get("can_start") is not True
            or not isinstance(live.get("basecalling_enabled"), bool)
            or _catalog_blockers(live)
        ):
            invalid_reason = "protocol_capability_unavailable"
        else:
            fresh_snapshot = {
                **_option_snapshot(
                    record.position_id,
                    live,
                    expansion_kits=snapshot_exp,
                    requested_protocol_id=snapshot_req_protocol,
                ),
                "run_hours": stored_snapshot.get("run_hours", DEFAULT_RUN_HOURS),
            }
            fresh_source_digest = _canonical_digest(fresh_snapshot)
            fresh_capability_digest = _canonical_digest(
                {
                    "protocol_id": fresh_snapshot["protocol_id"],
                    "kit": fresh_snapshot["kit"],
                    "expansion_kits": fresh_snapshot["expansion_kits"],
                    "basecalling_enabled": fresh_snapshot["basecalling_enabled"],
                    "basecalling_options": fresh_snapshot["basecalling_options"],
                }
            )
            if fresh_capability_digest != preflight.capability_digest:
                invalid_reason = "capability_mismatch"
            elif fresh_source_digest != preflight.source_digest:
                invalid_reason = "source_digest_mismatch"
        if invalid_reason:
            preflight.invalidated_at = now
            preflight.invalidation_reason = invalid_reason
            await _append_observation(session, record, event_type="preflight_invalidated", state="armed", minknow_payload={"reason": invalid_reason})
            await session.commit()
            raise ValueError(f"protocol preflight is stale: {invalid_reason}")
        await _append_observation(session, record, event_type="preflight_revalidated", state="armed", minknow_payload={"source": "fresh_position_read"})
        snapshot = stored_snapshot
        basecalling = snapshot.get("basecalling_options") if isinstance(snapshot.get("basecalling_options"), dict) else {}
        simplex_models = basecalling.get("simplex_models") or []
        armed_events = await _events_for_run(session, run_id)
        choice = _run_basecalling_choice(armed_events)
        barcoding_choice = _run_barcoding_choice(armed_events)
        bc_enabled = snapshot.get("basecalling_enabled") is True
        start_request: dict[str, Any] = {
            "confirm_start": True,
            "start_request_id": record.id,
            "protocol_id": snapshot.get("protocol_id"),
            "basecalling_enabled": bc_enabled,
            "simplex_model": (
                (choice.get("simplex_model") if choice else (simplex_models[0] if simplex_models else None))
                if bc_enabled
                else None
            ),
            "min_qscore": (
                (choice.get("min_qscore") if choice else basecalling.get("min_qscore"))
                if bc_enabled
                else None
            ),
            "run_hours": float(snapshot.get("run_hours") or DEFAULT_RUN_HOURS),
            "sample_id": record.sample_id,
            "experiment_group": record.experiment_group,
        }
        if snapshot_exp:
            start_request["expansion_kits"] = snapshot_exp
        if choice and choice.get("modified_models"):
            start_request["modified_models"] = choice["modified_models"]
        if choice:
            extended_bc = {k: choice[k] for k in _EXTENDED_BASECALLING_START_KEYS if k in choice}
            if extended_bc:
                start_request.update(extended_bc)
                start_request["basecalling"] = {
                    "enabled": bc_enabled,
                    **extended_bc,
                }
                if extended_bc.get("duplex") is True and snapshot.get("kit"):
                    start_request["kit"] = snapshot["kit"]
        if barcoding_choice and barcoding_choice.get("enabled") is False:
            start_request["barcoding"] = {"enabled": False}
        else:
            effective_bc_kits: list[str] = []
            if barcoding_choice and barcoding_choice.get("kits"):
                effective_bc_kits = list(barcoding_choice["kits"])
            else:
                effective_bc_kits = _derive_barcoding_kits_for_selection(snapshot)
            if effective_bc_kits:
                start_request["barcoding_kits"] = effective_bc_kits
            if barcoding_choice:
                bc_payload = dict(barcoding_choice)
                if effective_bc_kits and "kits" not in bc_payload:
                    bc_payload["kits"] = effective_bc_kits
                start_request["barcoding"] = bc_payload
                for flag in ("trim_barcodes", "barcodes_both_ends", "ignore_unspecified_barcodes"):
                    if flag in barcoding_choice:
                        start_request[flag] = barcoding_choice[flag]
        if (pool_output := _run_pool_output(armed_events)) is not None:
            start_request["pool_output"] = pool_output
        if samples := _run_barcode_samples(armed_events):
            start_request["barcode_samples"] = samples
        if alignment := _run_alignment_choice(armed_events):
            start_request["alignment"] = alignment
        if adaptive := _run_adaptive_sampling(armed_events):
            start_request["adaptive_sampling"] = adaptive
        if sequencing := _run_sequencing_choice(armed_events):
            start_request["sequencing"] = sequencing
        if run_until := _run_until_choice_from_events(armed_events):
            start_request["run_until"] = run_until
        if output := _run_output_choice(armed_events):
            start_request["output"] = output
        # Durably record that BMS is about to start before calling MinKNOW, so a
        # crash or timeout can never leave an untracked run behind.
        await _append_observation(session, record, event_type="start_requested", state="starting",
                                  minknow_payload={"protocol_id": start_request["protocol_id"]})
        await session.commit()
        quoted_pos = urllib.parse.quote(str(record.position_id), safe="")
        try:
            started = await asyncio.to_thread(
                request_host_agent,
                "POST",
                f"/ont/positions/{quoted_pos}/protocol-runs",
                start_request,
                timeout=60.0,
            )
        except HostAgentRequestError as exc:
            detail = _safe_host_error_detail(exc, "MinKNOW refused to start the run")
            known_rejection = (exc.status_code < 500 or
                               isinstance(exc.detail, dict) and exc.detail.get("start_outcome") == "rejected")
            if not known_rejection:
                await _append_observation(session, record, event_type="start_outcome_unknown", state="unknown",
                                          minknow_payload={"reason": "host_start_outcome_unknown"})
                await session.commit()
                raise RuntimeError("Lost contact with MinKNOW while starting. Check MinKNOW before retrying.") from exc
            await _append_observation(session, record, event_type="start_failed", state="failed",
                                      minknow_payload={"status_code": exc.status_code})
            await session.commit()
            raise ValueError(f"MinKNOW did not start the run: {detail}") from exc
        except Exception as exc:  # noqa: BLE001 - outcome unknown; MinKNOW may have started it
            await _append_observation(session, record, event_type="start_outcome_unknown", state="unknown",
                                      minknow_payload={"reason": "host_agent_unreachable"})
            await session.commit()
            raise RuntimeError("Lost contact with MinKNOW while starting. Check MinKNOW before retrying.") from exc
        minknow_run_id = str((started or {}).get("minknow_run_id") or "").strip() if isinstance(started, dict) else ""
        if not minknow_run_id:
            await _append_observation(session, record, event_type="start_outcome_unknown", state="unknown",
                                      minknow_payload={"reason": "no_run_id_returned"})
            await session.commit()
            raise RuntimeError("MinKNOW accepted the start but returned no run id. Check MinKNOW.")
        record.minknow_run_id = minknow_run_id
        await _append_observation(session, record, event_type="start_accepted", state="starting",
                                  minknow_payload={"source": "minknow_start"})
        await session.commit()
    return await reconcile_instrument_run(run_id)


async def pause_instrument_run(run_id: str, *, confirm_pause: bool) -> dict[str, Any]:
    """Ask MinKNOW to pause a running BMS-managed sequencing run."""
    if confirm_pause is not True:
        raise ValueError("confirm_pause=true is required to pause a run")
    async with async_session() as session:
        record = await _load_run(session, run_id)
        if record.state not in {"starting", "running", "unknown"} or not record.minknow_run_id:
            raise ValueError(f"run is {record.state}; only an active MinKNOW run can be paused")
        quoted = urllib.parse.quote(str(record.minknow_run_id), safe="")
        try:
            await asyncio.to_thread(
                request_host_agent,
                "POST",
                f"/ont/runs/{quoted}/pause",
                {"confirm_pause": True},
                timeout=30.0,
            )
        except HostAgentRequestError as exc:
            detail = _safe_host_error_detail(exc, "MinKNOW refused to pause the run")
            raise ValueError(f"MinKNOW did not pause the run: {detail}") from exc
        if record.state != "unknown":
            await _append_observation(
                session,
                record,
                event_type="pause_requested",
                state="paused",
                minknow_payload={"source": "bms_pause"},
            )
            await session.commit()
    return await reconcile_instrument_run(run_id)


async def resume_instrument_run(run_id: str, *, confirm_resume: bool) -> dict[str, Any]:
    """Ask MinKNOW to resume a paused BMS-managed sequencing run."""
    if confirm_resume is not True:
        raise ValueError("confirm_resume=true is required to resume a run")
    async with async_session() as session:
        record = await _load_run(session, run_id)
        if record.state not in {"paused", "running", "unknown"} or not record.minknow_run_id:
            raise ValueError(f"run is {record.state}; only a paused MinKNOW run can be resumed")
        quoted = urllib.parse.quote(str(record.minknow_run_id), safe="")
        try:
            await asyncio.to_thread(
                request_host_agent,
                "POST",
                f"/ont/runs/{quoted}/resume",
                {"confirm_resume": True},
                timeout=30.0,
            )
        except HostAgentRequestError as exc:
            detail = _safe_host_error_detail(exc, "MinKNOW refused to resume the run")
            raise ValueError(f"MinKNOW did not resume the run: {detail}") from exc
        if record.state == "paused":
            await _append_observation(
                session,
                record,
                event_type="resume_requested",
                state="running",
                minknow_payload={"source": "bms_resume"},
            )
            await session.commit()
    return await reconcile_instrument_run(run_id)


async def trigger_instrument_run_mux_scan(run_id: str, *, confirm_mux_scan: bool) -> dict[str, Any]:
    """Ask MinKNOW to trigger an immediate mux scan on an active BMS-managed run."""
    if confirm_mux_scan is not True:
        raise ValueError("confirm_mux_scan=true is required to trigger a mux scan")
    async with async_session() as session:
        record = await _load_run(session, run_id)
        if record.state not in {"starting", "running", "paused", "unknown"} or not record.minknow_run_id:
            raise ValueError(f"run is {record.state}; only an active MinKNOW run can trigger a mux scan")
        minknow_run_id = record.minknow_run_id
    quoted = urllib.parse.quote(str(minknow_run_id), safe="")
    try:
        host_payload = await asyncio.to_thread(
            request_host_agent,
            "POST",
            f"/ont/runs/{quoted}/mux-scan",
            {"confirm_mux_scan": True},
            timeout=30.0,
        )
    except HostAgentRequestError as exc:
        detail = _safe_host_error_detail(exc, "MinKNOW refused to trigger a mux scan")
        raise ValueError(f"MinKNOW did not trigger a mux scan: {detail}") from exc
    payload = host_payload if isinstance(host_payload, dict) else {}
    accepted = payload.get("accepted", payload.get("triggered", True)) is not False
    return {
        "run_id": run_id,
        "accepted": accepted,
        "triggered": accepted,
        "detail": _sanitize_label(payload.get("detail"), "Mux scan requested."),
        "fake_or_demo_devices": False,
    }


async def stop_instrument_run(
    run_id: str,
    *,
    confirm_stop: bool,
    data_action: str = "default",
) -> dict[str, Any]:
    """Ask MinKNOW to stop an active or paused BMS-managed run; status polling records the result."""
    if confirm_stop is not True:
        raise ValueError("confirm_stop=true is required to stop a run")
    if data_action not in _STOP_DATA_ACTIONS:
        raise ValueError("data_action must be default, finish_processing, or keep_all_data")
    async with async_session() as session:
        record = await _load_run(session, run_id)
        if record.state not in {"starting", "running", "paused", "unknown"} or not record.minknow_run_id:
            raise ValueError(f"run is {record.state}; only an active MinKNOW run can be stopped")
        stop_body: dict[str, Any] = {"confirm_stop": True}
        if data_action != "default":
            stop_body["data_action"] = data_action
        quoted = urllib.parse.quote(str(record.minknow_run_id), safe="")
        try:
            await asyncio.to_thread(
                request_host_agent,
                "POST",
                f"/ont/runs/{quoted}/stop",
                stop_body,
                timeout=30.0,
            )
        except HostAgentRequestError as exc:
            detail = _safe_host_error_detail(exc, "MinKNOW refused to stop the run")
            raise ValueError(f"MinKNOW did not stop the run: {detail}") from exc
        if record.state != "unknown":
            await _append_observation(session, record, event_type="stop_requested", state="stopping",
                                      minknow_payload={"source": "bms_stop", "data_action": data_action})
            await session.commit()
    return await reconcile_instrument_run(run_id)


def _sanitize_run_until_state(raw: Any) -> dict[str, Any] | None:
    if not isinstance(raw, dict):
        return None
    stop_raw = raw.get("stop_criteria")
    pause_raw = raw.get("pause_criteria")
    progress_raw = raw.get("progress")
    result: dict[str, Any] = {}
    if isinstance(stop_raw, dict):
        result["stop_criteria"] = {
            str(k): v
            for k, v in stop_raw.items()
            if str(k) in _ALL_RUN_UNTIL_CRITERIA_KEYS and (isinstance(v, (int, float)) and not isinstance(v, bool))
        }
    else:
        result["stop_criteria"] = {}
    if isinstance(pause_raw, dict):
        result["pause_criteria"] = {
            str(k): v
            for k, v in pause_raw.items()
            if str(k) in _ALL_RUN_UNTIL_CRITERIA_KEYS and (isinstance(v, (int, float)) and not isinstance(v, bool))
        }
    else:
        result["pause_criteria"] = {}
    if isinstance(progress_raw, dict):
        safe_progress: dict[str, Any] = {}
        for k, v in list(progress_raw.items())[:64]:
            key = _safe_short_str(k, max_len=64)
            if not key:
                continue
            if isinstance(v, (bool, int, float)):
                if isinstance(v, float) and not math.isfinite(v):
                    continue
                safe_progress[key] = v
            elif isinstance(v, dict):
                safe_progress[key] = {
                    str(sk): sv
                    for sk, sv in list(v.items())[:32]
                    if isinstance(sv, (bool, int, float)) and not (isinstance(sv, float) and not math.isfinite(sv))
                }
        result["progress"] = safe_progress
    else:
        result["progress"] = {}
    result["eta_seconds"] = _safe_int(raw.get("eta_seconds"))
    return result


async def get_instrument_run_until(run_id: str) -> dict[str, Any]:
    """Read current live Run-Until criteria and progress for one BMS-managed run."""
    async with async_session() as session:
        record = await _load_run(session, run_id)
        if not record.minknow_run_id:
            raise ValueError("run has not started in MinKNOW")
        minknow_run_id = record.minknow_run_id
    quoted = urllib.parse.quote(str(minknow_run_id), safe="")
    try:
        host_payload = await asyncio.to_thread(
            request_host_agent, "GET", f"/ont/runs/{quoted}/run-until", timeout=20.0
        )
    except HostAgentRequestError as exc:
        detail = _safe_host_error_detail(exc, "Could not read run-until criteria from MinKNOW")
        raise ValueError(detail) from exc
    state = _sanitize_run_until_state(host_payload) or {
        "stop_criteria": {},
        "pause_criteria": {},
        "progress": {},
        "eta_seconds": None,
    }
    return {"run_id": run_id, **state, "fake_or_demo_devices": False}


async def update_instrument_run_until(run_id: str, payload: dict[str, Any]) -> dict[str, Any]:
    """Update live Run-Until stop/pause criteria for an active BMS-managed run."""
    if not isinstance(payload, dict) or set(payload) - {"stop_criteria", "pause_criteria"}:
        raise ValueError("run-until update accepts only stop_criteria and pause_criteria")
    body: dict[str, Any] = {}
    for section in ("stop_criteria", "pause_criteria"):
        if section in payload and payload[section] is not None:
            body[section] = _validate_run_until_criteria(payload[section], section=section)
    if not body:
        raise ValueError("Provide stop_criteria and/or pause_criteria (use {} to clear)")
    async with async_session() as session:
        record = await _load_run(session, run_id)
        if record.state not in {"starting", "running", "paused", "unknown"} or not record.minknow_run_id:
            raise ValueError(f"run is {record.state}; only an active MinKNOW run can update run-until criteria")
        minknow_run_id = record.minknow_run_id
    quoted = urllib.parse.quote(str(minknow_run_id), safe="")
    try:
        host_payload = await asyncio.to_thread(
            request_host_agent, "POST", f"/ont/runs/{quoted}/run-until", body, timeout=20.0
        )
    except HostAgentRequestError as exc:
        detail = _safe_host_error_detail(exc, "MinKNOW refused run-until criteria update")
        raise ValueError(detail) from exc
    state = _sanitize_run_until_state(host_payload) or {
        "stop_criteria": body.get("stop_criteria", {}),
        "pause_criteria": body.get("pause_criteria", {}),
        "progress": {},
        "eta_seconds": None,
    }
    return {"run_id": run_id, **state, "fake_or_demo_devices": False}


async def get_instrument_run_report(run_id: str, *, report_format: str = "html") -> dict[str, Any]:
    """Generate/fetch MinKNOW's official HTML or JSON run report for a BMS-managed run."""
    if report_format not in _REPORT_FORMATS:
        raise ValueError("format must be html or json")
    async with async_session() as session:
        record = await _load_run(session, run_id)
        if not record.minknow_run_id:
            raise ValueError("run has not started in MinKNOW")
        minknow_run_id = record.minknow_run_id
    quoted = urllib.parse.quote(str(minknow_run_id), safe="")
    try:
        host_payload = await asyncio.to_thread(
            request_host_agent,
            "GET",
            f"/ont/runs/{quoted}/report",
            query={"format": report_format},
            timeout=60.0,
        )
    except HostAgentRequestError as exc:
        detail = _safe_host_error_detail(exc, "MinKNOW could not generate the run report")
        raise ValueError(detail) from exc
    if not isinstance(host_payload, dict):
        raise RuntimeError("host-agent returned non-object run report payload")
    return {
        "run_id": run_id,
        "format": report_format,
        "content": _scrub_report_content(str(host_payload.get("content") or ""), report_format=report_format),
        "fake_or_demo_devices": False,
    }


def _safe_histogram(raw: Any) -> dict[str, Any] | None:
    if not isinstance(raw, dict) or not isinstance(raw.get("buckets"), list) or not raw["buckets"]:
        return None
    buckets: list[dict[str, Any]] = []
    for item in raw["buckets"][:240]:
        if not isinstance(item, dict):
            continue
        start = _safe_float(item.get("start"))
        end = _safe_float(item.get("end"))
        val = _safe_int(item.get("value"))
        if start is None or end is None or val is None:
            continue
        buckets.append({"start": start, "end": end, "value": val})
    if not buckets:
        return None
    result: dict[str, Any] = {"buckets": buckets}
    for modal_key in ("modal_q_score", "modal_q_accuracy"):
        modal_val = _safe_float(raw.get(modal_key))
        if modal_val is not None:
            result[modal_key] = modal_val
    return result


def _live_charts(value: Any) -> dict[str, Any]:
    """The graph series MinKNOW gave for a run, bounded for the browser."""
    if not isinstance(value, dict):
        return {"pore_activity": [], "cumulative": [], "read_lengths": None}

    def rows(key: str) -> list[dict[str, Any]]:
        return [dict(item) for item in value.get(key) or [] if isinstance(item, dict)][:240]

    lengths = value.get("read_lengths")
    charts: dict[str, Any] = {
        "pore_activity": rows("pore_activity"),
        "cumulative": rows("cumulative"),
        "read_lengths": lengths if isinstance(lengths, dict) and lengths.get("buckets") else None,
    }
    if "q_scores" in value:
        charts["q_scores"] = _safe_histogram(value.get("q_scores"))
    if "q_accuracy" in value:
        charts["q_accuracy"] = _safe_histogram(value.get("q_accuracy"))
    for series_key in ("q_score_boxplots", "speed_boxplots", "temperature", "bias_voltages"):
        if series_key in value:
            charts[series_key] = rows(series_key)
    return charts


def _sanitize_mux_scans(raw: Any) -> list[dict[str, Any]]:
    if not isinstance(raw, list):
        return []
    scans: list[dict[str, Any]] = []
    for item in raw[:240]:
        if not isinstance(item, dict):
            continue
        ts = _safe_int(item.get("timestamp_seconds"))
        counts_raw = item.get("counts")
        if ts is None or not isinstance(counts_raw, dict):
            continue
        counts = {
            str(k): int(v)
            for k, v in list(counts_raw.items())[:32]
            if isinstance(k, str) and len(k) <= 64 and isinstance(v, int) and not isinstance(v, bool)
        }
        scans.append({"timestamp_seconds": ts, "counts": counts})
    return scans


def _sanitize_alignment_summary(raw: Any) -> list[dict[str, Any]]:
    if not isinstance(raw, list):
        return []
    entries: list[dict[str, Any]] = []
    for item in raw[:500]:
        if not isinstance(item, dict):
            continue
        ref_raw = str(item.get("reference") or "").strip()
        if not ref_raw:
            continue
        ref_name = Path(ref_raw).name if "/" in ref_raw else ref_raw
        ref_name = _safe_short_str(ref_name, max_len=160) or "reference"
        entries.append(
            {
                "reference": ref_name,
                "barcode": _safe_short_str(item.get("barcode"), max_len=64),
                "read_count": _safe_int(item.get("read_count")) or 0,
                "pass_reads": _safe_int(item.get("pass_reads")) or 0,
                "pass_bases": _safe_int(item.get("pass_bases")) or 0,
            }
        )
    return entries


def _sanitize_end_reason_breakdown(raw: Any) -> list[dict[str, Any]]:
    if not isinstance(raw, list):
        return []
    entries: list[dict[str, Any]] = []
    for item in raw[:32]:
        if not isinstance(item, dict):
            continue
        code = _safe_int(item.get("code"))
        key = _safe_enum(item.get("key"))
        if code is None or not key:
            continue
        entries.append({
            "code": code,
            "key": key,
            "label": _safe_short_str(item.get("label"), max_len=128) or key,
            "category": _safe_enum(item.get("category")) or "unknown",
            "read_count": _safe_int(item.get("read_count")) or 0,
            "pass_reads": _safe_int(item.get("pass_reads")) or 0,
            "fail_reads": _safe_int(item.get("fail_reads")) or 0,
            "pass_bases": _safe_int(item.get("pass_bases")) or 0,
            "fail_bases": _safe_int(item.get("fail_bases")) or 0,
            "estimated_bases": _safe_int(item.get("estimated_bases")) or 0,
            "fraction_of_reads": round(_safe_float(item.get("fraction_of_reads")) or 0.0, 4),
        })
    return entries


def _sanitize_writer_throughput(raw: Any) -> dict[str, int] | None:
    if not isinstance(raw, dict):
        return None
    bw = _safe_int(raw.get("bytes_written"))
    rw = _safe_int(raw.get("reads_written"))
    fw = _safe_int(raw.get("files_written"))
    produced = _safe_int(raw.get("bytes_to_write_produced"))
    failed = _safe_int(raw.get("bytes_to_write_failed"))
    if bw is None and rw is None and fw is None and produced is None and failed is None:
        return None
    result: dict[str, int] = {
        "bytes_written": bw or 0,
        "reads_written": rw or 0,
    }
    if produced is not None:
        result["bytes_to_write_produced"] = produced
    if failed is not None:
        result["bytes_to_write_failed"] = failed
    if fw is not None:
        result["files_written"] = fw
    return result


def _sanitize_read_length_n50(raw: Any) -> dict[str, float | None] | None:
    if not isinstance(raw, dict):
        return None
    est = _safe_float(raw.get("estimated_n50"))
    bc = _safe_float(raw.get("basecalled_n50"))
    if est is not None and est <= 0:
        est = None
    if bc is not None and bc <= 0:
        bc = None
    if est is None and bc is None:
        return None
    return {
        "estimated_n50": est,
        "basecalled_n50": bc,
    }


def _sanitize_channel_map(raw: Any) -> dict[str, Any] | None:
    if not isinstance(raw, dict):
        return None
    width = _safe_int(raw.get("width"))
    height = _safe_int(raw.get("height"))
    raw_channels = raw.get("channels")
    if width is None or height is None or not isinstance(raw_channels, list):
        return None
    channels: list[dict[str, Any]] = []
    for item in raw_channels[:3072]:
        if not isinstance(item, dict):
            continue
        ch = _safe_int(item.get("channel"))
        x = _safe_int(item.get("x"))
        y = _safe_int(item.get("y"))
        if ch is None or x is None or y is None:
            continue
        channels.append(
            {
                "channel": ch,
                "x": x,
                "y": y,
                "state": _safe_enum(item.get("state")) or "unknown",
                "group": _safe_enum(item.get("group")) or "inactive",
            }
        )
    return {"width": width, "height": height, "channels": channels}


def _project_live_telemetry(
    live: dict[str, Any],
    *,
    run_id: str,
    state: str,
    samples: dict[str, str],
    barcoding: bool,
    include_channels: bool,
) -> dict[str, Any]:
    totals = {key: int(value or 0) for key, value in (live.get("totals") or {}).items()}
    barcodes = []
    for item in live.get("barcodes") or []:
        if not isinstance(item, dict) or not item.get("barcode"):
            continue
        name = str(item["barcode"])
        barcodes.append({
            "barcode": name,
            "alias": samples.get(name) or (item.get("alias") if item.get("alias") != name else None),
            **{key: int(item.get(key) or 0) for key in totals},
        })
    latest = live.get("latest_acquisition") if isinstance(live.get("latest_acquisition"), dict) else {}
    projected: dict[str, Any] = {
        "run_id": run_id,
        "status": state,
        "available": True,
        "basecalling_enabled": latest.get("basecalling_enabled") is True,
        "fraction_basecalled": latest.get("fraction_basecalled"),
        "fraction_skipped": latest.get("fraction_skipped"),
        "acquisition_count": live.get("acquisition_count"),
        "barcoding_enabled": barcoding or (live.get("barcoding_enabled") is True),
        "barcodes_available": live.get("barcodes_available") is not False,
        "started_at": latest.get("started_at"),
        "ended_at": latest.get("ended_at"),
        "channel_count": latest.get("channel_count"),
        "protocol_phase": _safe_enum(live.get("protocol_phase")),
        "can_pause": live.get("can_pause") is True,
        "can_trigger_mux_scan": live.get("can_trigger_mux_scan") is True,
        "run_until": _sanitize_run_until_state(live.get("run_until")),
        "mux_scans": _sanitize_mux_scans(live.get("mux_scans")),
        "alignment_summary": _sanitize_alignment_summary(live.get("alignment_summary")),
        "end_reason_breakdown": _sanitize_end_reason_breakdown(live.get("end_reason_breakdown")),
        "writer_throughput": _sanitize_writer_throughput(live.get("writer_throughput")),
        "read_length_n50": _sanitize_read_length_n50(live.get("read_length_n50")),
        "totals": totals,
        "barcodes": barcodes,
        "channels": live.get("channels") if isinstance(live.get("channels"), dict) else None,
        "charts": _live_charts(live.get("charts")),
        "channel_map": _sanitize_channel_map(live.get("channel_map")) if include_channels else None,
        "fake_or_demo_devices": False,
    }
    raw_warnings = live.get("warnings")
    if isinstance(raw_warnings, list) and raw_warnings:
        safe_warnings = [_safe_text(w, max_len=160) for w in raw_warnings[:16] if _safe_text(w, max_len=160)]
        if safe_warnings:
            projected["warnings"] = safe_warnings
    return projected


async def get_instrument_run_live(run_id: str, *, include_channels: bool = False) -> dict[str, Any]:
    """Live or completed telemetry (reads, basecalled yield, charts, pore map) for one BMS run."""
    async with async_session() as session:
        record = await _load_run(session, run_id)
        events = await _events_for_run(session, run_id)
        samples = {item["barcode"]: item["alias"] for item in _run_barcode_samples(events)}
        minknow_run_id, state = record.minknow_run_id, record.state
        bc_choice = _run_barcoding_choice(events)
        barcoding = (
            (bc_choice is None or bc_choice.get("enabled") is not False)
            and (record.kit in _barcoding_kits() or bool(bc_choice and bc_choice.get("kits")) or bool(samples))
        )
    empty = {"run_id": run_id, "status": state, "available": False, "fake_or_demo_devices": False}
    if not minknow_run_id:
        return empty
    quoted = urllib.parse.quote(str(minknow_run_id), safe="")
    try:
        if include_channels:
            live = await asyncio.to_thread(
                request_host_agent,
                "GET",
                f"/ont/runs/{quoted}/live",
                query={"include_channels": "1"},
                timeout=30.0,
            )
        else:
            live = await asyncio.to_thread(
                request_host_agent,
                "GET",
                f"/ont/runs/{quoted}/live",
                timeout=30.0,
            )
    except Exception as exc:  # noqa: BLE001 - monitoring is read-only; an unreachable MinKNOW shows as unavailable
        logger.debug("Live telemetry unavailable for run %s: %s", run_id, exc)
        return empty
    if not isinstance(live, dict) or live.get("available") is not True:
        return empty
    return _project_live_telemetry(
        live,
        run_id=run_id,
        state=state,
        samples=samples,
        barcoding=barcoding,
        include_channels=include_channels,
    )


async def list_position_minknow_runs(position: str) -> dict[str, Any]:
    """List recent MinKNOW protocol runs on a position and cross-link BMS-tracked runs."""
    quoted = urllib.parse.quote(str(position), safe="")
    try:
        host_payload = await asyncio.to_thread(
            request_host_agent, "GET", f"/ont/positions/{quoted}/runs", timeout=20.0
        )
    except HostAgentRequestError as exc:
        if exc.status_code == 404:
            raise KeyError(position) from exc
        raise
    if not isinstance(host_payload, dict):
        raise RuntimeError("host-agent returned non-object position runs payload")
    raw_runs = host_payload.get("runs") if isinstance(host_payload.get("runs"), list) else []
    minknow_ids = [
        str(item.get("minknow_run_id") or item.get("run_id") or "").strip()
        for item in raw_runs[:200]
        if isinstance(item, dict)
    ]
    minknow_ids = [rid for rid in minknow_ids if rid]
    tracked_by_minknow_id: dict[str, str] = {}
    if minknow_ids:
        async with async_session() as session:
            rows = (
                await session.execute(
                    select(OntInstrumentRun.minknow_run_id, OntInstrumentRun.id).where(
                        OntInstrumentRun.minknow_run_id.in_(minknow_ids)
                    )
                )
            ).all()
            tracked_by_minknow_id = {str(mk_id): str(bms_id) for mk_id, bms_id in rows if mk_id}
    runs: list[dict[str, Any]] = []
    for item in raw_runs[:200]:
        if not isinstance(item, dict):
            continue
        mk_id = _safe_short_str(item.get("minknow_run_id") or item.get("run_id"), max_len=128)
        if not mk_id:
            continue
        runs.append(
            {
                "minknow_run_id": mk_id,
                "protocol_id": _safe_protocol_id(item.get("protocol_id")),
                "purpose": _safe_short_str(item.get("purpose"), max_len=64),
                "state": _safe_enum(item.get("state")),
                "phase": _safe_enum(item.get("phase")),
                "sample_id": _safe_short_str(item.get("sample_id"), max_len=255),
                "experiment_group": _safe_short_str(item.get("experiment_group"), max_len=255),
                "started_at": _safe_int(item.get("started_at")),
                "ended_at": _safe_int(item.get("ended_at")),
                "flow_cell_id": _safe_short_str(item.get("flow_cell_id"), max_len=64),
                "product_code": _safe_short_str(item.get("product_code"), max_len=64),
                "pqc_result": _public_pqc_result(item.get("pqc_result")),
                "already_tracked_bms_run_id": tracked_by_minknow_id.get(mk_id),
            }
        )
    return {
        "position": position,
        "runs": runs,
        "fake_or_demo_devices": False,
    }


async def get_position_minknow_run_report(
    position: str,
    minknow_run_id: str,
    *,
    report_format: str = "html",
) -> dict[str, Any]:
    """Fetch official HTML or JSON report for any MinKNOW run on a position (tracked or external)."""
    cleaned_pos = str(position or "").strip()
    if not cleaned_pos:
        raise ValueError("position is required")
    if report_format not in _REPORT_FORMATS:
        raise ValueError("format must be html or json")
    cleaned = str(minknow_run_id or "").strip()
    if not _SAFE_RUN_ID_RE.fullmatch(cleaned):
        raise ValueError("invalid minknow_run_id")
    quoted = urllib.parse.quote(cleaned, safe="")
    try:
        host_payload = await asyncio.to_thread(
            request_host_agent,
            "GET",
            f"/ont/runs/{quoted}/report",
            query={"format": report_format, "position": cleaned_pos},
            timeout=60.0,
        )
    except HostAgentRequestError as exc:
        if exc.status_code == 404:
            raise KeyError(cleaned) from exc
        detail = _safe_host_error_detail(exc, "MinKNOW could not generate the run report")
        raise ValueError(detail) from exc
    if not isinstance(host_payload, dict):
        raise RuntimeError("host-agent returned non-object run report payload")
    reported_pos = _safe_short_str(host_payload.get("position"), max_len=64)
    if reported_pos is not None:
        if reported_pos != cleaned_pos:
            raise KeyError(cleaned)
    else:
        quoted_pos = urllib.parse.quote(cleaned_pos, safe="")
        try:
            pos_runs = await asyncio.to_thread(
                request_host_agent,
                "GET",
                f"/ont/positions/{quoted_pos}/runs",
                timeout=20.0,
            )
        except HostAgentRequestError as exc:
            if exc.status_code == 404:
                raise KeyError(cleaned) from exc
            detail = _safe_host_error_detail(exc, "Could not verify position run ownership")
            raise ValueError(detail) from exc
        run_ids = {
            str(item.get("minknow_run_id") or item.get("run_id") or "").strip()
            for item in (pos_runs.get("runs") if isinstance(pos_runs, dict) else []) or []
            if isinstance(item, dict)
        }
        if cleaned not in run_ids:
            raise KeyError(cleaned)
    return {
        "run_id": cleaned,
        "format": report_format,
        "content": _scrub_report_content(str(host_payload.get("content") or ""), report_format=report_format),
        "fake_or_demo_devices": False,
    }


def _active_run_id_for_position(position: str) -> str:
    quoted = urllib.parse.quote(str(position), safe="")
    try:
        pos_payload = get_ont_position(position)
    except HostAgentRequestError as exc:
        if exc.status_code == 404:
            raise KeyError(position) from exc
        raise
    pos_obj = _normalize_position_payload(pos_payload)
    cp = pos_obj.get("current_protocol") if isinstance(pos_obj, dict) else None
    run_id = str(cp.get("run_id") or "").strip() if isinstance(cp, dict) else ""
    if not run_id:
        try:
            live = request_host_agent("GET", f"/ont/positions/{quoted}/active-run/live", timeout=15.0)
            if isinstance(live, dict):
                run_id = str(live.get("minknow_run_id") or live.get("run_id") or "").strip()
        except Exception:  # noqa: BLE001
            run_id = ""
    if not run_id:
        raise ValueError(f"no active protocol run is running on position {position}")
    return run_id


def _request_position_active_run(
    method: str,
    position: str,
    suffix: str,
    payload: dict[str, Any] | None = None,
    *,
    timeout: float = 30.0,
) -> dict[str, Any]:
    quoted = urllib.parse.quote(str(position), safe="")
    try:
        result = request_host_agent(
            method,
            f"/ont/positions/{quoted}/active-run/{suffix}",
            payload,
            timeout=timeout,
        )
    except HostAgentRequestError as exc:
        detail_val = exc.detail.get("detail") if isinstance(exc.detail, dict) else exc.detail
        if exc.status_code == 404 and str(detail_val or "").strip().lower() == "not found":
            active_id = _active_run_id_for_position(position)
            quoted_id = urllib.parse.quote(active_id, safe="")
            result = request_host_agent(method, f"/ont/runs/{quoted_id}/{suffix}", payload, timeout=timeout)
        else:
            raise
    if not isinstance(result, dict):
        raise RuntimeError(f"host-agent returned non-object active-run {suffix} payload")
    return result


async def get_position_active_run_live(position: str, *, include_channels: bool = False) -> dict[str, Any]:
    """Read live telemetry for whichever run (BMS or external) is currently active on a position."""
    quoted = urllib.parse.quote(str(position), safe="")
    empty = {"run_id": position, "position": position, "status": "idle", "available": False, "fake_or_demo_devices": False}
    try:
        live = await asyncio.to_thread(
            request_host_agent,
            "GET",
            f"/ont/positions/{quoted}/active-run/live",
            query={"include_channels": "1"} if include_channels else None,
            timeout=30.0,
        )
    except HostAgentRequestError as exc:
        if exc.status_code == 404:
            raise KeyError(position) from exc
        logger.debug("Position active live telemetry returned HTTP %s for %s", exc.status_code, position)
        return empty
    except Exception as exc:  # noqa: BLE001
        logger.debug("Position active live telemetry unavailable for %s: %s", position, exc)
        return empty
    if not isinstance(live, dict) or live.get("available") is not True:
        return empty
    mk_run_id = _safe_short_str(live.get("minknow_run_id") or live.get("run_id"), max_len=128)
    bms_run_id: str | None = None
    samples: dict[str, str] = {}
    if mk_run_id:
        async with async_session() as session:
            tracked = (
                await session.execute(
                    select(OntInstrumentRun).where(OntInstrumentRun.minknow_run_id == mk_run_id)
                )
            ).scalar_one_or_none()
            if tracked is not None:
                bms_run_id = tracked.id
                samples = {item["barcode"]: item["alias"] for item in _run_barcode_samples(await _events_for_run(session, tracked.id))}
    raw_status = str(live.get("status") or "running").strip().lower()
    try:
        state = _normalized_state(raw_status, fallback="running")
    except ValueError:
        state = "running"
    projected = _project_live_telemetry(
        live,
        run_id=bms_run_id or mk_run_id or position,
        state=state,
        samples=samples,
        barcoding=bool(live.get("barcoding_enabled") or live.get("barcodes")),
        include_channels=include_channels,
    )
    projected["position"] = position
    projected["already_tracked_bms_run_id"] = bms_run_id
    return projected


async def pause_position_active_run(position: str, *, confirm_pause: bool) -> dict[str, Any]:
    if confirm_pause is not True:
        raise ValueError("confirm_pause=true is required to pause an active run")
    try:
        host_payload = await asyncio.to_thread(
            _request_position_active_run, "POST", position, "pause", {"confirm_pause": True}
        )
    except HostAgentRequestError as exc:
        if exc.status_code == 404:
            raise KeyError(position) from exc
        raise ValueError(_safe_host_error_detail(exc, "MinKNOW refused to pause the active run")) from exc
    return {
        "position": position,
        "accepted": host_payload.get("accepted", True) is not False,
        "detail": _sanitize_label(host_payload.get("detail"), "Pause requested for active run."),
        "fake_or_demo_devices": False,
    }


async def resume_position_active_run(position: str, *, confirm_resume: bool) -> dict[str, Any]:
    if confirm_resume is not True:
        raise ValueError("confirm_resume=true is required to resume an active run")
    try:
        host_payload = await asyncio.to_thread(
            _request_position_active_run, "POST", position, "resume", {"confirm_resume": True}
        )
    except HostAgentRequestError as exc:
        if exc.status_code == 404:
            raise KeyError(position) from exc
        raise ValueError(_safe_host_error_detail(exc, "MinKNOW refused to resume the active run")) from exc
    return {
        "position": position,
        "accepted": host_payload.get("accepted", True) is not False,
        "detail": _sanitize_label(host_payload.get("detail"), "Resume requested for active run."),
        "fake_or_demo_devices": False,
    }


async def trigger_position_active_run_mux_scan(position: str, *, confirm_mux_scan: bool) -> dict[str, Any]:
    if confirm_mux_scan is not True:
        raise ValueError("confirm_mux_scan=true is required to trigger a mux scan")
    try:
        host_payload = await asyncio.to_thread(
            _request_position_active_run, "POST", position, "mux-scan", {"confirm_mux_scan": True}
        )
    except HostAgentRequestError as exc:
        if exc.status_code == 404:
            raise KeyError(position) from exc
        raise ValueError(_safe_host_error_detail(exc, "MinKNOW refused to trigger a mux scan")) from exc
    accepted = host_payload.get("accepted", host_payload.get("triggered", True)) is not False
    return {
        "position": position,
        "accepted": accepted,
        "triggered": accepted,
        "detail": _sanitize_label(host_payload.get("detail"), "Mux scan requested for active run."),
        "fake_or_demo_devices": False,
    }


async def stop_position_active_run(
    position: str,
    *,
    confirm_stop: bool,
    data_action: str = "default",
) -> dict[str, Any]:
    if confirm_stop is not True:
        raise ValueError("confirm_stop=true is required to stop an active run")
    if data_action not in _STOP_DATA_ACTIONS:
        raise ValueError("data_action must be default, finish_processing, or keep_all_data")
    body: dict[str, Any] = {"confirm_stop": True}
    if data_action != "default":
        body["data_action"] = data_action
    try:
        host_payload = await asyncio.to_thread(
            _request_position_active_run, "POST", position, "stop", body
        )
    except HostAgentRequestError as exc:
        if exc.status_code == 404:
            raise KeyError(position) from exc
        raise ValueError(_safe_host_error_detail(exc, "MinKNOW refused to stop the active run")) from exc
    return {
        "position": position,
        "accepted": host_payload.get("accepted", True) is not False,
        "detail": _sanitize_label(host_payload.get("detail"), "Stop requested for active run."),
        "fake_or_demo_devices": False,
    }


async def get_position_active_run_until(position: str) -> dict[str, Any]:
    try:
        host_payload = await asyncio.to_thread(
            _request_position_active_run, "GET", position, "run-until", timeout=20.0
        )
    except HostAgentRequestError as exc:
        if exc.status_code == 404:
            raise KeyError(position) from exc
        raise ValueError(_safe_host_error_detail(exc, "Could not read run-until criteria from MinKNOW")) from exc
    state = _sanitize_run_until_state(host_payload) or {
        "stop_criteria": {},
        "pause_criteria": {},
        "progress": {},
        "eta_seconds": None,
    }
    return {"position": position, **state, "fake_or_demo_devices": False}


async def update_position_active_run_until(position: str, payload: dict[str, Any]) -> dict[str, Any]:
    if not isinstance(payload, dict) or set(payload) - {"stop_criteria", "pause_criteria"}:
        raise ValueError("run-until update accepts only stop_criteria and pause_criteria")
    body: dict[str, Any] = {}
    for section in ("stop_criteria", "pause_criteria"):
        if section in payload and payload[section] is not None:
            body[section] = _validate_run_until_criteria(payload[section], section=section)
    if not body:
        raise ValueError("Provide stop_criteria and/or pause_criteria (use {} to clear)")
    try:
        host_payload = await asyncio.to_thread(
            _request_position_active_run, "POST", position, "run-until", body, timeout=20.0
        )
    except HostAgentRequestError as exc:
        if exc.status_code == 404:
            raise KeyError(position) from exc
        raise ValueError(_safe_host_error_detail(exc, "MinKNOW refused run-until criteria update")) from exc
    state = _sanitize_run_until_state(host_payload) or {
        "stop_criteria": body.get("stop_criteria", {}),
        "pause_criteria": body.get("pause_criteria", {}),
        "progress": {},
        "eta_seconds": None,
    }
    return {"position": position, **state, "fake_or_demo_devices": False}


async def adopt_minknow_run(position: str, payload: dict[str, Any]) -> dict[str, Any]:
    """Bind an externally started MinKNOW protocol run to a durable BMS OntInstrumentRun row."""
    if not isinstance(payload, dict) or set(payload) - {"minknow_run_id", "experiment_group", "sample_id"}:
        raise ValueError("adopt-run accepts only minknow_run_id, experiment_group, and sample_id")
    minknow_run_id = str(payload.get("minknow_run_id") or "").strip()
    if not minknow_run_id or not _SAFE_RUN_ID_RE.fullmatch(minknow_run_id):
        raise ValueError("valid minknow_run_id is required")
    sample_id = _bounded_metadata(payload, "sample_id")
    experiment_group = _bounded_metadata(payload, "experiment_group")

    async with async_session() as session:
        existing = (
            await session.execute(
                select(OntInstrumentRun).where(OntInstrumentRun.minknow_run_id == minknow_run_id)
            )
        ).scalar_one_or_none()
        if existing is not None:
            if existing.position_id != position:
                raise KeyError(minknow_run_id)
            existing_id = existing.id
            return await reconcile_instrument_run(existing_id)

    # Verify the run exists on MinKNOW and resolve server-side metadata & output roots.
    quoted_pos = urllib.parse.quote(str(position), safe="")
    quoted_run = urllib.parse.quote(minknow_run_id, safe="")
    run_meta: dict[str, Any] = {}
    try:
        pos_runs = await asyncio.to_thread(
            request_host_agent, "GET", f"/ont/positions/{quoted_pos}/runs", timeout=20.0
        )
        if isinstance(pos_runs, dict) and isinstance(pos_runs.get("runs"), list):
            for candidate in pos_runs["runs"]:
                if isinstance(candidate, dict) and str(candidate.get("minknow_run_id") or candidate.get("run_id") or "").strip() == minknow_run_id:
                    run_meta = candidate
                    break
    except HostAgentRequestError as exc:
        if exc.status_code == 404:
            raise KeyError(position) from exc
        logger.debug("Position run list lookup failed during adopt for %s: HTTP %s", position, exc.status_code)
    except Exception as exc:  # noqa: BLE001
        logger.debug("Position run list lookup unavailable during adopt for %s: %s", position, exc)

    observed: dict[str, Any] = {}
    try:
        obs_payload = await asyncio.to_thread(request_host_agent, "GET", f"/ont/runs/{quoted_run}", timeout=20.0)
        if isinstance(obs_payload, dict):
            observed = obs_payload
    except Exception:  # noqa: BLE001
        observed = {}

    observed_found = (
        bool(observed)
        and (
            observed.get("found") is True
            or (
                "found" not in observed
                and str(observed.get("status") or "").strip().lower() not in {"", "unknown"}
            )
        )
    )
    observed_position = _safe_short_str(observed.get("position"), max_len=64) if observed_found else None
    if observed_found and observed_position is not None and observed_position != position:
        raise KeyError(minknow_run_id)
    if not run_meta and (not observed_found or observed_position != position):
        raise KeyError(minknow_run_id)

    output_directories: dict[str, str] = {}
    if isinstance(observed.get("output_directories"), dict):
        for key in ("output", "reads"):
            path = _lexical_absolute_path(observed["output_directories"].get(key))
            if path is not None:
                output_directories[key] = str(path)
    if not output_directories and observed.get("output_path"):
        path = _lexical_absolute_path(observed.get("output_path"))
        if path is not None:
            output_directories["output"] = str(path)
    if not output_directories:
        try:
            opts = await asyncio.to_thread(_call_get_position_protocol_options, position, None)
            if isinstance(opts, dict) and isinstance(opts.get("output_directories"), dict):
                for key in ("output", "reads"):
                    path = _lexical_absolute_path(opts["output_directories"].get(key))
                    if path is not None:
                        output_directories[key] = str(path)
        except Exception as exc:  # noqa: BLE001
            logger.debug("Fallback output_directories lookup failed during adopt for %s: %s", position, exc)

    effective_sample = sample_id or _safe_short_str(run_meta.get("sample_id"), max_len=255)
    effective_group = experiment_group or _safe_short_str(run_meta.get("experiment_group"), max_len=255)
    detected_kit = _safe_short_str(run_meta.get("kit"), max_len=64)
    if not detected_kit and isinstance(run_meta.get("protocol_id"), str):
        for part in str(run_meta["protocol_id"]).split(":"):
            if _KIT_RE.fullmatch(part.strip()):
                detected_kit = part.strip()
                break

    run_id = _new_run_id()
    now = _utc_now()
    async with async_session() as session:
        record = OntInstrumentRun(
            id=run_id,
            position_id=position,
            minknow_run_id=minknow_run_id,
            state="unknown",
            observed_at=now,
            observed_generation=1,
            sample_id=effective_sample,
            experiment_group=effective_group,
            kit=detected_kit,
            output_directories=output_directories,
            output_files={"fastq": [], "pod5": [], "bam": []},
            handoff_ready=False,
            last_minknow_payload={"source": "run_adopted"},
        )
        event = OntInstrumentRunEvent(
            id=_new_event_id(),
            run_id=run_id,
            event_type="run_adopted",
            state="unknown",
            observed_at=now,
            observed_generation=1,
            minknow_payload={"source": "run_adopted"},
            output_files={"fastq": [], "pod5": [], "bam": []},
        )
        session.add_all((record, event))
        try:
            await session.commit()
        except IntegrityError:
            await session.rollback()
            existing = (
                await session.execute(
                    select(OntInstrumentRun).where(OntInstrumentRun.minknow_run_id == minknow_run_id)
                )
            ).scalar_one_or_none()
            if existing is None:
                raise
            run_id = existing.id
    return await reconcile_instrument_run(run_id)


def get_notifications() -> dict[str, Any]:
    """Fetch MinKNOW notifications and user messages via the host agent."""
    host_payload = request_host_agent("GET", "/ont/notifications", timeout=15.0)
    if not isinstance(host_payload, dict):
        raise RuntimeError("host-agent returned non-object notifications payload")
    items: list[dict[str, Any]] = []
    for raw in (host_payload.get("notifications") or [])[:200]:
        if not isinstance(raw, dict):
            continue
        nid = _safe_short_str(raw.get("id"), max_len=128)
        if not nid:
            continue
        source = str(raw.get("source") or "notification").strip().lower()
        if source not in {"notification", "user_message"}:
            source = "notification"
        items.append(
            {
                "id": nid,
                "severity": _safe_enum(raw.get("severity")) or "info",
                "code": _safe_short_str(raw.get("code"), max_len=64),
                "message": _safe_text(raw.get("message"), max_len=500) or "",
                "created_at": _safe_int(raw.get("created_at")),
                "read": raw.get("read") is True,
                "position": _safe_short_str(raw.get("position"), max_len=64),
                "source": source,
            }
        )
    return {"notifications": items, "fake_or_demo_devices": False}


def mark_notifications_read(ids: list[str]) -> dict[str, Any]:
    """Mark MinKNOW notifications as read."""
    if not isinstance(ids, list) or not ids or len(ids) > 200:
        raise ValueError("ids must be a non-empty list of up to 200 notification IDs")
    cleaned: list[str] = []
    for item in ids:
        nid = _safe_short_str(item, max_len=128)
        if not nid:
            raise ValueError("ids contains an invalid notification ID")
        if nid not in cleaned:
            cleaned.append(nid)
    host_payload = request_host_agent("POST", "/ont/notifications/mark-read", {"ids": cleaned}, timeout=15.0)
    if not isinstance(host_payload, dict):
        raise RuntimeError("host-agent returned non-object mark-read payload")
    marked_ids_raw = host_payload.get("marked_ids")
    skipped_ids_raw = host_payload.get("skipped_ids")
    marked_ids = [
        nid
        for nid in (_safe_short_str(item, max_len=128) for item in (marked_ids_raw if isinstance(marked_ids_raw, list) else []))
        if nid
    ]
    skipped_ids = [
        nid
        for nid in (_safe_short_str(item, max_len=128) for item in (skipped_ids_raw if isinstance(skipped_ids_raw, list) else []))
        if nid
    ]
    marked = _safe_int(host_payload.get("marked"))
    if marked is None:
        if isinstance(marked_ids_raw, list):
            marked = len(marked_ids)
        else:
            marked = len(cleaned) if host_payload.get("updated") is not False else 0
    return {
        "marked": marked,
        "marked_ids": marked_ids,
        "skipped_ids": skipped_ids,
        "detail": _sanitize_label(host_payload.get("detail"), "Notifications marked as read."),
        "fake_or_demo_devices": False,
    }


async def get_instrument_run(run_id: str) -> dict[str, Any] | None:
    async with async_session() as session:
        record = await session.get(OntInstrumentRun, run_id)
        return await _run_response(session, record) if record else None


async def list_instrument_runs(
    *,
    limit: int = 100,
    offset: int = 0,
    experiment_group: str | None = None,
) -> list[dict[str, Any]]:
    """List only persisted safe run summaries; never contact MinKNOW.

    ``experiment_group`` (the exact Project id) is applied before paging so a
    Project's older runs are never hidden behind other Projects' newer runs.
    """
    if isinstance(limit, bool) or not isinstance(limit, int) or not 1 <= limit <= 500:
        raise ValueError("ONT run list limit must be between 1 and 500")
    if isinstance(offset, bool) or not isinstance(offset, int) or offset < 0:
        raise ValueError("ONT run list offset must be a non-negative integer")
    statement = select(OntInstrumentRun)
    if experiment_group is not None:
        statement = statement.where(OntInstrumentRun.experiment_group == experiment_group)
    async with async_session() as session:
        records = list(
            (
                await session.execute(
                    statement
                    .order_by(
                        OntInstrumentRun.created_at.desc(),
                        OntInstrumentRun.id.desc(),
                    )
                    .offset(offset)
                    .limit(limit)
                )
            ).scalars()
        )
        return [await _run_summary_response(session, record) for record in records]


async def get_instrument_run_generation(
    run_id: str,
    observed_generation: int,
) -> dict[str, Any] | None:
    """Resolve one exact persisted observation generation without a live probe."""
    if (
        isinstance(observed_generation, bool)
        or not isinstance(observed_generation, int)
        or observed_generation < 1
    ):
        raise ValueError("observed_generation must be a positive integer")
    async with async_session() as session:
        record = await session.get(OntInstrumentRun, run_id)
        if record is None:
            return None
        event = (
            await session.execute(
                select(OntInstrumentRunEvent).where(
                    OntInstrumentRunEvent.run_id == record.id,
                    OntInstrumentRunEvent.observed_generation == observed_generation,
                )
            )
        ).scalar_one_or_none()
        if event is None:
            return None
        return {
            "run_id": record.id,
            "event_id": event.id,
            "event_type": event.event_type,
            "position_id": record.position_id,
            "status": event.state,
            "observed_at": _json_datetime(event.observed_at),
            "observed_generation": event.observed_generation,
            "created_at": _json_datetime(record.created_at),
            "sample_id": record.sample_id,
            "experiment_group": record.experiment_group,
            "output_counts": _output_summary(event.output_files),
            "terminal_manifest_sha256": _terminal_manifest_digest_for_generation(
                record, event.observed_generation
            ),
            "reopen_destination": {
                "surface": "ont-instrument-run-generation",
                "params": {
                    "run_id": record.id,
                    "observed_generation": event.observed_generation,
                },
            },
        }


def _bounded_host_snapshot(
    record: OntInstrumentRun | None,
    payload: dict[str, Any],
    *,
    minknow_run_id: str | None = None,
    approved_roots: tuple[Path, ...] | None = None,
) -> tuple[str, dict[str, list[str]], dict[str, Any]]:
    """Normalize the host-agent's one-run observation before it reaches the ledger."""
    expected_minknow_id = minknow_run_id if minknow_run_id is not None else (record.minknow_run_id if record is not None else "")
    resolved_roots = approved_roots if approved_roots is not None else (_approved_output_roots(record) if record is not None else ())
    host_run_id = str(payload.get("minknow_run_id") or payload.get("run_id") or "").strip()
    if host_run_id and host_run_id != expected_minknow_id:
        raise ValueError("host-agent run snapshot does not match the durable MinKNOW run binding")
    state = _normalized_state(payload.get("status") or payload.get("state"), fallback="unknown")
    acquisition_id = str(payload.get("acquisition_id") or "").strip() or None
    output_files = _existing_output_files(
        payload.get("output_files"),
        approved_roots=resolved_roots,
    )
    snapshot = {
        "schema": "bms.ont.host-run-snapshot.v2",
        "state": state,
        "acquisition_id": acquisition_id,
        "output_files": output_files,
        "pod5_identities": live_pod5_identity_snapshot(output_files["pod5"]),
    }
    return state, output_files, {**snapshot, "observation_digest": _canonical_digest(snapshot)}


def _event_type_for_observed_state(state: str) -> str:
    return {
        "running": "active_observed",
        "paused": "paused_observed",
        "completed": "completed_observed",
        "failed": "failed_observed",
        "stopped": "stopped_observed",
    }.get(state, f"{state}_observed")


async def reconcile_instrument_run(run_id: str) -> dict[str, Any]:
    """Update one run from MinKNOW's current status. Identical status is a no-op."""
    async with async_session() as session:
        record = await _load_run(session, run_id)
        if not record.minknow_run_id:
            if record.state not in {"starting", "unknown"}:
                return await _run_response(session, record)
            try:
                receipt = await asyncio.to_thread(
                    request_host_agent, "GET",
                    f"/ont/positions/{record.position_id}/start-requests/{record.id}",
                )
            except Exception as exc:  # noqa: BLE001 - a missing response never authorizes another start
                logger.debug("Start receipt lookup unavailable for run %s: %s", run_id, exc)
                return await _run_response(session, record)
            if (not isinstance(receipt, dict) or receipt.get("start_request_id") != record.id
                    or receipt.get("position") != record.position_id):
                return await _run_response(session, record)
            if receipt.get("start_outcome") == "rejected":
                await _append_observation(session, record, event_type="start_failed", state="failed",
                                          minknow_payload={"source": "host_start_receipt"})
                await session.commit()
                return await _run_response(session, record)
            recovered_id = str(receipt.get("minknow_run_id") or "").strip()
            if receipt.get("start_outcome") != "accepted" or not recovered_id:
                return await _run_response(session, record)
            record.minknow_run_id = recovered_id
            await _append_observation(session, record, event_type="start_accepted", state="starting",
                                      minknow_payload={"source": "host_start_receipt"})
            await session.commit()
        try:
            host_payload = await asyncio.to_thread(request_host_agent, "GET", f"/ont/runs/{record.minknow_run_id}")
        except Exception:  # noqa: BLE001 - terminal state must survive host loss
            if record.state in TERMINAL_RUN_STATES:
                return await _run_response(session, record)
            host_payload = {"status": "unknown", "output_files": {"fastq": [], "pod5": [], "bam": []}}
        if not isinstance(host_payload, dict):
            if record.state in TERMINAL_RUN_STATES:
                return await _run_response(session, record)
            host_payload = {"status": "unknown", "output_files": {"fastq": [], "pod5": [], "bam": []}}
        try:
            state, output_files, bounded_snapshot = await asyncio.to_thread(
                _bounded_host_snapshot,
                None,
                host_payload,
                minknow_run_id=record.minknow_run_id,
                approved_roots=_approved_output_roots(record),
            )
        except Exception:  # noqa: BLE001 - terminal host diagnostics must not escape or mutate state
            if record.state in TERMINAL_RUN_STATES:
                return await _run_response(session, record)
            raise ValueError("host-agent returned an invalid run status") from None
        # A hash-bound terminal manifest is immutable evidence. An unmanifested
        # terminal projection may be corrected only by positive live-running
        # evidence; the prior event remains append-only audit history.
        if record.state in TERMINAL_RUN_STATES:
            if (
                state == "running"
                and record.terminal_artifact_manifest is None
                and record.terminal_artifact_manifest_sha256 is None
            ):
                await _append_observation(
                    session,
                    record,
                    event_type="terminal_state_corrected",
                    state=state,
                    minknow_payload=bounded_snapshot,
                    output_files=output_files,
                    allow_unmanifested_terminal_correction=True,
                )
                await session.commit()
            return await _run_response(session, record)
        previous = record.last_minknow_payload if isinstance(record.last_minknow_payload, dict) else {}
        if previous.get("observation_digest") == bounded_snapshot["observation_digest"]:
            if state == "running" and live_conversion_enabled():
                stable_paths = stable_live_pod5_paths(
                    previous.get("pod5_identities"),
                    bounded_snapshot.get("pod5_identities"),
                )
                if stable_paths:
                    await register_live_pod5_chunks(
                        session,
                        run_id=record.id,
                        observed_generation=record.observed_generation,
                        stable_paths=stable_paths,
                        identity_snapshot=bounded_snapshot["pod5_identities"],
                    )
                    await session.commit()
            return await _run_response(session, record)
        await _append_observation(
            session,
            record,
            event_type=_event_type_for_observed_state(state),
            state=state,
            minknow_payload=bounded_snapshot,
            output_files=output_files,
        )
        should_auto_handoff = False
        if state in TERMINAL_RUN_STATES and record.terminal_artifact_manifest_sha256:
            try:
                await register_native_pod5_generation(
                    session,
                    run_id=record.id,
                    observed_generation=record.observed_generation,
                )
            except ValueError as exc:
                manifest_arts = (record.terminal_artifact_manifest or {}).get("artifacts", [])
                has_large_pod5 = any(
                    isinstance(a, dict) and a.get("kind") == "pod5" and int(a.get("bytes", 0) or 0) > MAX_INLINE_SHA256_BYTES
                    for a in manifest_arts
                )
                if has_large_pod5:
                    logger.warning("Skipping inline raw-signal POD5 hash seal for large POD5 run %s: %s", record.id, exc)
                else:
                    raise
            if state in {"completed", "stopped"}:
                ah_events = await _events_for_run(session, record.id)
                ah_state = _run_auto_handoff_state(ah_events, record)
                if ah_state is not None and ah_state.get("enabled") is True and ah_state.get("status") == "armed":
                    should_auto_handoff = True
        await session.commit()
        if should_auto_handoff:
            await _execute_auto_handoff_preparation(record.id)
            async with async_session() as refreshed_session:
                refreshed_record = await _load_run(refreshed_session, record.id)
                return await _run_response(refreshed_session, refreshed_record)
        return await _run_response(session, record)


async def configure_run_auto_handoff(run_id: str, payload: dict[str, Any]) -> dict[str, Any]:
    """Configure or toggle optional post-run auto-handoff on a BMS-managed run."""
    config = _auto_handoff_choice(payload)
    if config is None:
        raise ValueError("auto_handoff configuration is required")
    async with async_session() as session:
        record = await _load_run(session, run_id)
        existing_payload = dict(record.last_minknow_payload) if isinstance(record.last_minknow_payload, dict) else {}
        existing_payload["auto_handoff_config"] = config
        if not config["enabled"]:
            existing_payload.pop("auto_handoff_result", None)
        record.last_minknow_payload = existing_payload
        await session.commit()
        return await _run_response(session, record)


async def _execute_auto_handoff_preparation(run_id: str) -> None:
    """Prepare post-run auto-handoff once a run reaches a terminal state with verified outputs."""
    async with async_session() as session:
        record = await _load_run(session, run_id)
        events = await _events_for_run(session, run_id)
        ah = _run_auto_handoff_state(events, record)
    if ah is None or ah.get("enabled") is not True or ah.get("status") != "armed":
        return
    mode = str(ah.get("mode") or "plasmid_qc")
    result_record: dict[str, Any]
    try:
        if mode == "barcode_basecall":
            handoff = await build_barcode_basecall_handoff(run_id)
            result_record = {
                "status": "ready",
                "handoff_summary": {
                    "mode": "barcode_basecall",
                    "barcode_kit": handoff.get("barcode_kit"),
                    "barcode_kits": handoff.get("barcode_kits") or [],
                    "has_sample_sheet": bool(handoff.get("sample_sheet")),
                    "pod5_bucket": "pod5_pass" if handoff.get("pod5_pass_dir") else "pod5_root",
                },
                "error": None,
            }
        else:
            seq_id = ah.get("reference_molbio_sequence_id")
            if seq_id:
                staged_ref, ref_meta = await resolve_molbio_reference_fasta(
                    str(seq_id),
                    ah.get("reference_molbio_revision_id"),
                    label="auto-handoff reference",
                )
                handoff = await build_plasmid_qc_handoff(
                    run_id,
                    {
                        "reference_fasta": staged_ref,
                        **({"barcode": ah["barcode"]} if ah.get("barcode") else {}),
                    },
                )
                result_record = {
                    "status": "ready",
                    "handoff_summary": {
                        "mode": "plasmid_qc",
                        "fastq_file_count": handoff.get("fastq_file_count", 1),
                        "reference_name": ref_meta.get("name"),
                        "reference_molbio_sequence_id": ref_meta.get("sequence_id"),
                    },
                    "error": None,
                }
            else:
                result_record = {
                    "status": "ready",
                    "handoff_summary": {
                        "mode": "plasmid_qc",
                        "awaiting_reference_selection": True,
                    },
                    "error": None,
                }
    except Exception as exc:  # noqa: BLE001 - auto-handoff failure must never break run reconciliation
        result_record = {
            "status": "failed",
            "handoff_summary": None,
            "error": _safe_text(str(exc), max_len=240) or "Auto-handoff preparation failed",
        }
    async with async_session() as session:
        record = await _load_run(session, run_id)
        existing_payload = dict(record.last_minknow_payload) if isinstance(record.last_minknow_payload, dict) else {}
        existing_payload["auto_handoff_result"] = result_record
        record.last_minknow_payload = existing_payload
        await session.commit()


def _sanitize_output_browser_response(raw: Any, *, run_id: str | None = None, position: str | None = None) -> dict[str, Any]:
    payload = raw if isinstance(raw, dict) else {}
    dirs: list[dict[str, Any]] = []
    for item in (payload.get("directories") or [])[:500]:
        if not isinstance(item, dict):
            continue
        name = _safe_short_str(item.get("name"), max_len=255)
        sub = _safe_short_str(item.get("subpath"), max_len=512)
        if not name or not sub:
            continue
        dirs.append({
            "name": name,
            "subpath": sub,
            "directory_count": _safe_int(item.get("directory_count")) or 0,
            "file_count": _safe_int(item.get("file_count")) or 0,
        })
    files: list[dict[str, Any]] = []
    for item in (payload.get("files") or [])[:1000]:
        if not isinstance(item, dict):
            continue
        name = _safe_short_str(item.get("name"), max_len=255)
        sub = _safe_short_str(item.get("subpath"), max_len=512)
        if not name or not sub:
            continue
        files.append({
            "name": name,
            "subpath": sub,
            "kind": _safe_enum(item.get("kind")) or "other",
            "bytes": _safe_int(item.get("bytes")) or 0,
            "mtime_epoch": _safe_float(item.get("mtime_epoch")),
        })
    cur = payload.get("current_subpath")
    parent = payload.get("parent_subpath")
    return {
        "run_id": run_id,
        "position": _safe_short_str(payload.get("position") or position, max_len=64),
        "available": payload.get("available") is True,
        "current_subpath": str(cur) if isinstance(cur, str) and ".." not in cur and not cur.startswith("/") else "",
        "parent_subpath": str(parent) if isinstance(parent, str) and ".." not in parent and not parent.startswith("/") else None,
        "directories": dirs,
        "files": files,
        "total_entries": _safe_int(payload.get("total_entries")) or (len(dirs) + len(files)),
        "truncated": payload.get("truncated") is True,
        "fake_or_demo_devices": False,
    }


async def browse_instrument_run_output_files(
    run_id: str,
    *,
    subpath: str | None = None,
    limit: int = 200,
) -> dict[str, Any]:
    """Browse files inside one BMS-managed run's MinKNOW output directory."""
    async with async_session() as session:
        record = await _load_run(session, run_id)
        minknow_run_id = record.minknow_run_id
        pos = record.position_id
    if not minknow_run_id:
        return _sanitize_output_browser_response({"available": False}, run_id=run_id, position=pos)
    quoted = urllib.parse.quote(str(minknow_run_id), safe="")
    params: dict[str, Any] = {"limit": max(1, min(1000, int(limit or 200)))}
    if subpath:
        params["subpath"] = subpath
    query = urllib.parse.urlencode(params)
    host_payload = await asyncio.to_thread(
        request_host_agent, "GET", f"/ont/runs/{quoted}/output-files?{query}", timeout=20.0
    )
    return _sanitize_output_browser_response(host_payload, run_id=run_id, position=pos)


def _validate_position_name(position: str) -> str:
    cleaned = str(position or "").strip()
    if not cleaned or not _SAFE_IDENT_RE.fullmatch(cleaned):
        raise ValueError("invalid ONT position name")
    return cleaned


async def browse_position_active_run_output_files(
    position: str,
    *,
    subpath: str | None = None,
    limit: int = 200,
) -> dict[str, Any]:
    """Browse files inside the active MinKNOW run's output directory on one position."""
    pos = _validate_position_name(position)
    quoted = urllib.parse.quote(pos, safe="")
    params: dict[str, Any] = {"limit": max(1, min(1000, int(limit or 200)))}
    if subpath:
        params["subpath"] = subpath
    query = urllib.parse.urlencode(params)
    host_payload = await asyncio.to_thread(
        request_host_agent, "GET", f"/ont/positions/{quoted}/active-run/output-files?{query}", timeout=20.0
    )
    return _sanitize_output_browser_response(host_payload, position=pos)


def manage_simulated_flow_cell(position: str, payload: dict[str, Any]) -> dict[str, Any]:
    """Attach or detach a flow cell on a simulated MinKNOW position via DebugService."""
    pos = _validate_position_name(position)
    quoted = urllib.parse.quote(pos, safe="")
    host_payload = request_host_agent(
        "POST", f"/ont/positions/{quoted}/simulated-flow-cell", payload, timeout=20.0
    )
    raw = host_payload if isinstance(host_payload, dict) else {}
    fc_raw = raw.get("flow_cell") if isinstance(raw.get("flow_cell"), dict) else {}
    return {
        "position": pos,
        "action": _safe_enum(raw.get("action")) or str(payload.get("action") or ""),
        "connected": raw.get("connected") is True,
        "flow_cell": {
            "present": fc_raw.get("present") is True,
            "flow_cell_id": _safe_short_str(fc_raw.get("flow_cell_id"), max_len=64),
            "product_code": _safe_short_str(fc_raw.get("product_code"), max_len=64),
            "asic_id_str": _safe_short_str(fc_raw.get("asic_id_str"), max_len=64),
            "use_count": _safe_int(fc_raw.get("use_count")),
        },
        "fake_or_demo_devices": False,
    }


def get_basecaller_introspection() -> dict[str, Any]:
    """Return sanitized live MinKNOW/Dorado basecaller server introspection."""
    raw = request_host_agent("GET", "/ont/basecaller", timeout=20.0)
    payload = raw if isinstance(raw, dict) else {}
    hw_raw = payload.get("hardware")
    hw = None
    if isinstance(hw_raw, dict):
        hw = {
            "is_gpu": hw_raw.get("is_gpu") is True,
            "gpus": [_safe_short_str(g, max_len=128) for g in (hw_raw.get("gpus") or []) if _safe_short_str(g, max_len=128)][:16],
        }
    active_runs = []
    for item in (payload.get("active_runs") or [])[:64]:
        if isinstance(item, dict) and _safe_short_str(item.get("id"), max_len=128):
            active_runs.append({
                "id": _safe_short_str(item.get("id"), max_len=128),
                "state": _safe_enum(item.get("state")) or "unknown",
                "progress": _safe_float(item.get("progress")),
            })
    pp_protos = []
    for item in (payload.get("post_processing_protocols") or [])[:64]:
        if isinstance(item, dict) and _safe_short_str(item.get("identifier"), max_len=160):
            pp_protos.append({
                "identifier": _safe_short_str(item.get("identifier"), max_len=160),
                "name": _safe_short_str(item.get("name"), max_len=160) or _safe_short_str(item.get("identifier"), max_len=160),
            })
    return {
        "available": payload.get("available") is True,
        "api_port": _safe_int(payload.get("api_port")),
        "guppy_port": _safe_int(payload.get("guppy_port")),
        "basecaller_version": _safe_short_str(payload.get("basecaller_version"), max_len=64),
        "basecalling_availability": _safe_enum(payload.get("basecalling_availability")),
        "hardware": hw,
        "adaptive_sampling_recommended": payload.get("adaptive_sampling_recommended") if isinstance(payload.get("adaptive_sampling_recommended"), bool) else None,
        "configs_count": _safe_int(payload.get("configs_count")) or 0,
        "server_state": payload.get("server_state") if isinstance(payload.get("server_state"), (dict, str)) else None,
        "client_states": payload.get("client_states")[:16] if isinstance(payload.get("client_states"), list) else [],
        "active_runs": active_runs,
        "post_processing_protocols": pp_protos,
        "fake_or_demo_devices": False,
    }


def get_analysis_workflows_introspection() -> dict[str, Any]:
    """Return sanitized MinKNOW AnalysisWorkflowsService proxy introspection."""
    raw = request_host_agent("GET", "/ont/analysis-workflows", timeout=20.0)
    payload = raw if isinstance(raw, dict) else {}
    wfs = []
    for item in (payload.get("workflows") or [])[:128]:
        if not isinstance(item, dict):
            continue
        wf_id = _safe_short_str(item.get("id"), max_len=160)
        if not wf_id:
            continue
        wfs.append({
            "id": wf_id,
            "name": _safe_short_str(item.get("name"), max_len=160) or wf_id,
            "version": _safe_short_str(item.get("version"), max_len=64),
            "description": _safe_text(item.get("description"), max_len=280),
        })
    return {
        "available": payload.get("available") is True,
        "status_code": _safe_int(payload.get("status_code")),
        "workflows": wfs,
        "detail": _safe_text(payload.get("detail"), max_len=240),
        "fake_or_demo_devices": False,
    }


def get_position_calibration(position: str) -> dict[str, Any]:
    """Return sanitized ADC-to-pA calibration summary for one MinKNOW position."""
    pos = _validate_position_name(position)
    quoted = urllib.parse.quote(pos, safe="")
    raw = request_host_agent("GET", f"/ont/positions/{quoted}/calibration", timeout=20.0)
    payload = raw if isinstance(raw, dict) else {}

    def _clean_summary(val: Any) -> dict[str, float] | None:
        if not isinstance(val, dict):
            return None
        lo = _safe_float(val.get("min"))
        med = _safe_float(val.get("median"))
        hi = _safe_float(val.get("max"))
        if lo is None or med is None or hi is None:
            return None
        return {"min": lo, "median": med, "max": hi}

    return {
        "position": pos,
        "has_calibration": payload.get("has_calibration") is True,
        "digitisation": _safe_int(payload.get("digitisation")),
        "channel_count": _safe_int(payload.get("channel_count")),
        "offset_summary": _clean_summary(payload.get("offset_summary")),
        "pa_range_summary": _clean_summary(payload.get("pa_range_summary")),
        "fake_or_demo_devices": False,
    }


def _write_all(file_fd: int, content: bytes) -> None:
    view = memoryview(content)
    while view:
        written = os.write(file_fd, view)
        if written <= 0:
            raise OSError("short write while snapshotting ONT artifact")
        view = view[written:]


def _snapshot_suffix(source_path: Path) -> str:
    lowered = source_path.name.lower()
    if lowered.endswith((".fastq.gz", ".fq.gz")):
        return ".fastq.gz"
    return ".fastq"


def _open_or_create_private_directory(parent_fd: int, component: str) -> int:
    try:
        os.mkdir(component, mode=0o700, dir_fd=parent_fd)
    except FileExistsError:
        pass
    child_fd = os.open(
        component,
        os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC,
        dir_fd=parent_fd,
    )
    os.fchmod(child_fd, 0o700)
    return child_fd


def _snapshot_one_fastq(
    *,
    run_id: str,
    observed_generation: int,
    approved_roots: tuple[Path, ...],
    artifact: dict[str, Any],
    directory_components: tuple[str, ...] | None = None,
    filename_prefix: str = "launch",
) -> tuple[Path, str, int]:
    """Copy, authenticate, and atomically publish one unique immutable launch snapshot."""
    expected_sha256 = str(artifact.get("sha256") or "")
    expected_bytes = artifact.get("bytes")
    if (
        not _is_sha256(expected_sha256)
        or isinstance(expected_bytes, bool)
        or not isinstance(expected_bytes, int)
        or expected_bytes < 0
    ):
        raise ValueError("instrument run FASTQ artifact authority is invalid")

    source_fd, source_path = _open_approved_regular_file(artifact.get("path"), approved_roots)
    base_root = _lexical_absolute_path(get_inputs_dir())
    if base_root is None:
        os.close(source_fd)
        raise ValueError("server-owned ONT launch snapshot root is unavailable")

    run_component = hashlib.sha256(run_id.encode("utf-8")).hexdigest()
    resolved_components = directory_components or (
        "ont_instrument_launch_snapshots",
        run_component,
        str(observed_generation),
        expected_sha256,
    )
    base_fd = -1
    destination_fd = -1
    temp_name: str | None = None
    final_name: str | None = None
    final_linked = False
    directory_path = base_root.joinpath(*resolved_components)
    try:
        pre_st = os.fstat(source_fd)
        pre_stat_fp = _stat_fingerprint("fastq", pre_st)
        use_stat_authority = expected_bytes > MAX_INLINE_SHA256_BYTES and pre_stat_fp == expected_sha256
        base_fd = _open_absolute_directory_nofollow(base_root)
        destination_fd = base_fd
        for component in resolved_components:
            child_fd = _open_or_create_private_directory(destination_fd, component)
            if destination_fd != base_fd:
                os.close(destination_fd)
            destination_fd = child_fd

        unique_id = uuid4().hex
        temp_name = f".{filename_prefix}-{unique_id}.partial"
        final_name = f"{filename_prefix}-{unique_id}{_snapshot_suffix(source_path)}"
        snapshot_fd = os.open(
            temp_name,
            os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW | os.O_CLOEXEC,
            0o600,
            dir_fd=destination_fd,
        )
        digest = hashlib.sha256()
        copied_bytes = 0
        try:
            while chunk := os.read(source_fd, 1024 * 1024):
                _write_all(snapshot_fd, chunk)
                digest.update(chunk)
                copied_bytes += len(chunk)
            os.fsync(snapshot_fd)
            copied_sha256 = digest.hexdigest()
            if use_stat_authority:
                post_st = os.fstat(source_fd)
                if (
                    copied_bytes != expected_bytes
                    or _stat_fingerprint("fastq", post_st) != expected_sha256
                ):
                    raise ValueError("instrument run FASTQ artifact is unavailable or digest-mismatched")
            elif copied_bytes != expected_bytes or copied_sha256 != expected_sha256:
                raise ValueError("instrument run FASTQ artifact is unavailable or digest-mismatched")
            os.fchmod(snapshot_fd, 0o400)
            os.fsync(snapshot_fd)
        finally:
            os.close(snapshot_fd)

        os.link(
            temp_name,
            final_name,
            src_dir_fd=destination_fd,
            dst_dir_fd=destination_fd,
            follow_symlinks=False,
        )
        final_linked = True
        os.unlink(temp_name, dir_fd=destination_fd)
        temp_name = None
        os.fsync(destination_fd)
        return directory_path / final_name, copied_sha256, copied_bytes
    except (AttributeError, NotImplementedError, OSError, ValueError) as exc:
        if destination_fd >= 0:
            if temp_name is not None:
                try:
                    os.unlink(temp_name, dir_fd=destination_fd)
                except FileNotFoundError:
                    pass
            if final_linked and final_name is not None:
                try:
                    os.unlink(final_name, dir_fd=destination_fd)
                    os.fsync(destination_fd)
                except FileNotFoundError:
                    pass
        if isinstance(exc, ValueError):
            raise
        raise ValueError("instrument run FASTQ artifact is unavailable or digest-mismatched") from exc
    finally:
        os.close(source_fd)
        if destination_fd >= 0 and destination_fd != base_fd:
            os.close(destination_fd)
        if base_fd >= 0:
            os.close(base_fd)


def _snapshot_selected_fastq(
    record: OntInstrumentRun,
    artifact: dict[str, Any],
) -> tuple[Path, str, int]:
    return _snapshot_one_fastq(
        run_id=record.id,
        observed_generation=record.observed_generation,
        approved_roots=_approved_output_roots(record),
        artifact=artifact,
    )


def _snapshot_selected_fastqs(
    *,
    run_id: str,
    observed_generation: int,
    approved_roots: tuple[Path, ...],
    artifacts: list[dict[str, Any]],
) -> tuple[Path, list[Path], str, int]:
    """Snapshot all ordered pass FASTQ artifacts; publish a combined snapshot when >1 chunk exists."""
    if len(artifacts) == 1:
        single_path, sha, nbytes = _snapshot_one_fastq(
            run_id=run_id,
            observed_generation=observed_generation,
            approved_roots=approved_roots,
            artifact=artifacts[0],
        )
        return single_path, [single_path], sha, nbytes

    batch_digest = hashlib.sha256(
        json.dumps([str(a.get("sha256") or "") for a in artifacts]).encode("utf-8")
    ).hexdigest()
    run_component = hashlib.sha256(run_id.encode("utf-8")).hexdigest()
    shared_components = (
        "ont_instrument_launch_snapshots",
        run_component,
        str(observed_generation),
        batch_digest,
    )
    chunk_paths: list[Path] = []
    for idx, artifact in enumerate(artifacts):
        snap_path, _sha, _nbytes = _snapshot_one_fastq(
            run_id=run_id,
            observed_generation=observed_generation,
            approved_roots=approved_roots,
            artifact=artifact,
            directory_components=shared_components,
            filename_prefix=f"chunk-{idx:04d}",
        )
        chunk_paths.append(snap_path)

    all_gz = all(p.name.lower().endswith(".gz") for p in chunk_paths)
    none_gz = all(not p.name.lower().endswith(".gz") for p in chunk_paths)
    combined_suffix = ".fastq.gz" if (all_gz or not none_gz) else ".fastq"
    parent_dir = chunk_paths[0].parent
    unique_id = uuid4().hex
    temp_path = parent_dir / f".launch-combined-{unique_id}.partial"
    final_path = parent_dir / f"launch-combined-{unique_id}{combined_suffix}"
    try:
        if all_gz:
            with temp_path.open("wb") as out_fh:
                for cp in chunk_paths:
                    with cp.open("rb") as in_fh:
                        while blk := in_fh.read(1024 * 1024):
                            out_fh.write(blk)
                out_fh.flush()
                os.fsync(out_fh.fileno())
        elif none_gz:
            with temp_path.open("wb") as out_fh:
                for cp in chunk_paths:
                    last_byte = b""
                    with cp.open("rb") as in_fh:
                        while blk := in_fh.read(1024 * 1024):
                            out_fh.write(blk)
                            last_byte = blk[-1:]
                    if last_byte and last_byte != b"\n":
                        out_fh.write(b"\n")
                out_fh.flush()
                os.fsync(out_fh.fileno())
        else:
            with gzip.open(temp_path, "wb") as gz_out:
                for cp in chunk_paths:
                    last_byte = b""
                    opener = gzip.open if cp.name.lower().endswith(".gz") else open
                    with opener(cp, "rb") as in_fh:
                        while blk := in_fh.read(1024 * 1024):
                            gz_out.write(blk)
                            last_byte = blk[-1:]
                    if last_byte and last_byte != b"\n":
                        gz_out.write(b"\n")
        digest = hashlib.sha256()
        combined_bytes = 0
        with temp_path.open("rb") as check_fh:
            while blk := check_fh.read(1024 * 1024):
                digest.update(blk)
                combined_bytes += len(blk)
        os.chmod(temp_path, 0o400)
        os.link(temp_path, final_path)
        temp_path.unlink(missing_ok=True)
        return final_path, chunk_paths, digest.hexdigest(), combined_bytes
    except Exception as exc:
        temp_path.unlink(missing_ok=True)
        final_path.unlink(missing_ok=True)
        raise ValueError("instrument run FASTQ artifact is unavailable or digest-mismatched") from exc


async def build_plasmid_qc_handoff(run_id: str, payload: dict[str, Any]) -> dict[str, Any]:
    """Build generic plasmid-QC input only from passing, terminal, verified FASTQ artifacts."""
    barcode_filter = _safe_short_str(payload.get("barcode"), max_len=64)
    async with async_session() as session:
        record = await _load_run(session, run_id)
        if record.state not in {"completed", "stopped"}:
            raise ValueError("the run must finish (completed or stopped) before plasmid QC handoff")
        reference = Path(str(payload.get("reference_fasta") or "")).expanduser()
        if not reference.is_file() or reference.is_symlink():
            raise ValueError("server-issued reference snapshot is unavailable")
        validated_manifest = _valid_terminal_manifest(record)
        if validated_manifest is None:
            raise ValueError("instrument run has no valid terminal artifact manifest")
        manifest, artifacts = validated_manifest
        manifest_sha256 = record.terminal_artifact_manifest_sha256
        selected_fastqs = _select_pass_fastq_artifacts(artifacts, barcode=barcode_filter)
        if not selected_fastqs:
            raise ValueError("instrument run terminal manifest has no passing FASTQ artifact for plasmid QC handoff")
        observed_generation = record.observed_generation
        manifest_observed_generation = manifest["observed_generation"]
        minknow_run_id = record.minknow_run_id
        approved_roots = _approved_output_roots(record)
        resolved_ref = str(reference.resolve())
    try:
        fastq_path, fastq_files, artifact_sha256, artifact_bytes = await asyncio.to_thread(
            _snapshot_selected_fastqs,
            run_id=run_id,
            observed_generation=observed_generation,
            approved_roots=approved_roots,
            artifacts=selected_fastqs,
        )
    except (AttributeError, NotImplementedError, OSError, TypeError, ValueError) as exc:
        raise ValueError("instrument run FASTQ artifact is unavailable or digest-mismatched") from exc
    return {
        "model_id": "nanopore",
        "mode": "plasmid_qc",
        "fastq_files": [str(path) for path in fastq_files],
        "fastq_pass_dir": str(fastq_path.parent),
        "fastq_file_count": len(fastq_files),
        "params": {
            "ont_workflow_id": "ont_plasmid_qc",
            "fastq_path": str(fastq_path),
            "reference_fasta": resolved_ref,
            "run_fastq_qc": True,
            "run_modkit": False,
            "modified_bases": "none",
            "fastq_minimap2_preset": "map-ont",
            "source_instrument_run_id": run_id,
            "source_minknow_run_id": minknow_run_id,
            "source_instrument_observed_generation": manifest_observed_generation,
            "source_instrument_artifact_manifest_sha256": manifest_sha256,
            "source_instrument_artifact_sha256": artifact_sha256,
            "source_instrument_artifact_bytes": artifact_bytes,
        },
        "fake_or_demo_devices": False,
    }


def get_position_protocol_options(
    position: str,
    kit: str | None = None,
    *,
    expansion_kits: list[str] | None = None,
    protocol_id: str | None = None,
    basecalling_enabled: bool = True,
) -> dict[str, Any]:
    """Return host-agent protocol options/preflight for one ONT position."""
    quoted = urllib.parse.quote(str(position), safe="")
    query: dict[str, Any] = {
        "basecalling_enabled": "1" if basecalling_enabled else "0",
    }
    if kit:
        query["kit"] = kit
    if expansion_kits:
        query["expansion_kits"] = ",".join(expansion_kits)
    if protocol_id:
        query["protocol_id"] = protocol_id
    host_payload = request_host_agent(
        "GET",
        f"/ont/positions/{quoted}/protocol-options",
        query=query,
        timeout=30.0,
    )
    if isinstance(host_payload, dict) and "can_start" in host_payload:
        return host_payload

    # Backward-compatible fallback for host agents that expose only position
    # discovery. This is still truthful: it never invents protocol IDs/models.
    position_payload = get_ont_position(position)
    position_detail = position_payload.get("position") if isinstance(position_payload.get("position"), dict) else position_payload
    if not isinstance(position_detail, dict):
        position_detail = {"position": position, "flow_cell": {"present": False}}
    status = get_ont_status()
    output_directories = ((status.get("minknow") or {}).get("output_directories") or {}) if isinstance(status, dict) else {}
    return build_start_preflight(
        position=position_detail,
        kit=None,
        basecalling_enabled=basecalling_enabled,
        output_directories=output_directories,
    )


ACTIVE_RUN_STATES = ("starting", "running", "paused", "stopping", "unknown")


async def reconcile_active_runs_once(*, limit: int = 100) -> int:
    """Poll MinKNOW once for every BMS run that is still in progress."""
    async with async_session() as session:
        run_ids = list((await session.execute(
            select(OntInstrumentRun.id)
            .where(OntInstrumentRun.state.in_(ACTIVE_RUN_STATES))
            .order_by(OntInstrumentRun.observed_at, OntInstrumentRun.id)
            .limit(limit)
        )).scalars())
    reconciled = 0
    for run_id in run_ids:
        try:
            await reconcile_instrument_run(str(run_id))
            reconciled += 1
        except Exception:  # noqa: BLE001 - one bad run must not stop the others
            import logging
            logging.getLogger(__name__).exception("ONT run status update failed: %s", run_id)
    return reconciled


class OntRunMonitor:
    """Background poller that keeps BMS run state in step with MinKNOW."""

    def __init__(self, poll_interval: float = 10.0) -> None:
        self._poll_interval = poll_interval
        self._stop = None
        self._task = None

    async def start(self) -> None:
        import asyncio
        if self._task is not None and not self._task.done():
            return
        self._stop = asyncio.Event()
        self._task = asyncio.create_task(self._run(), name="ont-run-monitor")

    async def _run(self) -> None:
        import asyncio
        while not self._stop.is_set():
            try:
                await reconcile_active_runs_once()
            except asyncio.CancelledError:
                raise
            except Exception:  # noqa: BLE001
                import logging
                logging.getLogger(__name__).exception("ONT run monitor iteration failed")
            try:
                await asyncio.wait_for(self._stop.wait(), timeout=self._poll_interval)
            except asyncio.TimeoutError:
                pass

    async def stop(self) -> None:
        import asyncio
        if self._task is None:
            return
        self._stop.set()
        self._task.cancel()
        try:
            await self._task
        except asyncio.CancelledError:
            pass
        self._task = None
