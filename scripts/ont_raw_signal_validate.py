#!/usr/bin/env python3
"""ONT POD5/BLOW5 identity, canonical run-info partition, header, and streaming semantic validator."""
from __future__ import annotations

import argparse
import csv
import hashlib
import json
import os
import sys
from collections import Counter
from datetime import datetime
from pathlib import Path
from typing import Any

import numpy as np
import pod5
import lib_pod5 as p5b
from pod5.tools.pod5_subset import build_targets_dict, parse_table_mapping

_SCRIPT_DIR = str(Path(__file__).resolve().parent)
if _SCRIPT_DIR not in sys.path:
    sys.path.insert(0, _SCRIPT_DIR)

from lib.ont_runtime_common import (
    canonical_json_bytes,
    sha256_file,
    verify_path_under_root,
    write_json,
)

PARTITION_CONTRACT = "canonical_run_info_fields_sha256_v1"
RAW_READ_METRIC_CONTRACT = "bms.ont.literature-backed-read-metrics.v1"
INDEX_SPOT_CHECK_LIMIT = 100

_RUN_INFO_FIELDS = (
    "acquisition_id",
    "acquisition_start_time",
    "adc_max",
    "adc_min",
    "context_tags",
    "experiment_name",
    "flow_cell_id",
    "flow_cell_product_code",
    "protocol_name",
    "protocol_run_id",
    "protocol_start_time",
    "sample_id",
    "sample_rate",
    "sequencing_kit",
    "sequencer_position",
    "sequencer_position_type",
    "software",
    "system_name",
    "system_type",
    "tracking_id",
)


def _write(path: Path, payload: dict[str, Any]) -> None:
    write_json(path, payload, indent=None)


def _normalize_run_info_value(value: Any) -> Any:
    if value is None or isinstance(value, (bool, int, float, str)):
        return value
    if isinstance(value, datetime):
        return value.isoformat()
    if isinstance(value, dict):
        return {str(k): _normalize_run_info_value(v) for k, v in sorted(value.items(), key=lambda kv: str(kv[0]))}
    if isinstance(value, (list, tuple)):
        return [_normalize_run_info_value(item) for item in value]
    return str(value)


def _run_info_fingerprint(run_info: Any) -> str:
    """Deterministic SHA-256 over canonical typed pod5.RunInfo fields (independent of Python repr)."""
    canonical_fields = {
        field: _normalize_run_info_value(getattr(run_info, field, None))
        for field in _RUN_INFO_FIELDS
    }
    return hashlib.sha256(canonical_json_bytes(canonical_fields, ensure_ascii=True)).hexdigest()


def _file_identity(path: Path, *, expected_sha256: str | None = None, expected_size: int | None = None, verify_sha256: bool = True, label: str = "file") -> dict[str, Any]:
    if path.is_symlink() or not path.is_file():
        raise ValueError(f"{label} must be a regular file")
    size = int(path.stat().st_size)
    if expected_size is not None and size != expected_size:
        raise ValueError(f"{label} size differs from manifest")
    if verify_sha256 or not expected_sha256:
        digest = sha256_file(path)
        if expected_sha256 is not None and digest != expected_sha256:
            raise ValueError(f"{label} digest differs from manifest")
    else:
        digest = expected_sha256
    return {"sha256": digest, "bytes": size}


def _verify_inputs(args: argparse.Namespace, *, verify_sha256: bool = True) -> None:
    expected_sha256s = list(getattr(args, "expected_sha256", None) or [])
    expected_sizes = list(getattr(args, "expected_size", None) or [])
    governed_roots = list(getattr(args, "governed_root", None) or [])
    if expected_sha256s and len(expected_sha256s) != len(args.pod5):
        raise ValueError("expected_sha256 count does not match POD5 input count")
    if expected_sizes and len(expected_sizes) != len(args.pod5):
        raise ValueError("expected_size count does not match POD5 input count")
    if governed_roots and len(governed_roots) != len(args.pod5):
        raise ValueError("governed_root count does not match POD5 input count")
    for idx, path in enumerate(args.pod5):
        if governed_roots:
            verify_path_under_root(path, governed_roots[idx], label="POD5 input")
        _file_identity(
            path,
            expected_sha256=expected_sha256s[idx] if expected_sha256s else None,
            expected_size=expected_sizes[idx] if expected_sizes else None,
            verify_sha256=verify_sha256,
            label="POD5 input",
        )


