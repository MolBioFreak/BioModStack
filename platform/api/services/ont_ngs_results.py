from __future__ import annotations

import array
import copy
import csv
import hashlib
import json
import logging
import math
import os
import re
import stat
from collections import OrderedDict, defaultdict
from datetime import datetime, timezone
from functools import lru_cache
from pathlib import Path
from typing import Any, Mapping
from urllib.parse import quote

from jsonschema import Draft202012Validator, FormatChecker

from database import Job
from services import ngs_alignment_sessions
from services.job_result_roots import resolve_persisted_job_result_root
from services.ont_ngs_completion import (
    OntNgsCompletionError,
    canonical_ngs_package_authority,
    is_ont_fastq_qc_job,
)
from services.ont_ngs_decision_projection import (
    OntNgsDecisionProjectionError,
    project_verification_manifest,
)
from services.ont_ngs_reconciliation import (
    OntFastqQcReconciliationError,
    validate_persisted_reconciliation_receipt,
)
from services.sequence_qc_manifest import VERIFICATION_SCHEMA, load_sequence_qc_manifest
from services.resource_usage_evidence import (
    GLOBAL_RESOURCE_ADMISSION_PARAM,
    RESOURCE_USAGE_RECEIPT_SCHEMA,
    RESOURCE_ASSIGNED_USAGE_RECEIPT_SCHEMA,
    REMOTE_RESOURCE_USAGE_RECEIPT_SCHEMA,
    ResourceUsageEvidenceError,
    validate_producer_resource_usage_receipt,
)

_MAX_TABLE_BYTES = 10 * 1024 * 1024
_MAX_COVERAGE_POINTS = 2_048
_READ_LENGTH_BIN_COUNT = 50
_SINGLE_PASS_ROW_LIMIT = 2_000_000
_STAT_CACHE_MAX = 128
_STAT_CACHE: OrderedDict[tuple[Any, ...], Any] = OrderedDict()
_VALIDATED_CONTRACT_CACHE: OrderedDict[str, bool] = OrderedDict()
_REQUIRED_STAGES = ("fastq_align", "dimer_qc", "fastq_qc", "construct_verification")
_OPTIONAL_METRIC_KEYS = frozenset({
    "mean_read_to_reference_length_ratio",
    "unmapped_long_reads",
    "mean_mapped_read_length_bp",
    "expected_size_source",
})
_SUMMARY_METRIC_KEYS = frozenset({
    "reference_name", "reference_length", "reads_considered", "mapped_reads",
    "mapping_rate_pct", "fastq_minimap2_preset", "fastq_minimap2_allow_secondary",
    "mean_read_length_bp", "n50_read_length_bp", "estimated_copy_number_mean",
    "dimer_like_reads", "trimer_plus_reads", "mean_coverage_depth",
    "covered_fraction_pct", "consensus_status", "consensus_length", "igv_report_status",
})
_ALIGNMENT_METRIC_KEYS = frozenset({
    "reference_name", "reference_length", "expected_plasmid_size", "min_fastq_read_length",
    "fastq_minimap2_preset", "fastq_minimap2_allow_secondary", "total_reads",
    "reads_passing_length_filter", "total_bases", "mean_read_length_bp",
    "median_read_length_bp", "n50_read_length_bp", "estimated_copy_number_mean",
    "dimer_like_reads", "trimer_plus_reads", "mapped_reads", "unmapped_reads",
    "logical_read_records", "mapped_alignment_records", "unmapped_alignment_records",
    "total_alignment_records", "mapping_rate_pct", "primary_mapped_reads",
    "primary_mapping_rate_pct", "secondary_alignments", "supplementary_alignments",
    "coverage_positions", "covered_positions", "covered_fraction_pct",
    "mean_coverage_depth", "median_coverage_depth", "consensus_status",
    "consensus_name", "consensus_length", "igv_track_window_bp", "igv_report_max_sites",
    "igv_report_flanking_bp", "igv_report_cli_available", "igv_report_status",
})


class OntNgsResultError(RuntimeError):
    """Raised when a persisted ONT result cannot produce a truthful bounded projection."""


def _validated_resource_receipts(job: Job) -> list[dict[str, Any]]:
    params = job.params if isinstance(job.params, dict) else {}
    expected_handoff = params.get(GLOBAL_RESOURCE_ADMISSION_PARAM)
    if not isinstance(expected_handoff, Mapping):
        logging.getLogger(__name__).warning("Producer resource admission handoff unavailable for job %s", getattr(job, "id", None))
        return []
    try:
        return [
            validate_producer_resource_usage_receipt(
                job,
                expected_handoff,
            )
        ]
    except ResourceUsageEvidenceError as exc:
        logging.getLogger(__name__).warning("Producer resource receipt unavailable/invalid for job %s: %s", getattr(job, "id", None), exc)
        raise OntNgsResultError("producer resource receipt history is invalid") from exc


def _rfc3339_utc(value: datetime | None) -> str | None:
    if value is None:
        return None
    normalized = value.replace(tzinfo=timezone.utc) if value.tzinfo is None else value.astimezone(timezone.utc)
    return normalized.isoformat().replace("+00:00", "Z")


def _require_persisted_package_authority(
    job: Job,
    observed: dict[str, Any],
    *,
    sequence_qc_manifest_sha256: str,
    construct_verification_manifest_sha256: str,
    reference_sequence_sha256: str,
    source_fastq_sha256: str,
) -> dict[str, Any]:
    provenance = job.provenance if isinstance(job.provenance, dict) else {}
    result_integrity = provenance.get("result_integrity")
    if isinstance(result_integrity, dict) and result_integrity.get("result_kind") == "ngs_sequence_qc":
        authority = result_integrity
        expected = {
            "state": "validated",
            "partial": False,
            "result_kind": "ngs_sequence_qc",
            "workflow_id": "ont_fastq_qc",
            "input_mode": "fastq",
            "reference_sequence_sha256": reference_sequence_sha256,
            "source_fastq_sha256": source_fastq_sha256,
            "sequence_qc_manifest_sha256": sequence_qc_manifest_sha256,
            "construct_verification_manifest_sha256": construct_verification_manifest_sha256,
            **observed,
        }
    else:
        reconciliation = provenance.get("ont_fastq_qc_reconciliation_v1")
        authority = reconciliation if isinstance(reconciliation, dict) else {}
        try:
            validate_persisted_reconciliation_receipt(
                authority,
                job=job,
                expected_package={
                    "workflow_id": "ont_fastq_qc",
                    "input_mode": "fastq",
                    "reference_sequence_sha256": reference_sequence_sha256,
                    "source_fastq_sha256": source_fastq_sha256,
                    "resource_evidence_status": "historical_unavailable",
                    "sequence_qc_manifest_sha256": sequence_qc_manifest_sha256,
                    "verification_manifest_sha256": construct_verification_manifest_sha256,
                    "artifact_set_sha256": observed["artifact_set_sha256"],
                    "declared_artifact_count": observed["declared_artifact_count"],
                    "present_artifact_count": observed["present_artifact_count"],
                    "unavailable_artifact_count": observed["unavailable_artifact_count"],
                },
            )
        except OntFastqQcReconciliationError as exc:
            raise OntNgsResultError("persisted reconciliation authority is invalid") from exc
        expected = {
            "schema": "bms.ont-fastq-qc-reconciliation.v1",
            "job_id": str(job.id),
            "workflow_id": "ont_fastq_qc",
            "input_mode": "fastq",
            "reference_sequence_sha256": reference_sequence_sha256,
            "source_fastq_sha256": source_fastq_sha256,
            "resource_evidence_status": "historical_unavailable",
            "sequence_qc_manifest_sha256": sequence_qc_manifest_sha256,
            "verification_manifest_sha256": construct_verification_manifest_sha256,
            **observed,
        }
    if any(authority.get(key) != value for key, value in expected.items()):
        raise OntNgsResultError("persisted terminal package authority does not match reopened artifacts")
    return authority


def _execution_resources(job: Job, authority: Mapping[str, Any]) -> dict[str, Any]:
    # Telemetry cannot revoke access to otherwise valid scientific results.
    from services.resource_usage_evidence import ResourceUsageEvidenceError

    try:
        return _accepted_execution_resources(job, authority)
    except (OntNgsResultError, ResourceUsageEvidenceError, ValueError, TypeError, KeyError):
        params = job.params if isinstance(job.params, dict) else {}
        return {
            "evidence_status": "unavailable",
            "receipt_schema": None, "receipt_id": None, "receipt_sha256": None,
            "run_attempt_id": None, "execution_invocation_id": None, "outcome": None,
            "admitted_cpu_threads": None, "observed_memory_peak_bytes": None,
            "observed_pids_peak": None, "gpu_index": None, "gpu_uuid": None,
            "admitted_vram_bytes": None, "accelerator_applicability": "not_applicable",
            "dorado_invoked": False,
            "reason": "Resource-use observations are unavailable; scientific results remain available.",
            "scheduler_gpu_assignment": job.assigned_gpu,
            "configured_dorado_device_ignored": params.get("dorado_device"),
        }


def _accepted_execution_resources(job: Job, authority: Mapping[str, Any]) -> dict[str, Any]:
    params = job.params if isinstance(job.params, dict) else {}
    status = authority.get("resource_evidence_status")
    common = {
        "accelerator_applicability": "not_applicable",
        "dorado_invoked": False,
    }
    if status == "historical_unavailable":
        return {
            "evidence_status": "historical_unavailable",
            "receipt_schema": None,
            "receipt_id": None,
            "receipt_sha256": None,
            "run_attempt_id": None,
            "execution_invocation_id": None,
            "outcome": None,
            "admitted_cpu_threads": None,
            "observed_memory_peak_bytes": None,
            "observed_pids_peak": None,
            "gpu_index": None,
            "gpu_uuid": None,
            "admitted_vram_bytes": None,
            **common,
            "reason": (
                "No accepted producer resource-use receipt exists for this historical execution; "
                "scheduler and configuration fields are not execution evidence"
            ),
            "scheduler_gpu_assignment": job.assigned_gpu,
            "configured_dorado_device_ignored": params.get("dorado_device"),
        }
    if status != "accepted":
        raise OntNgsResultError("resource evidence status is invalid")
    digest = authority.get("resource_usage_receipt_sha256")
    receipts = _validated_resource_receipts(job)
    matches = [
        receipt
        for receipt in receipts
        if isinstance(receipt, dict) and receipt.get("receipt_sha256") == digest
    ]
    if len(matches) != 1:
        raise OntNgsResultError("accepted producer resource receipt is not unique")
    receipt = matches[0]
    execution = receipt.get("execution")
    admission = receipt.get("admission")
    observed = receipt.get("observed")
    accounting = observed.get("accounting") if isinstance(observed, dict) else None
    remote_observation = receipt.get("schema") == REMOTE_RESOURCE_USAGE_RECEIPT_SCHEMA
    invocation_id = execution.get("invocation_id") if isinstance(execution, dict) else None
    required_text = (
        receipt.get("schema"),
        receipt.get("admission_id"),
        receipt.get("run_attempt_id"),
    ) + (() if remote_observation else (invocation_id,))
    cpu_threads = admission.get("cpu_threads") if isinstance(admission, dict) else None
    gpu_index = admission.get("gpu_index") if isinstance(admission, dict) else None
    gpu_uuid = admission.get("gpu_uuid") if isinstance(admission, dict) else None
    memory_peak = accounting.get("sampled_tree_peak_rss_bytes" if remote_observation else "memory_peak_bytes") if isinstance(accounting, dict) else None
    pids_peak = accounting.get("sampled_peak_processes" if remote_observation else "pids_peak") if isinstance(accounting, dict) else None
    dispatch = receipt.get("dispatch", admission)
    if (
        receipt.get("schema") not in {RESOURCE_USAGE_RECEIPT_SCHEMA, RESOURCE_ASSIGNED_USAGE_RECEIPT_SCHEMA, REMOTE_RESOURCE_USAGE_RECEIPT_SCHEMA}
        or not isinstance(dispatch, Mapping)
        or dispatch.get("gpu_index") is not None
        or dispatch.get("gpu_uuid") is not None
        or receipt.get("complete") is not True
        or receipt.get("outcome") != "completed"
        or not all(isinstance(value, str) and value for value in required_text)
        or not isinstance(digest, str)
        or len(digest) != 64
        or type(cpu_threads) is not int
        or cpu_threads < 1
        or type(memory_peak) is not int
        or memory_peak < 0
        or type(pids_peak) is not int
        or pids_peak < 0
        or gpu_index is not None
        or gpu_uuid is not None
        or job.assigned_gpu is not None
        or params.get("dorado_device") is not None
    ):
        raise OntNgsResultError("accepted producer resource receipt is not CPU-only and complete")
    return {
        "evidence_status": "accepted",
        "receipt_schema": receipt["schema"],
        "receipt_id": receipt["admission_id"],
        "receipt_sha256": digest,
        "run_attempt_id": receipt["run_attempt_id"],
        "execution_invocation_id": invocation_id,
        "outcome": receipt["outcome"],
        "admitted_cpu_threads": cpu_threads,
        "observed_memory_peak_bytes": memory_peak,
        "observed_pids_peak": pids_peak,
        "gpu_index": None,
        "gpu_uuid": None,
        "admitted_vram_bytes": 0,
        **common,
        "reason": (
            "Accepted CPU-only remote subreaper observation; memory/PID peaks are sampled process-tree values, "
            "not hard cgroup/device containment evidence"
            if remote_observation else "Accepted CPU-only producer resource-use receipt"
        ),
        "scheduler_gpu_assignment": None,
        "configured_dorado_device_ignored": None,
    }


@lru_cache(maxsize=1)
def _result_contract_validator() -> Draft202012Validator:
    schema_path = Path(__file__).resolve().parents[3] / "schemas/ngs/ont_fastq_qc_result_v1.schema.json"
    try:
        schema = json.loads(schema_path.read_text(encoding="utf-8"))
        Draft202012Validator.check_schema(schema)
    except (OSError, json.JSONDecodeError) as exc:
        raise OntNgsResultError("ONT FASTQ-QC result schema is unavailable") from exc
    return Draft202012Validator(schema, format_checker=FormatChecker())


def _variant_interval_is_valid(variant: dict[str, Any], reference_length: int) -> bool:
    kind = variant["kind"]
    record_start = variant["record_start_1based"]
    record_end = variant["record_end_1based"]
    affected_start = variant["affected_start_1based"]
    affected_end = variant["affected_end_1based"]
    ref = variant["ref"]
    alt = variant["alt"]
    if (
        variant["normalization"] != "vcf_left_anchored_v1"
        or record_end != record_start + len(ref) - 1
        or record_end > reference_length
        or affected_start > reference_length
        or affected_end > reference_length
    ):
        return False
    if kind == "SNV":
        expected = ("reference_bases", record_start, record_end)
        return len(ref) == len(alt) == 1 and ref != alt and (
            variant["affected_interval_kind"], affected_start, affected_end
        ) == expected
    if kind == "MNV":
        expected = ("reference_bases", record_start, record_end)
        return len(ref) == len(alt) > 1 and ref != alt and (
            variant["affected_interval_kind"], affected_start, affected_end
        ) == expected
    if kind == "DEL":
        expected = ("reference_bases", record_start + len(alt), record_end)
        return len(ref) > len(alt) and ref.startswith(alt) and (
            variant["affected_interval_kind"], affected_start, affected_end
        ) == expected
    if kind == "INS":
        expected = ("between_bases", record_end, record_end)
        return len(alt) > len(ref) and alt.startswith(ref) and (
            variant["affected_interval_kind"], affected_start, affected_end
        ) == expected
    if kind == "COMPLEX":
        expected = ("reference_bases", record_start, record_end)
        return ref != alt and (
            variant["affected_interval_kind"], affected_start, affected_end
        ) == expected
    return False