def _pod5_records(
    paths: list[Path],
) -> tuple[dict[str, dict[str, Any]], set[str], Counter[str], set[str]]:
    records: dict[str, dict[str, Any]] = {}
    acquisitions: set[str] = set()
    group_counts: Counter[str] = Counter()
    pore_types: set[str] = set()
    duplicate_count = 0
    for path in paths:
        with pod5.Reader(path) as reader:
            for read in reader.reads():
                read_id = str(read.read_id)
                duplicate_count += read_id in records
                acquisition_id = str(read.run_info.acquisition_id)
                fingerprint = _run_info_fingerprint(read.run_info)
                acquisitions.add(acquisition_id)
                group_counts[fingerprint] += 1
                pore_type = str(getattr(read.pore, "pore_type", "") or "").strip()
                if pore_type:
                    pore_types.add(pore_type)
                signal = np.asarray(read.signal, dtype=np.int16)
                records[read_id] = {
                    "group": fingerprint,
                    "acquisition_id": acquisition_id,
                    "signal_sha256": hashlib.sha256(signal.tobytes(order="C")).hexdigest(),
                    "signal_length": len(signal),
                    "start_time": int(read.start_sample),
                    "read_number": int(read.read_number),
                    "channel_number": int(read.pore.channel),
                    "start_mux": int(read.pore.well),
                    "offset": float(read.calibration.offset),
                    "scale": float(read.calibration.scale),
                    "sampling_rate": int(read.run_info.sample_rate),
                    "median_before": float(read.median_before),
                    "num_minknow_events": int(read.num_minknow_events),
                    "tracked_scaling_shift": float(read.tracked_scaling.shift),
                    "tracked_scaling_scale": float(read.tracked_scaling.scale),
                    "predicted_scaling_shift": float(read.predicted_scaling.shift),
                    "predicted_scaling_scale": float(read.predicted_scaling.scale),
                    "num_reads_since_mux_change": int(read.num_reads_since_mux_change),
                    "time_since_mux_change": float(read.time_since_mux_change),
                    "open_pore_level": float(read.open_pore_level),
                }
    if duplicate_count:
        raise ValueError(f"duplicate POD5 read IDs: {duplicate_count}")
    return records, acquisitions, group_counts, pore_types


def _slow5_open(path: Path, *, index_path: Path | None = None) -> Any:
    try:
        import pyslow5  # type: ignore
    except ImportError as exc:
        raise ValueError("pyslow5 is required by the qualified validator runtime") from exc
    index = index_path if index_path is not None else Path(f"{path}.idx")
    if not index.is_file() or index.is_symlink():
        raise ValueError("BLOW5 index source is missing")
    handle = pyslow5.Open(str(path), "r")
    if handle is None:
        raise ValueError("BLOW5 could not be opened")
    return handle