def validate_ont_fastq_qc_result_contract(value: dict[str, Any]) -> None:
    errors = sorted(
        _result_contract_validator().iter_errors(value),
        key=lambda error: tuple(str(part) for part in error.absolute_path),
    )
    if errors:
        path = "/".join(str(part) for part in errors[0].absolute_path) or "root"
        raise OntNgsResultError(f"result schema is invalid at {path}: {errors[0].message}")

    authority = value["authority"]
    artifacts = value["artifacts"]
    present_count = sum(item["state"] == "present" for item in artifacts)
    unavailable_count = len(artifacts) - present_count
    pagination = value.get("pagination", {})
    for name, rows in (("artifacts", artifacts), ("variants", value["verification"]["variants"])):
        page = pagination.get(name)
        if page is not None:
            end = page["offset"] + page["count"]
            if (page["count"] != len(rows) or end > page["total"]
                    or page["next_offset"] != (end if end < page["total"] else None)):
                raise OntNgsResultError(f"{name} pagination is inconsistent")
    artifact_total = pagination.get("artifacts", {}).get("total", len(artifacts))
    complete_inventory = len(artifacts) == artifact_total
    if (
        authority["declared_artifact_count"] != artifact_total
        or authority["declared_artifact_count"] != authority["present_artifact_count"] + authority["unavailable_artifact_count"]
        or present_count > authority["present_artifact_count"]
        or unavailable_count > authority["unavailable_artifact_count"]
        or (complete_inventory and (authority["present_artifact_count"] != present_count or authority["unavailable_artifact_count"] != unavailable_count))
    ):
        raise OntNgsResultError("artifact counts are inconsistent")

    job_id = quote(value["job"]["id"], safe="")
    expected_artifact_prefix = f"/api/jobs/{job_id}/ngs-artifacts/"
    for artifact in artifacts:
        if artifact["state"] != "present":
            continue
        artifact_id = artifact.get("artifact_id")
        if (
            not isinstance(artifact_id, str)
            or artifact_id == artifact["sha256"]
            or artifact["url"] != expected_artifact_prefix + artifact_id
        ):
            raise OntNgsResultError("artifact URL is not bound to the exact Job and opaque artifact_id")

    histogram = value["read_length_histogram"]
    width = histogram["bin_width_bp"]
    bins = histogram["bins"]
    for index, histogram_bin in enumerate(bins):
        if (
            histogram_bin["start_bp"] != index * width
            or histogram_bin["end_bp_exclusive"] != (index + 1) * width
        ):
            raise OntNgsResultError("histogram bins are not canonical fixed_width_v1 bins")
    if sum(histogram_bin["read_count"] for histogram_bin in bins) != histogram["source_row_count"]:
        raise OntNgsResultError("histogram count does not equal its source row count")

    coverage = value["coverage"]
    coverage_points = coverage["points"]
    if any(
        current["reference"] != previous["reference"]
        or current["position_1based"] <= previous["position_1based"]
        for previous, current in zip(coverage_points, coverage_points[1:])
    ):
        raise OntNgsResultError("coverage order is invalid")
    expected_bucket_width = max(
        1,
        math.ceil(coverage["source_row_count"] / (coverage["maximum_point_count"] // 2)),
    )
    if coverage["bucket_width_rows"] != expected_bucket_width:
        raise OntNgsResultError("coverage bucket width is invalid")
    minimum_point = min(
        coverage_points,
        key=lambda item: (item["depth"], item["position_1based"]),
    )
    if (
        coverage["minimum_depth"] != minimum_point["depth"]
        or coverage["minimum_depth_position_1based"] != minimum_point["position_1based"]
    ):
        raise OntNgsResultError("coverage minimum is inconsistent with the envelope")

    summary = value["summary"]
    alignment = value["alignment"]
    verification_summary = value["verification"]["summary"]
    reference_name = summary["reference_name"]
    reference_length = summary["reference_length"]
    if (
        alignment["reference_name"] != reference_name
        or alignment["reference_length"] != reference_length
        or verification_summary["reference_name"] != reference_name
        or verification_summary["reference_length"] != reference_length
        or any(point["reference"] != reference_name for point in coverage_points)
        or any(
            session["reference_contig"] not in (None, reference_name)
            for session in value["alignment_sessions"]
            if session["mode"] == "primary"
        )
        or coverage["source_row_count"] != reference_length
    ):
        raise OntNgsResultError("reference identity is inconsistent across the result")

    variants = value["verification"]["variants"]
    if verification_summary["variant_count"] != pagination.get("variants", {}).get("total", len(variants)):
        raise OntNgsResultError("variant count is inconsistent")
    if any(not _variant_interval_is_valid(variant, reference_length) for variant in variants):
        raise OntNgsResultError("variant interval is invalid")

    ready = any(session["ready"] is True for session in value["alignment_sessions"])
    if authority["alignment_readiness"] != ("ready" if ready else "unavailable"):
        raise OntNgsResultError("alignment readiness is inconsistent")

    try:
        encoded = json.dumps(value, separators=(",", ":"), allow_nan=False).encode("utf-8")
    except (TypeError, ValueError) as exc:
        raise OntNgsResultError("result contains an unsupported or non-finite value") from exc
    if len(encoded) > 256 * 1024:
        raise OntNgsResultError("NGS result projection exceeds the response-size bound")


def _read_bytes(path: Path, label: str) -> bytes:
    try:
        handle = ngs_alignment_sessions._open_regular_file_no_symlinks(path)
        try:
            size_bytes = handle.seek(0, 2)
            handle.seek(0)
            if size_bytes < 1 or size_bytes > _MAX_TABLE_BYTES:
                raise OntNgsResultError(f"{label} exceeds the bounded result projection limit")
            raw = handle.read(_MAX_TABLE_BYTES + 1)
            if len(raw) != size_bytes:
                raise OntNgsResultError(f"{label} changed while it was read")
            return raw
        finally:
            handle.close()
    except OSError as exc:
        raise OntNgsResultError(f"{label} is unavailable") from exc


def _load_manifest(path: Path, **expected: Any) -> tuple[dict[str, Any], str]:
    raw = _read_bytes(path, path.name)
    manifest = load_sequence_qc_manifest(path, raw_bytes=raw, **expected)
    return manifest, hashlib.sha256(raw).hexdigest()


SITE_REVIEW_MIN_FRACTION = 0.10
SITE_REVIEW_MAX_ROWS = 256
_HOMOPOLYMER_MIN = 5


def _stat_cache_key(handle: Any, kind: str, extra: Any = None) -> tuple[Any, ...]:
    st = os.fstat(handle.fileno())
    return (kind, st.st_dev, st.st_ino, st.st_size, st.st_mtime_ns, st.st_ctime_ns, extra)


def _stat_cache_get(key: tuple[Any, ...]) -> Any | None:
    cached = _STAT_CACHE.get(key)
    if cached is not None:
        _STAT_CACHE.move_to_end(key)
        return copy.deepcopy(cached)
    return None


def _stat_cache_put(key: tuple[Any, ...], value: Any) -> None:
    _STAT_CACHE[key] = copy.deepcopy(value)
    _STAT_CACHE.move_to_end(key)
    while len(_STAT_CACHE) > _STAT_CACHE_MAX:
        _STAT_CACHE.popitem(last=False)


def _site_contexts(sequence: str, index: int, circular: bool) -> list[str]:
    """Sequence contexts that explain systematic nanopore disagreement at one base."""
    length = len(sequence)
    if not length:
        return []
    window = (sequence * 2) if circular else sequence

    def motif_hits(width: int, pattern: str) -> bool:
        for start in range(index - width + 1, index + 1):
            if start < 0 and not circular:
                continue
            begin = start % length if circular else start
            word = window[begin:begin + width]
            if len(word) == width and re.fullmatch(pattern, word):
                return True
        return False

    contexts = []
    if motif_hits(4, "GATC"):
        contexts.append("dam_gatc")
    if motif_hits(5, "CC[AT]GG"):
        contexts.append("dcm_ccwgg")
    base = sequence[index]
    if circular:
        run = 1
        step = 1
        while run < length and sequence[(index - step) % length] == base:
            run += 1
            step += 1
        step = 1
        while run < length and sequence[(index + step) % length] == base:
            run += 1
            step += 1
    else:
        left = index
        while left > 0 and sequence[left - 1] == base:
            left -= 1
        right = index
        while right < length - 1 and sequence[right + 1] == base:
            right += 1
        run = right - left + 1
    if run >= _HOMOPOLYMER_MIN:
        contexts.append(f"homopolymer_{base}{run}")
    return contexts


def _load_site_review(path: Path, *, circular: bool) -> dict[str, Any]:
    """Positions where at least 10% of reads disagree with the major allele or insert.

    Display evidence only; it does not change the verdict.
    Streams per_base_support.tsv without a 10 MB read-all cap and caches by file stat.
    """
    try:
        handle = ngs_alignment_sessions._open_regular_file_no_symlinks(path)
    except OSError as exc:
        raise OntNgsResultError(f"{path.name} is unavailable") from exc
    try:
        cache_key = _stat_cache_key(handle, "site_review", circular)
        cached = _stat_cache_get(cache_key)
        if cached is not None:
            return cached
        handle.seek(0)
        def _text_lines():
            for raw_line in handle:
                yield raw_line.decode("utf-8")
        reader = csv.DictReader(_text_lines(), delimiter="\t")
        seq_chars: list[str] = []
        candidates: list[tuple[int, int, str, str, int, float, float, float, float, int, int]] = []
        row_count = 0
        for index, row in enumerate(reader):
            try:
                depth = int(row["depth"])
                major = float(row["major_allele_fraction"])
                deletions = int(row["deletion_count"])
                insertions = int(row["insertion_count"])
                counts = {base: int(row[f"{base.lower()}_count"]) for base in "ACGT"}
                n_count = int(row.get("n_count") or 0)
                position = int(row["position_1based"])
            except (KeyError, TypeError, ValueError) as exc:
                raise OntNgsResultError("per-base support row is invalid") from exc
            reference_base = str(row.get("reference_base") or "N")[:1].upper()
            seq_chars.append(reference_base)
            row_count += 1
            if depth <= 0:
                continue
            disagreement = max(0.0, 1.0 - major)
            denom = max(depth, sum(counts.values()) + n_count + deletions)
            insertion_fraction = insertions / depth
            if disagreement < SITE_REVIEW_MIN_FRACTION and insertion_fraction < SITE_REVIEW_MIN_FRACTION:
                continue
            mismatches = sum(count for base, count in counts.items() if base != reference_base)
            if reference_base != "N":
                mismatches += n_count
            candidates.append((
                index,
                position,
                reference_base,
                str(row.get("consensus_base") or ""),
                depth,
                round(disagreement, 6),
                round(min(1.0, mismatches / denom), 6),
                round(min(1.0, deletions / denom), 6),
                round(insertion_fraction, 6),
                int(row.get("forward_depth") or 0),
                int(row.get("reverse_depth") or 0),
            ))
    except (UnicodeDecodeError, csv.Error) as exc:
        raise OntNgsResultError("per-base support table is invalid") from exc
    finally:
        handle.close()
    sequence = "".join(seq_chars)
    sites = [
        {
            "position_1based": position,
            "reference_base": reference_base,
            "consensus_base": consensus_base,
            "depth": depth,
            "disagreement_fraction": disagreement,
            "mismatch_fraction": mismatch_frac,
            "deletion_fraction": deletion_frac,
            "insertion_fraction": insertion_frac,
            "forward_depth": fwd_depth,
            "reverse_depth": rev_depth,
            "contexts": _site_contexts(sequence, index, circular),
        }
        for (
            index, position, reference_base, consensus_base, depth,
            disagreement, mismatch_frac, deletion_frac, insertion_frac,
            fwd_depth, rev_depth,
        ) in candidates
    ]
    sites.sort(key=lambda site: (-max(site["disagreement_fraction"], site["insertion_fraction"]), site["position_1based"]))
    motif_totals = {
        "dam_gatc": len(re.findall("(?=GATC)", sequence + (sequence[:3] if circular else ""))),
        "dcm_ccwgg": len(re.findall("(?=CC[AT]GG)", sequence + (sequence[:4] if circular else ""))),
    }
    result = {
        "method": "per_base_support_disagreement_v1",
        "min_fraction": SITE_REVIEW_MIN_FRACTION,
        "positions_evaluated": row_count,
        "site_count": len(sites),
        "motif_site_totals": motif_totals,
        "sites": sorted(sites[:SITE_REVIEW_MAX_ROWS], key=lambda site: site["position_1based"]),
    }
    _stat_cache_put(cache_key, result)
    return result


def _present_artifact(manifest: dict[str, Any], kind: str) -> dict[str, Any]:
    matches = [
        item for item in manifest.get("artifacts", [])
        if isinstance(item, dict) and item.get("kind") == kind and item.get("state") == "present"
    ]
    if len(matches) != 1 or matches[0].get("integrity_valid") is not True:
        raise OntNgsResultError(f"required result artifact is not uniquely integrity-valid: {kind}")
    return matches[0]


def _artifact_path(manifest_dir: Path, artifact: dict[str, Any]) -> Path:
    declared_path = artifact.get("declared_path")
    if not isinstance(declared_path, str) or not declared_path:
        raise OntNgsResultError("result artifact has no declared path")
    declared = Path(declared_path)
    if declared.is_absolute() or any(part in {"", ".", ".."} for part in declared.parts):
        raise OntNgsResultError("result artifact escapes its manifest directory")
    return manifest_dir.joinpath(*declared.parts)


def _metric_value(raw: str) -> int | float | str | bool:
    value = raw.strip()
    lowered = value.lower()
    if lowered == "true":
        return True
    if lowered == "false":
        return False
    try:
        parsed = int(value)
        return parsed
    except ValueError:
        pass
    try:
        parsed_float = float(value)
    except ValueError:
        return value
    if not math.isfinite(parsed_float):
        raise OntNgsResultError("result metric is not finite")
    return parsed_float


def _load_metric_table(
    path: Path,
    expected_keys: frozenset[str],
    *,
    optional_keys: frozenset[str] = frozenset(),
) -> dict[str, int | float | str | bool]:
    raw = _read_bytes(path, path.name)
    try:
        rows = list(csv.DictReader(raw.decode("utf-8").splitlines(), delimiter="\t"))
    except (UnicodeDecodeError, csv.Error) as exc:
        raise OntNgsResultError(f"result metric table is invalid: {path.name}") from exc
    metrics: dict[str, int | float | str | bool] = {}
    for row in rows:
        key = row.get("metric")
        value = row.get("value")
        if not isinstance(key, str) or not key or value is None or key in metrics:
            raise OntNgsResultError(f"result metric table has an invalid row: {path.name}")
        metrics[key] = _metric_value(value)
    actual_keys = frozenset(metrics)
    allowed_keys = expected_keys | optional_keys
    missing = sorted(expected_keys - actual_keys)
    unknown = sorted(actual_keys - allowed_keys)
    if missing or unknown:
        raise OntNgsResultError(
            f"result metric table contract mismatch: {path.name}; missing={missing}; unknown={unknown}"
        )
    return metrics


def _stream_table_rows(handle: Any, digest: Any | None = None):
    handle.seek(0)

    def lines():
        for raw in handle:
            if digest is not None:
                digest.update(raw)
            yield raw.decode("utf-8")

    return csv.DictReader(lines(), delimiter="\t")


def _envelope_points_from_depths(reference_name: str, depths: array.array) -> tuple[int, list[dict[str, Any]]]:
    row_count = len(depths)
    bucket_width = max(1, math.ceil(row_count / (_MAX_COVERAGE_POINTS // 2)))
    points: list[dict[str, Any]] = []
    for bucket_start in range(0, row_count, bucket_width):
        bucket_end = min(row_count, bucket_start + bucket_width)
        low_idx = high_idx = bucket_start
        low_val = high_val = depths[bucket_start]
        for idx in range(bucket_start + 1, bucket_end):
            val = depths[idx]
            if val < low_val:
                low_val = val
                low_idx = idx
            if val > high_val:
                high_val = val
                high_idx = idx
        if low_idx == high_idx:
            points.append({"reference": reference_name, "position_1based": low_idx + 1, "depth": int(low_val)})
        elif low_idx < high_idx:
            points.append({"reference": reference_name, "position_1based": low_idx + 1, "depth": int(low_val)})
            points.append({"reference": reference_name, "position_1based": high_idx + 1, "depth": int(high_val)})
        else:
            points.append({"reference": reference_name, "position_1based": high_idx + 1, "depth": int(high_val)})
            points.append({"reference": reference_name, "position_1based": low_idx + 1, "depth": int(low_val)})
    return bucket_width, points


def _load_coverage(
    path: Path,
    *,
    construction_attestation: dict[str, Any] | None = None,
    construction_validated_at: datetime | None = None,
) -> dict[str, Any]:
    """Single-pass coverage envelope projection with stat-keyed cache (two-pass fallback > 2M rows)."""
    handle = ngs_alignment_sessions._open_regular_file_no_symlinks(path)
    try:
        cache_key = _stat_cache_key(handle, "coverage")
        cached = _stat_cache_get(cache_key)
        if cached is not None:
            projection, source_digest = cached["projection"], cached["source_digest"]
            row_count = int(projection["source_row_count"])
        else:
            first_digest = hashlib.sha256()
            reference_name = None
            row_count = 0
            minimum_point = None
            depths: array.array | None = array.array("I")
            for index, row in enumerate(_stream_table_rows(handle, first_digest)):
                reference = row.get("reference")
                position = int(str(row.get("position") or ""))
                depth = int(str(row.get("depth") or ""))
                if not reference or position != index + 1 or depth < 0 or (reference_name is not None and reference != reference_name):
                    raise ValueError("invalid coverage row")
                reference_name = reference
                row_count += 1
                if minimum_point is None or depth < minimum_point["depth"]:
                    minimum_point = {"reference": reference, "position_1based": position, "depth": depth}
                if depths is not None:
                    if row_count <= _SINGLE_PASS_ROW_LIMIT and depth <= 0xFFFFFFFF:
                        depths.append(depth)
                    else:
                        depths = None
            if minimum_point is None or reference_name is None:
                raise OntNgsResultError("coverage table is empty")
            source_digest = first_digest.hexdigest()
            if depths is not None:
                bucket_width, points = _envelope_points_from_depths(reference_name, depths)
            else:
                bucket_width = max(1, math.ceil(row_count / (_MAX_COVERAGE_POINTS // 2)))
                points = []
                low = high = None
                second_count = 0
                for index, row in enumerate(_stream_table_rows(handle, None)):
                    point = {"reference": row["reference"], "position_1based": int(row["position"]), "depth": int(row["depth"])}
                    if index % bucket_width == 0:
                        if low is not None:
                            points.extend(sorted({low["position_1based"]: low, high["position_1based"]: high}.values(), key=lambda item: item["position_1based"]))
                        low = high = point
                    else:
                        if point["depth"] < low["depth"]:
                            low = point
                        if point["depth"] > high["depth"]:
                            high = point
                    second_count += 1
                if low is not None:
                    points.extend(sorted({low["position_1based"]: low, high["position_1based"]: high}.values(), key=lambda item: item["position_1based"]))
                if second_count != row_count:
                    raise OntNgsResultError("coverage table changed while it was read")
            projection = {
                "method": "minmax_envelope_v1",
                "source_row_count": row_count,
                "maximum_point_count": _MAX_COVERAGE_POINTS,
                "bucket_width_rows": bucket_width,
                "minimum_depth": int(minimum_point["depth"]),
                "minimum_depth_position_1based": int(minimum_point["position_1based"]),
                "depth_basis": "samtools_depth_aa_default_filters_excludes_deletions_v1",
                "depth_unit": "base_covering_alignment_records",
                "tie_breaking": "minimum:earliest_position;maximum:earliest_position",
                "endpoint_policy": "natural_bucket_extrema_only",
                "circular_policy": "linearized_1based_reference_order_no_wrap",
                "points": points,
            }
            _stat_cache_put(cache_key, {"projection": projection, "source_digest": source_digest})
    except (UnicodeDecodeError, csv.Error, ValueError, KeyError) as exc:
        raise OntNgsResultError("coverage table is invalid") from exc
    finally:
        handle.close()
    if construction_attestation is None and construction_validated_at is not None:
        normalized = (
            construction_validated_at
            if construction_validated_at.tzinfo is not None
            else construction_validated_at.replace(tzinfo=timezone.utc)
        )
        construction_attestation = {
            "projection_sha256": hashlib.sha256(
                json.dumps(
                    projection,
                    ensure_ascii=False,
                    sort_keys=True,
                    separators=(",", ":"),
                ).encode("utf-8")
            ).hexdigest(),
            "source_row_count": row_count,
            "source_rows_sha256": source_digest,
            "validated_at": normalized.astimezone(timezone.utc).isoformat().replace("+00:00", "Z"),
            "validator": "bms.ngs.fastq-qc-result-construction-validator.v1",
        }
    if construction_attestation is not None:
        expected_keys = {
            "projection_sha256",
            "source_row_count",
            "source_rows_sha256",
            "validated_at",
            "validator",
        }
        if set(construction_attestation) != expected_keys:
            raise OntNgsResultError("coverage construction attestation keys are invalid")
        source_rows_sha256 = source_digest
        if (
            construction_attestation.get("validator") != "bms.ngs.fastq-qc-result-construction-validator.v1"
            or construction_attestation.get("source_rows_sha256") != source_rows_sha256
            or construction_attestation.get("source_row_count") != row_count
            or not isinstance(construction_attestation.get("validated_at"), str)
            or not re.fullmatch(r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(?:\.\d+)?Z", construction_attestation["validated_at"])
        ):
            raise OntNgsResultError("coverage construction attestation is inconsistent")
        projection_sha256 = hashlib.sha256(
            json.dumps(projection, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")
        ).hexdigest()
        if construction_attestation.get("projection_sha256") != projection_sha256:
            raise OntNgsResultError("coverage construction projection digest mismatch")
        projection["construction_attestation"] = dict(construction_attestation)
    return projection


def _load_read_length_histogram(path: Path) -> dict[str, Any]:
    """Single-pass read-length histogram with stat-keyed cache (two-pass fallback > 2M reads)."""
    handle = ngs_alignment_sessions._open_regular_file_no_symlinks(path)
    try:
        cache_key = _stat_cache_key(handle, "read_lengths")
        cached = _stat_cache_get(cache_key)
        if cached is not None:
            return cached
        maximum = 0
        row_count = 0
        lengths: array.array | None = array.array("I")
        for row in _stream_table_rows(handle, None):
            length = int(str(row.get("length_bp") or ""))
            if length < 0:
                raise ValueError("negative read length")
            if length > maximum:
                maximum = length
            row_count += 1
            if lengths is not None:
                if row_count <= _SINGLE_PASS_ROW_LIMIT and length <= 0xFFFFFFFF:
                    lengths.append(length)
                else:
                    lengths = None
        width = max(1, math.ceil((maximum + 1) / _READ_LENGTH_BIN_COUNT))
        counts = [0] * _READ_LENGTH_BIN_COUNT
        if lengths is not None:
            last_bin = _READ_LENGTH_BIN_COUNT - 1
            for length in lengths:
                b = length // width
                counts[b if b < last_bin else last_bin] += 1
        else:
            second_count = 0
            for row in _stream_table_rows(handle, None):
                length = int(row["length_bp"])
                if length < 0:
                    raise ValueError("negative read length")
                counts[min(length // width, _READ_LENGTH_BIN_COUNT - 1)] += 1
                second_count += 1
            if second_count != row_count:
                raise OntNgsResultError("read-length table changed while it was read")
        result = {
            "method": "fixed_width_v1", "source_row_count": row_count, "bin_width_bp": width,
            "bins": [{"start_bp": index * width, "end_bp_exclusive": (index + 1) * width, "read_count": count}
                     for index, count in enumerate(counts)],
        }
        _stat_cache_put(cache_key, result)
        return result
    except (UnicodeDecodeError, csv.Error, ValueError, KeyError) as exc:
        raise OntNgsResultError("read-length table is invalid") from exc
    finally:
        handle.close()


# --- Contract A: Authoritative Backend Methylation & Multimer Summaries ---

_MOD_CODE_INFO: dict[str, tuple[str, str]] = {
    "a": ("6mA", "A"),
    "m": ("5mC", "C"),
    "h": ("5hmC", "C"),
    "f": ("5fC", "C"),
    "c": ("5caC", "C"),
    "21839": ("4mC", "C"),
    "17802": ("pseU", "U"),
    "17596": ("inosine", "A"),
    "69426": ("2OmeA", "A"),
    "19228": ("2OmeC", "C"),
    "19229": ("2OmeG", "G"),
    "19227": ("2OmeU", "U"),
    "g": ("5hmU", "T"),
    "e": ("5fU", "T"),
    "b": ("5caU", "T"),
    "o": ("8oxoG", "G"),
}

_LABEL_TO_MOD_CODE: dict[str, str] = {
    "6mA": "a",
    "m6A": "a",
    "5mC": "m",
    "m5C": "m",
    "5hmC": "h",
    "5fC": "f",
    "5caC": "c",
    "4mC": "21839",
    "pseU": "17802",
    "inosine": "17596",
    "2OmeA": "69426",
    "2OmeC": "19228",
    "2OmeG": "19229",
    "2OmeU": "19227",
}

_METHYLATION_MOTIF_SPECS: tuple[tuple[str, str, str, str, int, int], ...] = (
    ("GATC", "Dam", "a", "GATC", 1, 2),
    ("CCWGG", "Dcm", "m", "CC[AT]GG", 1, 3),
)


def _describe_mod_code(code: str, fallback_base: str = "N") -> tuple[str, str]:
    if code in _MOD_CODE_INFO:
        return _MOD_CODE_INFO[code]
    return (code, fallback_base)


def _read_single_contig_fasta_sequence(root: Path) -> str | None:
    for candidate in (
        root / "align" / "reference.fasta",
        root / "fastq_qc" / "reference.fasta",
    ):
        if not candidate.is_file():
            continue
        try:
            handle = ngs_alignment_sessions._open_regular_file_no_symlinks(candidate)
        except OSError:
            continue
        try:
            st = os.fstat(handle.fileno())
            if st.st_size <= 0 or st.st_size > 2_000_000:
                continue
            records = 0
            parts: list[str] = []
            for raw in handle:
                line = raw.decode("utf-8", errors="replace").strip()
                if not line:
                    continue
                if line.startswith(">"):
                    records += 1
                    if records > 1:
                        return None
                    continue
                parts.append(line.upper().replace("U", "T"))
            if records == 1 and parts:
                return "".join(parts)
        except OSError:
            continue
        finally:
            handle.close()
    return None


def _bound_methylation_positions(positions: list[dict[str, Any]], max_positions: int) -> list[dict[str, Any]]:
    if max_positions <= 0:
        return []
    if len(positions) <= max_positions:
        return positions
    # Evenly bin positions while preserving contig/strand/code weighted mean percent_modified
    step = math.ceil(len(positions) / max_positions)
    binned: list[dict[str, Any]] = []
    for start in range(0, len(positions), step):
        chunk = positions[start:start + step]
        cov_sum = sum(int(item["valid_cov"]) for item in chunk)
        if cov_sum > 0:
            weighted = sum(float(item["percent_modified"]) * int(item["valid_cov"]) for item in chunk) / cov_sum
        else:
            weighted = sum(float(item["percent_modified"]) for item in chunk) / len(chunk)
        anchor = chunk[len(chunk) // 2]
        binned.append({
            "contig": anchor["contig"],
            "pos_1based": int(anchor["pos_1based"]),
            "strand": anchor["strand"],
            "code": anchor["code"],
            "valid_cov": cov_sum,
            "percent_modified": round(min(100.0, max(0.0, weighted)), 4),
        })
    return binned[:max_positions]


def build_methylation_summary(
    root: Path,
    *,
    reference_topology: str = "linear",
    reference_sequence: str | None = None,
    max_positions: int = 5000,
) -> dict[str, Any]:
    """Build Contract A methylation_summary from modkit bedMethyl or read_report.json.

    Includes ALL Dorado modification codes present (never filtered to {a, m}) and
    circular origin-spanning Dam/Dcm motif sites when reference_topology == 'circular'.
    """
    topology = "circular" if str(reference_topology).strip().lower() == "circular" else "linear"
    bed_path = root / "methylation" / "methylation.bed"
    if bed_path.is_file():
        try:
            handle = ngs_alignment_sessions._open_regular_file_no_symlinks(bed_path)
        except OSError:
            handle = None
        if handle is not None:
            try:
                seq_sig = hashlib.sha256(reference_sequence.encode("ascii", errors="ignore")).hexdigest()[:16] if reference_sequence else ""
                cache_key = _stat_cache_key(handle, "methylation_bed", (topology, max_positions, seq_sig))
                cached = _stat_cache_get(cache_key)
                if cached is not None:
                    return cached
                code_totals: dict[str, dict[str, Any]] = defaultdict(lambda: {
                    "valid_cov": 0,
                    "n_mod": 0,
                    "plus_cov": 0,
                    "plus_mod": 0,
                    "minus_cov": 0,
                    "minus_mod": 0,
                })
                site_lookup: dict[tuple[int, str, str], tuple[int, float]] = {}
                raw_positions: list[dict[str, Any]] = []
                handle.seek(0)
                for raw_line in handle:
                    line = raw_line.decode("utf-8", errors="replace").strip()
                    if not line or line.startswith("#") or line.startswith("track"):
                        continue
                    fields = line.split("\t")
                    if len(fields) < 12:
                        continue
                    try:
                        contig = fields[0]
                        pos_1based = int(fields[1]) + 1
                        code = fields[3].strip()
                        strand = fields[5].strip()
                        valid_cov = int(fields[9])
                        pct_mod = float(fields[10])
                        n_mod = int(fields[11])
                    except (ValueError, IndexError):
                        continue
                    if not contig or not code or strand not in {"+", "-"} or valid_cov < 0:
                        continue
                    pct_clamped = round(min(100.0, max(0.0, pct_mod)), 4)
                    bucket = code_totals[code]
                    bucket["valid_cov"] += valid_cov
                    bucket["n_mod"] += max(0, n_mod)
                    if strand == "+":
                        bucket["plus_cov"] += valid_cov
                        bucket["plus_mod"] += max(0, n_mod)
                    else:
                        bucket["minus_cov"] += valid_cov
                        bucket["minus_mod"] += max(0, n_mod)
                    site_lookup[(pos_1based, strand, code)] = (valid_cov, pct_clamped)
                    raw_positions.append({
                        "contig": contig,
                        "pos_1based": pos_1based,
                        "strand": strand,
                        "code": code,
                        "valid_cov": valid_cov,
                        "percent_modified": pct_clamped,
                    })
                codes_out: list[dict[str, Any]] = []
                for code in sorted(code_totals):
                    stats = code_totals[code]
                    label, canon_base = _describe_mod_code(code)
                    vc = int(stats["valid_cov"])
                    nm = int(stats["n_mod"])
                    mean_pct = round(min(100.0, (100.0 * nm / vc)), 4) if vc > 0 else 0.0
                    strands: dict[str, float] = {}
                    if stats["plus_cov"] > 0:
                        strands["plus"] = round(min(100.0, (100.0 * stats["plus_mod"] / stats["plus_cov"])), 4)
                    if stats["minus_cov"] > 0:
                        strands["minus"] = round(min(100.0, (100.0 * stats["minus_mod"] / stats["minus_cov"])), 4)
                    codes_out.append({
                        "code": code,
                        "label": label,
                        "canonical_base": canon_base,
                        "total_valid_cov": vc,
                        "modified_calls": nm,
                        "mean_percent_modified": mean_pct,
                        "strands": strands,
                    })
                seq = reference_sequence or _read_single_contig_fasta_sequence(root)
                motifs_out: list[dict[str, Any]] = []
                if seq:
                    seq_len = len(seq)
                    is_circ = topology == "circular"
                    for motif_label, motif_name, motif_code, pattern, plus_off, minus_off in _METHYLATION_MOTIF_SPECS:
                        motif_width = len(motif_label)
                        search_seq = (seq + seq[:motif_width - 1]) if is_circ and seq_len >= motif_width else seq
                        site_count = 0
                        origin_spanning = 0
                        covered_sites = 0
                        cov_weighted_sum = 0.0
                        cov_total = 0
                        for match in re.finditer(f"(?={pattern})", search_seq):
                            start = match.start()
                            if start >= seq_len:
                                continue
                            site_count += 1
                            if is_circ and start + motif_width > seq_len:
                                origin_spanning += 1
                            plus_pos = ((start + plus_off) % seq_len) + 1
                            minus_pos = ((start + minus_off) % seq_len) + 1
                            site_covered = False
                            for pos_1b, st_char in ((plus_pos, "+"), (minus_pos, "-")):
                                obs = site_lookup.get((pos_1b, st_char, motif_code))
                                if obs is not None and obs[0] > 0:
                                    site_covered = True
                                    cov_total += obs[0]
                                    cov_weighted_sum += obs[0] * obs[1]
                            if site_covered:
                                covered_sites += 1
                        motifs_out.append({
                            "motif": motif_label,
                            "name": motif_name,
                            "code": motif_code,
                            "site_count": site_count,
                            "covered_sites": covered_sites,
                            "mean_percent_modified": round(min(100.0, cov_weighted_sum / cov_total), 4) if cov_total > 0 else 0.0,
                            "origin_spanning_sites": origin_spanning,
                        })
                raw_positions.sort(key=lambda item: (item["contig"], item["pos_1based"], item["strand"], item["code"]))
                result = {
                    "source_mode": "modkit_pileup",
                    "reference_topology": topology,
                    "codes": codes_out,
                    "motifs": motifs_out,
                    "positions": _bound_methylation_positions(raw_positions, max_positions),
                }
                _stat_cache_put(cache_key, result)
                return result
            finally:
                handle.close()

    for report_rel in (Path("align") / "read_report.json", Path("basecall") / "read_report.json"):
        report_path = root / report_rel
        if not report_path.is_file():
            continue
        try:
            handle = ngs_alignment_sessions._open_regular_file_no_symlinks(report_path)
        except OSError:
            continue
        try:
            cache_key = _stat_cache_key(handle, "methylation_read_report", topology)
            cached = _stat_cache_get(cache_key)
            if cached is not None:
                return cached
            payload = json.loads(handle.read().decode("utf-8"))
        except (OSError, UnicodeDecodeError, json.JSONDecodeError):
            continue
        finally:
            handle.close()
        mods = payload.get("modifications") if isinstance(payload, dict) else None
        by_code = mods.get("by_code") if isinstance(mods, dict) else None
        if isinstance(by_code, list) and by_code:
            codes_out = []
            for row in by_code:
                if not isinstance(row, dict):
                    continue
                raw_code = str(row.get("code") or "").strip()
                if not raw_code:
                    continue
                canon_base = "N"
                label = raw_code
                if "+" in raw_code:
                    canon_base, label = raw_code.split("+", 1)
                elif "-" in raw_code:
                    canon_base, label = raw_code.split("-", 1)
                mod_code = _LABEL_TO_MOD_CODE.get(label, label)
                called = max(0, int(row.get("called_sites") or 0))
                modified = max(0, int(row.get("modified_sites") or 0))
                frac = float(row.get("modified_fraction") or 0.0)
                codes_out.append({
                    "code": mod_code,
                    "label": label,
                    "canonical_base": canon_base,
                    "total_valid_cov": called,
                    "modified_calls": modified,
                    "mean_percent_modified": round(min(100.0, max(0.0, frac * 100.0)), 4),
                    "strands": {},
                })
            motifs_out = []
            raw_motifs = mods.get("motifs") if isinstance(mods, dict) else None
            if isinstance(raw_motifs, list):
                for mrow in raw_motifs:
                    if not isinstance(mrow, dict):
                        continue
                    motif_label = str(mrow.get("motif") or "").strip()
                    if not motif_label:
                        continue
                    raw_mc = str(mrow.get("code") or "").strip()
                    m_label = raw_mc.split("+", 1)[-1] if "+" in raw_mc else raw_mc
                    m_code = _LABEL_TO_MOD_CODE.get(m_label, m_label or "unknown")
                    m_called = max(0, int(mrow.get("called_sites") or 0))
                    m_frac = float(mrow.get("modified_fraction") or 0.0)
                    motifs_out.append({
                        "motif": motif_label,
                        "name": str(mrow.get("name") or motif_label),
                        "code": m_code,
                        "site_count": m_called,
                        "covered_sites": m_called,
                        "mean_percent_modified": round(min(100.0, max(0.0, m_frac * 100.0)), 4),
                        "origin_spanning_sites": 0,
                    })
            result = {
                "source_mode": "read_report",
                "reference_topology": topology,
                "codes": codes_out,
                "motifs": motifs_out,
                "positions": [],
            }
            _stat_cache_put(cache_key, result)
            return result

    return {
        "source_mode": "unavailable",
        "reference_topology": topology,
        "codes": [],
        "motifs": [],
        "positions": [],
    }


def _multimer_bin_category(start_bp: int, end_bp: int, reference_length_bp: int | None) -> str:
    if reference_length_bp is None or reference_length_bp <= 0:
        return "unclassified"
    midpoint = 0.5 * (start_bp + end_bp)
    ratio = midpoint / float(reference_length_bp)
    if ratio < 0.75:
        return "sub_monomer"
    if ratio < 1.5:
        return "monomer_band"
    if ratio < 2.5:
        return "dimer_band"
    return "multimer_band"


def _read_dimer_split_fraction_from_root(root: Path, verification: Mapping[str, Any] | None) -> tuple[bool, float | None]:
    for rel in (
        Path("multimer_qc") / "dimer_breakpoint_call.tsv",
        Path("dimer_qc") / "dimer_breakpoint_call.tsv",
    ):
        bp_path = root / rel
        if not bp_path.is_file():
            continue
        try:
            handle = ngs_alignment_sessions._open_regular_file_no_symlinks(bp_path)
        except OSError:
            continue
        try:
            rows = list(csv.DictReader(handle.read().decode("utf-8").splitlines(), delimiter="\t"))
        except (OSError, UnicodeDecodeError, csv.Error):
            continue
        finally:
            handle.close()
        if rows:
            row = rows[0]
            try:
                aligned_dimers = int(float(row.get("aligned_dimer_reads") or 0))
                non_boundary = int(float(row.get("non_boundary_split_reads") or 0))
                if aligned_dimers > 0:
                    return True, round(min(1.0, max(0.0, non_boundary / aligned_dimers)), 6)
                return True, 0.0
            except ValueError:
                return True, None
    checks = verification.get("checks") if isinstance(verification, Mapping) else None
    topo = checks.get("topology") if isinstance(checks, Mapping) else None
    metrics = topo.get("metrics") if isinstance(topo, Mapping) else None
    if isinstance(metrics, Mapping) and "aligned_dimer_reads" in metrics and "non_boundary_split_reads" in metrics:
        try:
            aligned_dimers = int(metrics["aligned_dimer_reads"] or 0)
            non_boundary = int(metrics["non_boundary_split_reads"] or 0)
            if aligned_dimers > 0:
                return True, round(min(1.0, max(0.0, non_boundary / aligned_dimers)), 6)
            return True, 0.0
        except (TypeError, ValueError):
            return True, None
    return False, None


def build_multimer_summary(
    root: Path,
    *,
    histogram: Mapping[str, Any] | None,
    reference_length_bp: int | None,
    verification: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """Build Contract A multimer_summary separating sub_monomer from monomer_band and bounding dimer_split_fraction to [0, 1]."""
    ref_len = int(reference_length_bp) if isinstance(reference_length_bp, int) and reference_length_bp > 0 else None
    has_dimer_qc, split_fraction = _read_dimer_split_fraction_from_root(root, verification)
    raw_bins = histogram.get("bins") if isinstance(histogram, Mapping) else None
    bins_out: list[dict[str, Any]] = []
    total_reads = 0
    if isinstance(raw_bins, list):
        for raw_bin in raw_bins:
            if not isinstance(raw_bin, Mapping):
                continue
            start_bp = max(0, int(raw_bin.get("start_bp") or 0))
            end_bp = max(start_bp, int(raw_bin.get("end_bp_exclusive", raw_bin.get("end_bp", start_bp)) or start_bp))
            count = max(0, int(raw_bin.get("read_count", raw_bin.get("count", 0)) or 0))
            total_reads += count
            bins_out.append({
                "start_bp": start_bp,
                "end_bp": end_bp,
                "count": count,
                "category": _multimer_bin_category(start_bp, end_bp, ref_len),
            })
    if has_dimer_qc:
        source_mode = "dimer_qc"
    elif bins_out:
        source_mode = "read_lengths"
    else:
        source_mode = "unavailable"
    return {
        "source_mode": source_mode,
        "reference_length_bp": ref_len,
        "bins": bins_out,
        "dimer_split_fraction": split_fraction,
        "total_reads": total_reads,
    }


def _stages(job: Job) -> list[dict[str, Any]]:
    completed = set(job.completed_stages or [])
    outputs = job.stage_outputs if isinstance(job.stage_outputs, dict) else {}
    provenance = job.provenance if isinstance(job.provenance, dict) else {}
    terminal_states = provenance.get("stage_terminal_states")
    terminal_states = terminal_states if isinstance(terminal_states, dict) else {}
    result = []
    for stage in _REQUIRED_STAGES:
        terminal = terminal_states.get(stage)
        terminal = terminal if isinstance(terminal, dict) else {}
        terminal_outputs = terminal.get("outputs")
        effective_outputs = outputs.get(stage) if isinstance(outputs.get(stage), list) else terminal_outputs
        status = "complete" if stage in completed or terminal.get("status") == "complete" else "missing"
        output_count = len(effective_outputs) if isinstance(effective_outputs, list) else 0
        result.append({"stage": stage, "status": status, "output_count": output_count})
    return result


def _verification_projection(verification_manifest: dict[str, Any]) -> dict[str, Any]:
    try:
        return project_verification_manifest(verification_manifest)
    except OntNgsDecisionProjectionError as exc:
        raise OntNgsResultError("construct-verification decision projection is invalid") from exc


def _build_file_projection(job: Job, *, preloaded_manifests: Mapping[str, tuple[dict[str, Any], str]] | None = None, **pagination) -> dict[str, Any]:
    """Pin one result-root inode across the complete reopen projection."""

    root = resolve_persisted_job_result_root(job)
    flags = (
        os.O_RDONLY
        | getattr(os, "O_DIRECTORY", 0)
        | getattr(os, "O_CLOEXEC", 0)
        | getattr(os, "O_NOFOLLOW", 0)
    )
    try:
        descriptor = os.open(root, flags)
    except OSError as exc:
        raise OntNgsResultError("persisted result root could not be pinned") from exc
    try:
        identity = os.fstat(descriptor)
        if not stat.S_ISDIR(identity.st_mode):
            raise OntNgsResultError("persisted result root is not a directory")
        extra = {"preloaded_manifests": preloaded_manifests} if preloaded_manifests is not None else {}
        return _build_file_projection_from_pinned_root(job, Path(f"/proc/self/fd/{descriptor}"), **extra, **pagination)
    finally:
        os.close(descriptor)


def _page_result_collections(projection: dict[str, Any], *, variant_offset: int = 0, artifact_offset: int = 0, page_size: int = 64, collection: str = "all") -> dict[str, Any]:
    """Response limits bound a page, never the underlying scientific result."""
    if not 0 <= page_size <= 256 or min(variant_offset, artifact_offset) < 0 or collection not in {"all", "variants", "artifacts"}:
        raise OntNgsResultError("invalid result pagination")
    collections = {"variants": projection["verification"]["variants"], "artifacts": projection["artifacts"]}
    offsets = {"variants": variant_offset, "artifacts": artifact_offset}
    if any(offsets[name] > len(rows) for name, rows in collections.items()):
        raise OntNgsResultError("result page offset exceeds its collection")
    result = {**projection, "verification": dict(projection["verification"])}
    if isinstance(projection.get("methylation_summary"), dict):
        result["methylation_summary"] = dict(projection["methylation_summary"])
    counts = {name: min(page_size, len(rows) - offsets[name]) if collection in ("all", name) else 0 for name, rows in collections.items()}
    while True:
        result["pagination"] = {}
        for name, rows in collections.items():
            start, count = offsets[name], counts[name]
            end = start + count
            page = rows[start:end]
            if name == "variants":
                result["verification"]["variants"] = page
            else:
                result[name] = page
            result["pagination"][name] = {"offset": start, "count": count, "total": len(rows), "next_offset": end if end < len(rows) else None}
        if len(json.dumps(result, separators=(",", ":"), allow_nan=False).encode("utf-8")) <= 256 * 1024:
            return result
        meth = result.get("methylation_summary")
        if isinstance(meth, dict) and isinstance(meth.get("positions"), list) and len(meth["positions"]) > 64:
            meth["positions"] = _bound_methylation_positions(meth["positions"], len(meth["positions"]) // 2)
            continue
        reducible = [name for name, count in counts.items() if count > 1]
        if not reducible:
            if isinstance(meth, dict) and isinstance(meth.get("positions"), list) and meth["positions"]:
                meth["positions"] = []
                continue
            raise OntNgsResultError("result detail exceeds a response page; request page_size=0 for the summary and download native artifacts")
        name = max(reducible, key=lambda item: len(json.dumps(result["verification"]["variants"] if item == "variants" else result[item])))
        counts[name] = max(1, counts[name] // 2)


def _build_file_projection_from_pinned_root(job: Job, root: Path, *, preloaded_manifests: Mapping[str, tuple[dict[str, Any], str]] | None = None, **pagination) -> dict[str, Any]:
    try:
        canonical_fastq = is_ont_fastq_qc_job(job)
    except OntNgsCompletionError as exc:
        raise OntNgsResultError(str(exc)) from exc
    if not canonical_fastq:
        raise OntNgsResultError("job is not an ONT FASTQ-QC result owner")
    fastq_dir = root / "fastq_qc"
    verification_dir = root / "verification"
    params = job.params if isinstance(job.params, dict) else {}

    preloaded = preloaded_manifests or {}
    if "fastq_qc" in preloaded:
        fastq_manifest, fastq_digest = preloaded["fastq_qc"]
    else:
        fastq_manifest, fastq_digest = _load_manifest(
            fastq_dir / "qc_manifest.json",
            expected_job_id=str(job.id),
            expected_workflow_id="ont_fastq_qc",
            expected_input_mode="fastq",
            expected_analysis_status="completed",
        )
    if "verification" in preloaded:
        verification_manifest, verification_digest = preloaded["verification"]
    else:
        verification_manifest, verification_digest = _load_manifest(verification_dir / "qc_manifest.json")
    if verification_manifest.get("schema") != VERIFICATION_SCHEMA:
        raise OntNgsResultError("construct-verification manifest schema is invalid")

    summary = _load_metric_table(
        _artifact_path(fastq_dir, _present_artifact(fastq_manifest, "summary")),
        _SUMMARY_METRIC_KEYS,
        optional_keys=_OPTIONAL_METRIC_KEYS,
    )
    alignment = _load_metric_table(
        _artifact_path(fastq_dir, _present_artifact(fastq_manifest, "alignment_stats")),
        _ALIGNMENT_METRIC_KEYS,
        optional_keys=_OPTIONAL_METRIC_KEYS,
    )
    coverage = _load_coverage(
        _artifact_path(fastq_dir, _present_artifact(fastq_manifest, "coverage")),
        construction_validated_at=job.completed_at,
    )
    histogram = _load_read_length_histogram(
        _artifact_path(fastq_dir, _present_artifact(fastq_manifest, "read_lengths"))
    )

    expected_reference = fastq_manifest.get("reference")
    verification_summary = verification_manifest.get("summary")
    if not isinstance(expected_reference, dict) or not isinstance(verification_summary, dict):
        raise OntNgsResultError("result reference summary is incomplete")
    if (
        verification_summary.get("reference_name") != expected_reference.get("name")
        or verification_summary.get("reference_length") != expected_reference.get("length")
    ):
        raise OntNgsResultError("FASTQ-QC and verification reference identities disagree")
    manifest_reference_sha256 = expected_reference.get("expected_sha256")
    persisted_reference_sha256 = params.get("reference_sequence_sha256")
    source_input_path = params.get("fastq_path")
    if (
        not isinstance(manifest_reference_sha256, str)
        or manifest_reference_sha256 != persisted_reference_sha256
        or not isinstance(source_input_path, str)
        or not source_input_path
    ):
        raise OntNgsResultError("FASTQ-QC manifest authority disagrees with persisted job authority")
    verification_inputs = verification_manifest.get("inputs")
    source_reads = verification_inputs.get("source_reads") if isinstance(verification_inputs, dict) else None
    source_fastq_sha256 = source_reads.get("sha256") if isinstance(source_reads, dict) else None
    if (
        not isinstance(source_fastq_sha256, str)
        or len(source_fastq_sha256) != 64
        or any(character not in "0123456789abcdef" for character in source_fastq_sha256)
    ):
        raise OntNgsResultError("construct verification source FASTQ authority is invalid")

    provenance = job.provenance if isinstance(job.provenance, dict) else {}
    integrity = provenance.get("result_integrity")
    inventory = integrity.get("artifacts") if isinstance(integrity, dict) else None
    package_internal = ngs_alignment_sessions.build_ngs_package_artifacts(
        str(job.id),
        source_reference_sha256=manifest_reference_sha256,
        workflow_id="ont_fastq_qc",
        input_mode="fastq",
        source_input_path=source_input_path,
        published_artifacts=inventory,
        job_output_dir=root,
        pinned_root_descriptor=True,
    )
    package_artifacts = [
        {key: value for key, value in descriptor.items() if key not in {"_path", "relative_path"}}
        for descriptor in package_internal
    ]
    try:
        package_authority = canonical_ngs_package_authority(package_artifacts)
    except OntNgsCompletionError as exc:
        raise OntNgsResultError("NGS package authority is invalid") from exc
    persisted_package_authority = _require_persisted_package_authority(
        job,
        package_authority,
        sequence_qc_manifest_sha256=fastq_digest,
        construct_verification_manifest_sha256=verification_digest,
        reference_sequence_sha256=manifest_reference_sha256,
        source_fastq_sha256=source_fastq_sha256,
    )
    try:
        governed_alignment_sessions = ngs_alignment_sessions.build_alignment_sessions(
            str(job.id),
            source_reference_sha256=manifest_reference_sha256,
            package_artifact_set_sha256=package_authority["artifact_set_sha256"],
            workflow_id="ont_fastq_qc",
            input_mode="fastq",
            job_output_dir=root,
            pinned_root_descriptor=True,
        )
    except ngs_alignment_sessions.AlignmentSessionError as exc:
        # Inventory-level failure has no session identity to report; keep the
        # result readable but leave an operator-visible cause.
        logging.getLogger(__name__).warning(
            "FASTQ-QC alignment session inventory unavailable for job %s: %s", job.id, exc,
        )
        governed_alignment_sessions = []
    alignment_sessions = [
        {
            "session_id": session["session_id"],
            "mode": session["mode"],
            "reference_contig": (
                session["reference"]["contig"]
                if session.get("ready") is True and isinstance(session.get("reference"), dict)
                else None
            ),
            "ready": session["ready"],
            "unavailable_reason": session["unavailable_reason"],
        }
        for session in governed_alignment_sessions
    ]
    if len(alignment_sessions) > 2:
        raise OntNgsResultError("alignment session inventory exceeds its bound")
    session_summaries = [
        {
            "session_id": session.get("session_id"),
            "mode": session.get("mode"),
            "reference_contig": session.get("reference_contig"),
            "ready": session.get("ready") is True,
            "unavailable_reason": session.get("unavailable_reason"),
        }
        for session in alignment_sessions
    ]
    projection: dict[str, Any] = {
        "schema": "bms.ngs.fastq-qc-result.v1",
        "job": {
            "id": str(job.id),
            "name": job.name,
            "status": job.status,
            "queue_status": job.queue_status,
            "workflow_id": "ont_fastq_qc",
            "input_mode": "fastq",
            "created_at": _rfc3339_utc(job.created_at),
            "started_at": _rfc3339_utc(job.started_at),
            "completed_at": _rfc3339_utc(job.completed_at),
            "error_message": job.error_message,
        },
        "authority": {
            "sequence_qc_manifest_sha256": fastq_digest,
            "construct_verification_manifest_sha256": verification_digest,
            "reference_sequence_sha256": manifest_reference_sha256,
            **package_authority,
            "manifest_readiness": "ready",
            "alignment_readiness": "ready" if any(session["ready"] for session in session_summaries) else "unavailable",
        },
        "artifacts": package_artifacts,
        "alignment_sessions": session_summaries,
        "summary": summary,
        "alignment": alignment,
        "read_length_histogram": histogram,
        "coverage": coverage,
        "verification": _verification_projection(verification_manifest),
        "stages": _stages(job),
        "execution_resources": _execution_resources(job, persisted_package_authority),
    }
    topology = verification_manifest.get("reference", {}).get("topology") if isinstance(verification_manifest.get("reference"), dict) else None
    effective_topology = "circular" if (topology or verification_summary.get("reference_topology")) == "circular" else "linear"
    try:
        projection["site_review"] = _load_site_review(
            _artifact_path(fastq_dir, _present_artifact(fastq_manifest, "per_base_support")),
            circular=(effective_topology == "circular"),
        )
    except OntNgsResultError as exc:
        # Optional evidence: the scientific result stays readable without it.
        logging.getLogger(__name__).warning("site review unavailable for job %s: %s", job.id, exc)
    projection["methylation_summary"] = build_methylation_summary(
        root,
        reference_topology=effective_topology,
    )
    projection["multimer_summary"] = build_multimer_summary(
        root,
        histogram=histogram,
        reference_length_bp=expected_reference.get("length"),
        verification=projection["verification"],
    )
    projection = _page_result_collections(projection, **pagination)
    contract_key = hashlib.sha256(
        json.dumps(projection, sort_keys=True, separators=(",", ":"), allow_nan=False).encode("utf-8")
    ).hexdigest()
    if contract_key not in _VALIDATED_CONTRACT_CACHE:
        validate_ont_fastq_qc_result_contract(projection)
        _VALIDATED_CONTRACT_CACHE[contract_key] = True
        _VALIDATED_CONTRACT_CACHE.move_to_end(contract_key)
        while len(_VALIDATED_CONTRACT_CACHE) > _STAT_CACHE_MAX:
            _VALIDATED_CONTRACT_CACHE.popitem(last=False)
    else:
        _VALIDATED_CONTRACT_CACHE.move_to_end(contract_key)
    return projection


async def build_ont_fastq_qc_result(job: Job, *, variant_offset: int = 0, artifact_offset: int = 0, page_size: int = 64, collection: str = "all", preloaded_manifests: Mapping[str, tuple[dict[str, Any], str]] | None = None) -> dict[str, Any]:
    from starlette.concurrency import run_in_threadpool

    return await run_in_threadpool(_build_file_projection, job, preloaded_manifests=preloaded_manifests, variant_offset=variant_offset, artifact_offset=artifact_offset, page_size=page_size, collection=collection)