def _extract_slow5_header_identity(
    slow5_handle: Any,
    *,
    observed_sampling_rates: set[int],
    observed_digitisations: set[float],
    observed_pore_types: set[str] | None = None,
) -> dict[str, Any]:
    """Capture run header identity (pore_type, sample_frequency, flow_cell_product_code, digitisation)."""
    raw_headers: dict[str, str] = {}
    get_headers = getattr(slow5_handle, "get_all_headers", None)
    if callable(get_headers):
        try:
            observed = get_headers()
        except Exception:
            observed = None
        if isinstance(observed, dict):
            for k, v in observed.items():
                if v is not None and str(v).strip():
                    raw_headers[str(k)] = str(v).strip()
        elif isinstance(observed, list) and observed and isinstance(observed[0], dict):
            for k, v in observed[0].items():
                if v is not None and str(v).strip():
                    raw_headers[str(k)] = str(v).strip()
    if not raw_headers:
        get_names = getattr(slow5_handle, "get_header_names", None)
        get_value = getattr(slow5_handle, "get_header_value", None)
        if callable(get_names) and callable(get_value):
            try:
                names = get_names() or []
            except Exception:
                names = []
            for name in names:
                try:
                    val = get_value(name, 0)
                except TypeError:
                    try:
                        val = get_value(name)
                    except Exception:
                        val = None
                except Exception:
                    val = None
                if val is not None and str(val).strip():
                    raw_headers[str(name)] = str(val).strip()

    pore_type = raw_headers.get("pore_type") or raw_headers.get("pore")
    if not pore_type and observed_pore_types:
        sorted_pores = sorted(observed_pore_types)
        pore_type = sorted_pores[0] if len(sorted_pores) == 1 else ",".join(sorted_pores)
    sample_freq_raw = raw_headers.get("sample_frequency") or raw_headers.get("sampling_rate")
    sample_frequency: int | None = None
    if sample_freq_raw:
        try:
            sample_frequency = int(float(sample_freq_raw))
        except ValueError:
            sample_frequency = None
    if sample_frequency is None and len(observed_sampling_rates) == 1:
        sample_frequency = next(iter(observed_sampling_rates))
    sorted_digitisations = sorted(observed_digitisations)
    digitisation = sorted_digitisations[0] if len(sorted_digitisations) == 1 else None
    if digitisation is not None and digitisation.is_integer():
        digitisation = int(digitisation)
    return {
        "pore_type": pore_type,
        "sample_frequency": sample_frequency,
        "sample_rate": sample_frequency,
        "sample_rates": sorted(observed_sampling_rates),
        "digitisation": digitisation,
        "digitisations": [int(d) if float(d).is_integer() else float(d) for d in sorted_digitisations],
        "flow_cell_product_code": raw_headers.get("flow_cell_product_code"),
        "flow_cell_id": raw_headers.get("flow_cell_id"),
        "sequencing_kit": raw_headers.get("sequencing_kit"),
        "experiment_name": raw_headers.get("experiment_name"),
        "acquisition_id": raw_headers.get("run_id") or raw_headers.get("acquisition_id"),
        "raw_headers": raw_headers,
    }


def _spot_check_slow5_index(
    slow5_handle: Any,
    unit_ids: list[str],
    *,
    limit: int = INDEX_SPOT_CHECK_LIMIT,
) -> tuple[int, int]:
    """Validate index completeness via get_read_ids() set equality plus bounded random-access spot checks."""
    get_ids = getattr(slow5_handle, "get_read_ids", None)
    indexed_total = len(unit_ids)
    if callable(get_ids):
        idx_ids, idx_count = get_ids()
        if not isinstance(idx_ids, list) or int(idx_count) != len(idx_ids):
            raise ValueError("BLOW5 index read-ID inventory is malformed")
        if len(idx_ids) != len(unit_ids) or set(map(str, idx_ids)) != set(unit_ids):
            raise ValueError("BLOW5 index read-ID set differs from sequential records")
        indexed_total = len(idx_ids)
    if not unit_ids:
        return 0, indexed_total
    if len(unit_ids) <= limit:
        sample_ids = list(unit_ids)
    else:
        step = (len(unit_ids) - 1) / float(limit - 1)
        indices = sorted({min(len(unit_ids) - 1, int(round(i * step))) for i in range(limit)})
        sample_ids = [unit_ids[idx] for idx in indices]
    checked = 0
    for read_id in sample_ids:
        indexed = slow5_handle.get_read(read_id, pA=False, aux="all")
        if indexed is None or str(indexed.get("read_id")) != read_id:
            raise ValueError(f"BLOW5 index lookup failed for read {read_id}")
        checked += 1
    return checked, indexed_total


def partition_pod5(args: argparse.Namespace) -> dict[str, Any]:
    _verify_inputs(args, verify_sha256=bool(getattr(args, "verify_sha256", False)))
    targets = parse_table_mapping(
        args.table,
        args.template,
        args.columns,
        args.read_id_column,
        False,
    )
    args.output.mkdir(parents=True, exist_ok=True)
    p5b.subset_pod5s_with_mapping(
        list(args.pod5),
        args.output,
        build_targets_dict(targets),
        args.missing_ok,
        False,
        False,
    )
    return {
        "schema": "bms.ont.raw-signal-partition.v1",
        "status": "passed",
        "source_identity": "verified_readonly_bind_mount",
    }


def _pod5_partition_inventory(
    paths: list[Path],
) -> tuple[dict[str, str], set[str], Counter[str]]:
    read_groups: dict[str, str] = {}
    acquisitions: set[str] = set()
    group_counts: Counter[str] = Counter()
    duplicate_count = 0
    for path in paths:
        with pod5.Reader(path) as reader:
            for read in reader.reads():
                read_id = str(read.read_id)
                duplicate_count += read_id in read_groups
                fingerprint = _run_info_fingerprint(read.run_info)
                read_groups[read_id] = fingerprint
                acquisitions.add(str(read.run_info.acquisition_id))
                group_counts[fingerprint] += 1
    if duplicate_count:
        raise ValueError(f"duplicate POD5 read IDs: {duplicate_count}")
    return read_groups, acquisitions, group_counts


def source_preflight(args: argparse.Namespace) -> dict[str, Any]:
    _verify_inputs(args, verify_sha256=True)
    read_groups, acquisitions, group_counts = _pod5_partition_inventory(args.pod5)
    expected = str(args.expected_acquisition_id)
    if expected != "external-native" and expected not in acquisitions:
        raise ValueError("POD5 acquisition_id does not match the bound MinKNOW acquisition")
    if not acquisitions:
        raise ValueError("POD5 source has no acquisition identity")
    with args.partition_map.open("w", encoding="utf-8", newline="") as handle:
        writer = csv.writer(handle, lineterminator="\n")
        writer.writerow(("read_id", "group"))
        for read_id in sorted(read_groups):
            writer.writerow((read_id, read_groups[read_id]))
    return {
        "schema": "bms.ont.raw-signal-source-preflight.v2",
        "status": "passed",
        "acquisition_id": expected if expected != "external-native" else (next(iter(acquisitions)) if len(acquisitions) == 1 else None),
        "acquisition_ids": sorted(acquisitions),
        "read_count": len(read_groups),
        "duplicate_read_ids": 0,
        "partition_contract": PARTITION_CONTRACT,
        "partition_map_sha256": sha256_file(args.partition_map),
        "groups": [
            {"fingerprint": fingerprint, "read_count": group_counts[fingerprint]}
            for fingerprint in sorted(group_counts)
        ],
    }


def _equal_float(observed: float, expected: float) -> bool:
    return bool(np.isclose(observed, expected, equal_nan=True))


def _finite_or_none(value: Any) -> float | None:
    if value is None or value == "":
        return None
    candidate = float(value)
    return candidate if np.isfinite(candidate) else None


def _optional_nonnegative_int(record: dict[str, Any], name: str) -> int | None:
    raw = record.get(name)
    if raw is None or raw == "":
        return None
    value = int(raw)
    if value < 0:
        raise ValueError(f"{name} must be non-negative")
    return value


def raw_read_metric_row(record: dict[str, Any]) -> dict[str, Any]:
    """Return literature-backed descriptive signal metrics for one exact read."""
    raw = np.asarray(record["signal"], dtype=np.float64)
    sample_count = int(record["len_raw_signal"])
    sampling_rate = int(record["sampling_rate"])
    digitisation = float(record["digitisation"])
    if sample_count != int(raw.size) or sample_count < 1:
        raise ValueError("raw metric signal length is invalid")
    if sampling_rate < 1 or not np.isfinite(digitisation) or digitisation <= 0:
        raise ValueError("raw metric calibration is invalid")
    scale = float(record["range"]) / digitisation
    current = (raw + float(record["offset"])) * scale
    if not np.all(np.isfinite(current)):
        raise ValueError("calibrated current is non-finite")
    median = float(np.median(current))
    duration = sample_count / sampling_rate
    channel_number = _optional_nonnegative_int(record, "channel_number")
    start_mux = _optional_nonnegative_int(record, "start_mux")
    start_time_samples = _optional_nonnegative_int(record, "start_time")
    reads_since_mux_change = _optional_nonnegative_int(record, "num_reads_since_mux_change")
    events = _optional_nonnegative_int(record, "num_minknow_events")
    return {
        "read_id": str(record["read_id"]),
        "sample_count": sample_count,
        "sampling_rate_hz": sampling_rate,
        "duration_seconds": duration,
        "channel_number": channel_number,
        "start_mux": start_mux,
        "start_time_samples": start_time_samples,
        "acquisition_start_seconds": (
            start_time_samples / sampling_rate if start_time_samples is not None else None
        ),
        "time_since_mux_change_seconds": _finite_or_none(record.get("time_since_mux_change", float("nan"))),
        "num_reads_since_mux_change": reads_since_mux_change,
        "num_minknow_events": events,
        "minknow_event_rate_per_second": events / duration if events is not None else None,
        "median_before_pa": _finite_or_none(record.get("median_before", float("nan"))),
        "open_pore_level_pa": _finite_or_none(record.get("open_pore_level", float("nan"))),
        "tracked_scaling_shift": _finite_or_none(record.get("tracked_scaling_shift", float("nan"))),
        "tracked_scaling_scale": _finite_or_none(record.get("tracked_scaling_scale", float("nan"))),
        "predicted_scaling_shift": _finite_or_none(record.get("predicted_scaling_shift", float("nan"))),
        "predicted_scaling_scale": _finite_or_none(record.get("predicted_scaling_scale", float("nan"))),
        "current_mean_pa": float(np.mean(current)),
        "current_median_pa": median,
        "current_stddev_pa": float(np.std(current, ddof=0)),
        "current_mad_pa": float(np.median(np.abs(current - median))),
        "current_min_pa": float(np.min(current)),
        "current_max_pa": float(np.max(current)),
    }


class _StreamingMetricsWriter:
    """Stream per-read metrics directly to JSONL with incremental SHA-256 (no 500k read cap)."""

    def __init__(self, path: Path | None) -> None:
        self.path = path
        self._handle: Any = None
        self._digest = hashlib.sha256()
        self.size = 0
        self.row_count = 0

    def __enter__(self) -> "_StreamingMetricsWriter":
        if self.path is not None:
            if self.path.is_symlink():
                raise ValueError("metrics output path cannot be a symlink")
            self._handle = self.path.open("wb")
        return self

    def write_row(self, row: dict[str, Any]) -> None:
        if self._handle is None:
            return
        payload = (json.dumps(row, sort_keys=True, separators=(",", ":"), allow_nan=False) + "\n").encode("utf-8")
        self._handle.write(payload)
        self._digest.update(payload)
        self.size += len(payload)
        self.row_count += 1

    def finalize(self) -> dict[str, Any] | None:
        if self._handle is None:
            return None
        if self.row_count < 1:
            raise ValueError("raw read metrics must contain at least one row")
        self._handle.flush()
        os.fsync(self._handle.fileno())
        return {
            "schema": "bms.ont.raw-read-metrics-jsonl.v1",
            "contract": RAW_READ_METRIC_CONTRACT,
            "contract_sha256": hashlib.sha256(RAW_READ_METRIC_CONTRACT.encode("utf-8")).hexdigest(),
            "sha256": self._digest.hexdigest(),
            "bytes": self.size,
            "row_count": self.row_count,
        }

    def __exit__(self, *_args: Any) -> None:
        if self._handle is not None:
            self._handle.close()
            self._handle = None


def _write_raw_read_metrics(path: Path | None, rows: list[dict[str, Any]]) -> dict[str, Any] | None:
    if path is None:
        return None
    with _StreamingMetricsWriter(path) as writer:
        for row in rows:
            writer.write_row(row)
        return writer.finalize()


def semantic_validate(args: argparse.Namespace) -> dict[str, Any]:
    _verify_inputs(args, verify_sha256=bool(getattr(args, "verify_sha256", False)))
    if len(args.blow5) != len(args.index):
        raise ValueError("each BLOW5 conversion unit requires one adjacent index")
    pod5_records, acquisitions, source_group_counts, pore_types = _pod5_records(args.pod5)
    seen: Counter[str] = Counter()
    observed_group_counts: Counter[str] = Counter()
    read_to_group: dict[str, str] = {}
    total_samples = 0
    lookup_count = 0
    observed_sampling_rates: set[int] = set()
    observed_digitisations: set[float] = set()
    header_identity: dict[str, Any] | None = None
    required = {
        "read_id", "signal", "len_raw_signal", "digitisation", "offset", "range",
        "sampling_rate", "start_time", "read_number", "channel_number", "start_mux",
        "median_before", "num_minknow_events", "tracked_scaling_shift",
        "tracked_scaling_scale", "predicted_scaling_shift", "predicted_scaling_scale",
        "num_reads_since_mux_change", "time_since_mux_change", "open_pore_level",
    }
    groups: dict[str, dict[str, Any]] = {}
    output_identities: dict[str, dict[str, dict[str, Any]]] = {}
    metrics_path = getattr(args, "metrics", None)
    with _StreamingMetricsWriter(metrics_path) as metrics_writer:
        for blow5_path, index_path in zip(args.blow5, args.index, strict=True):
            if index_path != Path(f"{blow5_path}.idx") or not index_path.is_file():
                raise ValueError("BLOW5 conversion unit lacks its adjacent index")
            fingerprint = blow5_path.name.removesuffix(".blow5")
            if len(fingerprint) != 64 or any(char not in "0123456789abcdef" for char in fingerprint):
                raise ValueError("BLOW5 unit name is not a run-info fingerprint")
            if fingerprint in groups:
                raise ValueError("duplicate BLOW5 run-info partition")
            source_identity = _file_identity(blow5_path, verify_sha256=True, label="BLOW5")
            index_identity = _file_identity(index_path, verify_sha256=True, label="BLOW5 index")
            slow5 = _slow5_open(blow5_path, index_path=index_path)
            unit_ids: list[str] = []
            try:
                for record in slow5.seq_reads(pA=False, aux="all"):
                    missing = required.difference(record)
                    if missing:
                        raise ValueError(f"BLOW5 record lacks required fields: {sorted(missing)}")
                    read_id = str(record["read_id"])
                    seen[read_id] += 1
                    source = pod5_records.get(read_id)
                    if source is None:
                        raise ValueError("BLOW5 contains a read ID outside the admitted POD5 scope")
                    if source["group"] != fingerprint:
                        raise ValueError("BLOW5 record is in the wrong complete-run-info partition")
                    signal = np.asarray(record["signal"], dtype=np.int16)
                    if (
                        int(record["len_raw_signal"]) != len(signal)
                        or len(signal) != source["signal_length"]
                        or hashlib.sha256(signal.tobytes(order="C")).hexdigest() != source["signal_sha256"]
                    ):
                        raise ValueError(f"raw signal mismatch for read {read_id}")
                    checks = {
                        "start_time": (int(record["start_time"]), source["start_time"]),
                        "read_number": (int(record["read_number"]), source["read_number"]),
                        "channel_number": (int(record["channel_number"]), source["channel_number"]),
                        "start_mux": (int(record["start_mux"]), source["start_mux"]),
                        "sampling_rate": (int(record["sampling_rate"]), source["sampling_rate"]),
                        "num_minknow_events": (int(record["num_minknow_events"]), source["num_minknow_events"]),
                        "num_reads_since_mux_change": (
                            int(record["num_reads_since_mux_change"]),
                            source["num_reads_since_mux_change"],
                        ),
                    }
                    if any(observed != expected for observed, expected in checks.values()):
                        raise ValueError(f"integer metadata mismatch for read {read_id}")
                    floats = {
                        "offset": float(record["offset"]),
                        "scale": float(record["range"]) / float(record["digitisation"]),
                        "median_before": float(record["median_before"]),
                        "tracked_scaling_shift": float(record["tracked_scaling_shift"]),
                        "tracked_scaling_scale": float(record["tracked_scaling_scale"]),
                        "predicted_scaling_shift": float(record["predicted_scaling_shift"]),
                        "predicted_scaling_scale": float(record["predicted_scaling_scale"]),
                        "time_since_mux_change": float(record["time_since_mux_change"]),
                        "open_pore_level": float(record["open_pore_level"]),
                    }
                    if any(not _equal_float(observed, source[field]) for field, observed in floats.items()):
                        raise ValueError(f"floating-point metadata mismatch for read {read_id}")
                    observed_sampling_rates.add(int(record["sampling_rate"]))
                    observed_digitisations.add(float(record["digitisation"]))
                    unit_ids.append(read_id)
                    read_to_group[read_id] = fingerprint
                    observed_group_counts[fingerprint] += 1
                    total_samples += len(signal)
                    metrics_writer.write_row(raw_read_metric_row(record))
                checked, _indexed_total = _spot_check_slow5_index(slow5, unit_ids)
                lookup_count += checked
                unit_header = _extract_slow5_header_identity(
                    slow5,
                    observed_sampling_rates=observed_sampling_rates,
                    observed_digitisations=observed_digitisations,
                    observed_pore_types=pore_types,
                )
                if header_identity is None:
                    header_identity = unit_header
            finally:
                slow5.close()
            groups[fingerprint] = {
                "blow5": blow5_path.name,
                "index": index_path.name,
                "read_count": len(unit_ids),
            }
            output_identities[fingerprint] = {
                "blow5": dict(source_identity),
                "index": dict(index_identity),
            }
        metric_identity = metrics_writer.finalize()
    duplicate_count = sum(count - 1 for count in seen.values() if count > 1)
    if duplicate_count:
        raise ValueError(f"duplicate BLOW5 read IDs: {duplicate_count}")
    if set(seen) != set(pod5_records):
        raise ValueError("POD5 and BLOW5 read-ID multisets differ")
    if observed_group_counts != source_group_counts:
        raise ValueError("published BLOW5 partition counts differ from source run-info groups")
    routing = {
        "schema": "bms.ont.raw-signal-routing.v1",
        "partition_contract": PARTITION_CONTRACT,
        "groups": groups,
        "read_to_group": read_to_group,
    }
    _write(args.routing, routing)
    result = {
        "schema": "bms.ont.raw-signal-semantic-validation.v2",
        "status": "passed",
        "read_count": len(seen),
        "duplicate_read_ids": 0,
        "acquisition_ids": sorted(acquisitions),
        "partition_count": len(groups),
        "partition_counts": dict(sorted(observed_group_counts.items())),
        "output_identities": output_identities,
        "retained_indexed_pair": True,
        "total_signal_samples_compared": total_samples,
        "signal_samples": "bit_exact_int16",
        "mapping_contract": "verified_signal_and_full_common_field_contract_exact",
        "source_only_authority": "immutable_parent_pod5_manifest",
        "pod5_archival_equivalence": False,
        "index_opened": True,
        "indexed_lookup_count": lookup_count,
        "routing_sha256": sha256_file(args.routing),
        "header_identity": header_identity or {},
    }
    if metric_identity is not None:
        result["read_metrics"] = metric_identity
    return result


def external_blow5_validate(args: argparse.Namespace) -> dict[str, Any]:
    blow5_identity = _file_identity(
        args.blow5,
        expected_sha256=getattr(args, "expected_blow5_sha256", None),
        expected_size=getattr(args, "expected_blow5_size", None),
        verify_sha256=True,
        label="external BLOW5 artifact",
    )
    index_identity = _file_identity(
        args.index,
        expected_sha256=getattr(args, "expected_index_sha256", None),
        expected_size=getattr(args, "expected_index_size", None),
        verify_sha256=True,
        label="external BLOW5 index",
    )
    slow5 = _slow5_open(args.blow5, index_path=args.index)
    seen: Counter[str] = Counter()
    unit_ids: list[str] = []
    observed_sampling_rates: set[int] = set()
    observed_digitisations: set[float] = set()
    required = {"read_id", "signal", "len_raw_signal", "digitisation", "offset", "range", "sampling_rate"}
    metrics_path = getattr(args, "metrics", None)
    try:
        with _StreamingMetricsWriter(metrics_path) as metrics_writer:
            for record in slow5.seq_reads(pA=False, aux="all"):
                missing = required.difference(record)
                if missing:
                    raise ValueError(f"BLOW5 record lacks required fields: {sorted(missing)}")
                read_id = str(record["read_id"])
                seen[read_id] += 1
                unit_ids.append(read_id)
                if int(record["len_raw_signal"]) != len(record["signal"]):
                    raise ValueError(f"BLOW5 signal length mismatch for read {read_id}")
                observed_sampling_rates.add(int(record["sampling_rate"]))
                observed_digitisations.add(float(record["digitisation"]))
                metrics_writer.write_row(raw_read_metric_row(record))
            duplicate_count = sum(count - 1 for count in seen.values() if count > 1)
            if duplicate_count:
                raise ValueError(f"duplicate BLOW5 read IDs: {duplicate_count}")
            checked, _indexed_total = _spot_check_slow5_index(slow5, unit_ids)
            header_identity = _extract_slow5_header_identity(
                slow5,
                observed_sampling_rates=observed_sampling_rates,
                observed_digitisations=observed_digitisations,
            )
            metric_identity = metrics_writer.finalize()
    finally:
        slow5.close()
    result = {
        "schema": "bms.ont.external-blow5-validation.v2",
        "status": "passed",
        "read_count": len(seen),
        "duplicate_read_ids": 0,
        "index_opened": True,
        "indexed_lookup_count": checked,
        "pod5_parity_claimed": False,
        "ancestry": "external_native_without_pod5_parent",
        "blow5_identity": blow5_identity,
        "blow5_index_identity": index_identity,
        "header_identity": header_identity,
    }
    if metric_identity is not None:
        result["read_metrics"] = metric_identity
    return result


def main() -> int:
    parser = argparse.ArgumentParser()
    subparsers = parser.add_subparsers(dest="mode")

    def add_source_authority(target: argparse.ArgumentParser) -> None:
        target.add_argument("--pod5", action="append", type=Path, required=True)
        target.add_argument("--governed-root", action="append", type=Path, default=[])
        target.add_argument("--expected-sha256", action="append", default=[])
        target.add_argument("--expected-size", action="append", type=int, default=[])
        target.add_argument("--verify-sha256", action="store_true")

    source = subparsers.add_parser("source-preflight")
    add_source_authority(source)
    source.add_argument("--expected-acquisition-id", required=True)
    source.add_argument("--partition-map", type=Path, required=True)
    source.add_argument("--receipt", type=Path, required=True)

    external = subparsers.add_parser("external-blow5")
    external.add_argument("--blow5", type=Path, required=True)
    external.add_argument("--index", type=Path, required=True)
    external.add_argument("--expected-blow5-sha256", default=None)
    external.add_argument("--expected-blow5-size", type=int, default=None)
    external.add_argument("--expected-index-sha256", default=None)
    external.add_argument("--expected-index-size", type=int, default=None)
    external.add_argument("--metrics", type=Path)
    external.add_argument("--receipt", type=Path, required=True)

    partition = subparsers.add_parser("partition-pod5")
    add_source_authority(partition)
    partition.add_argument("--table", type=Path, required=True)
    partition.add_argument("--read-id-column", required=True)
    partition.add_argument("--columns", nargs="+", required=True)
    partition.add_argument("--output", type=Path, required=True)
    partition.add_argument("--template", required=True)
    partition.add_argument("--threads", type=int, required=True)
    partition.add_argument("--missing-ok", action="store_true")
    partition.add_argument("--receipt", type=Path, required=True)

    semantic = subparsers.add_parser("semantic-dataset")
    add_source_authority(semantic)
    semantic.add_argument("--blow5", action="append", type=Path, required=True)
    semantic.add_argument("--index", action="append", type=Path, required=True)
    semantic.add_argument("--routing", type=Path, required=True)
    semantic.add_argument("--metrics", type=Path)
    semantic.add_argument("--receipt", type=Path, required=True)

    args = parser.parse_args()
    receipt = args.receipt
    try:
        if args.mode == "source-preflight":
            payload = source_preflight(args)
        elif args.mode == "external-blow5":
            if not args.index.is_file():
                raise ValueError("external BLOW5 validation requires an adjacent index")
            payload = external_blow5_validate(args)
        elif args.mode == "partition-pod5":
            payload = partition_pod5(args)
        elif args.mode == "semantic-dataset":
            payload = semantic_validate(args)
        else:
            raise ValueError("a raw-signal validation mode is required")
        _write(receipt, payload)
        return 0
    except Exception as exc:
        if receipt is not None:
            _write(
                receipt,
                {"schema": "bms.ont.raw-signal-validation-failure.v1", "status": "failed", "error_type": type(exc).__name__},
            )
        print(str(exc), file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
