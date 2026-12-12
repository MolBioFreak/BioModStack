"""Job readback: the public response projection of one Job."""

from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy import select, func
from typing import Optional, List, Dict, Any, Literal
from pathlib import Path
from database import Job, Design, ConformationalMappingRequest
from services.job_stage_progress import project_execution_stages
from paths import get_data_root, resolve_runtime_data_path, to_allowed_relative
from schemas import JobResponse, JobStatus
from schemas import BinderNavigationJob
from services.binder_navigation_jobs import navigation_columns, navigation_job
from services.stage_review import REVIEWABLE_STAGES, infer_antibody_stage_state, refresh_gate_payload
from services.job_requests import _coerce_positive_int, _dedupe_preserve_order, _to_bool
from pydantic import BaseModel, Field
from schemas import CandidateRef


def _resolve_requested_design_count(job: Job) -> Optional[int]:
    params = job.params if isinstance(job.params, dict) else {}
    for key in (
        "rfd_num_designs",
        "num_designs",
        "num_samples",
    ):
        if key in params:
            count = _coerce_positive_int(params.get(key))
            if count is not None:
                return count
    return None


def resolve_output_dir(output_dir: str) -> Optional[Path]:
    if not output_dir:
        return None
    from services.storage_paths import resolve_storage_path
    try:
        return resolve_storage_path(output_dir)
    except ValueError:
        output_path = Path(output_dir)
        if output_path.is_absolute():
            return output_path
        return get_data_root() / output_dir


def _review_candidate_count(job: Job) -> Optional[int]:
    if not job.awaiting_input:
        return None
    stage = str(job.awaiting_stage or "").strip().lower()
    if stage not in REVIEWABLE_STAGES:
        return None
    payload = refresh_gate_payload(job.awaiting_payload or {}, job.output_dir)
    if stage in {"post_fampnn", "post_boltzgen", "post_ppiflow_generator", "post_caliby"}:
        filtered_count = payload.get("filtered_candidate_count")
        if isinstance(filtered_count, int) and filtered_count > 0:
            return filtered_count
    candidate_count = payload.get("candidate_count")
    if isinstance(candidate_count, int) and candidate_count >= 0:
        return candidate_count
    return None


def _is_meaningful_param_value(value: object) -> bool:
    """Treat empty/sentinel strings as unset."""
    if value is None:
        return False
    if isinstance(value, str):
        normalized = value.strip().lower()
        return normalized not in {"", "null", "none", "undefined", "n/a", "na"}
    return bool(value)


def _saved_review_filter_entries(job: Optional[Job]) -> List[Dict[str, Any]]:
    if job is None:
        return []

    saved_entries = getattr(job, "saved_selection_sets", None)
    if isinstance(saved_entries, list):
        return list(saved_entries)

    if isinstance(job.awaiting_payload, dict):
        raw_sets = job.awaiting_payload.get("review_filter_sets")
        if isinstance(raw_sets, list):
            return list(raw_sets)

    return []


def _serialized_saved_review_filter_sets(job: Optional[Job]) -> Optional[List[Dict[str, Any]]]:
    entries = _saved_review_filter_entries(job)
    return entries or None


def _to_stage_output_path(path: Path) -> str:
    try:
        return to_allowed_relative(path)
    except Exception:
        return str(path)


def _stage_output_exists(output_path: Optional[Path], output_value: str) -> bool:
    if not output_value or not isinstance(output_value, str):
        return False

    raw = Path(output_value)
    candidates: List[Path] = []
    if raw.is_absolute():
        candidates.append(raw)
        try:
            resolved_abs = resolve_runtime_data_path(output_value)
            if resolved_abs != raw:
                candidates.append(resolved_abs)
        except Exception:
            pass
        try:
            from services.storage_paths import resolve_storage_path
            resolved_storage = resolve_storage_path(output_value)
            if resolved_storage != raw and resolved_storage not in candidates:
                candidates.append(resolved_storage)
        except Exception:
            pass
    else:
        candidates.append(get_data_root() / output_value)
        if output_path is not None:
            candidates.append(output_path / output_value)
            try:
                output_rel = to_allowed_relative(output_path)
                if output_value.startswith(f"{output_rel}/"):
                    suffix = output_value[len(output_rel) + 1 :]
                    candidates.append(output_path / suffix)
            except Exception:
                pass

    for candidate in candidates:
        try:
            if candidate.exists():
                return True
        except Exception:
            continue
    return False


def _sanitize_nanopore_stage_outputs(
    stage_outputs: Dict[str, List[str]],
    output_dir: Optional[str],
) -> Dict[str, List[str]]:
    output_path = resolve_output_dir(output_dir or "")
    cleaned: Dict[str, List[str]] = {}
    for stage, outputs in (stage_outputs or {}).items():
        if not isinstance(outputs, list):
            continue
        filtered = [
            value
            for value in outputs
            if isinstance(value, str) and _stage_output_exists(output_path, value)
        ]
        deduped = _dedupe_preserve_order(filtered)
        if deduped:
            cleaned[stage] = deduped
    return cleaned


def _resolve_nanopore_fastq_qc_mode(params: Optional[dict]) -> tuple[bool, bool]:
    """Return (enabled, use_legacy_multimer_stages)."""
    if not isinstance(params, dict):
        return False, False

    run_fastq_qc = params.get("run_fastq_qc")
    if isinstance(run_fastq_qc, bool):
        return run_fastq_qc, False

    # Legacy persisted jobs may carry run_multimer_qc. New requests use run_fastq_qc only.
    run_multimer_qc = params.get("run_multimer_qc")
    if isinstance(run_multimer_qc, bool):
        return run_multimer_qc, True

    return False, False


def _resolve_nanopore_bam_realign(params: Optional[dict]) -> bool:
    if not isinstance(params, dict):
        return False
    return _to_bool(params.get("bam_force_realign"))


NANOPORE_STAGE_RESPONSE_MODES = frozenset(
    {
        "basecall_dna",
        "basecall_rna",
        "plasmid_qc",
        "construct_screening",
        "methylation_analysis",
        "nanopore_methylation",
        "fastq_qc",
        "clone_validation",
    }
)


def _uses_nanopore_stage_response(job: Job) -> bool:
    return job.model_id == "nanopore" and job.mode in NANOPORE_STAGE_RESPONSE_MODES


def _planned_nanopore_stages(params: Optional[dict], *, mode: Optional[str] = None) -> List[str]:
    np_params = params if isinstance(params, dict) else {}
    display_stages: List[str] = []
    has_pod5 = _is_meaningful_param_value(np_params.get("pod5_dir"))
    has_bam = _is_meaningful_param_value(np_params.get("bam_path"))
    has_fastq = _is_meaningful_param_value(np_params.get("fastq_path"))
    has_reference = _is_meaningful_param_value(np_params.get("reference_fasta"))
    if mode in {"basecall_dna", "basecall_rna"}:
        if not has_pod5:
            return []
        display_stages.append("dorado_basecall")
        has_barcode_kit = _is_meaningful_param_value(np_params.get("barcode_kit"))
        if mode == "basecall_dna" and has_barcode_kit:
            display_stages.append("dorado_demux")
        elif has_reference:
            display_stages.append("dorado_align")
        if (mode == "basecall_rna" and has_reference and np_params.get("run_modkit") is True
                and str(np_params.get("modified_bases") or "none") != "none"):
            display_stages.append("modkit")
        return display_stages
    fastq_qc_enabled, legacy_multimer_mode = _resolve_nanopore_fastq_qc_mode(np_params)
    bam_force_realign = _resolve_nanopore_bam_realign(np_params)

    if has_pod5:
        display_stages.append("dorado_basecall")
    if has_pod5 and has_reference:
        display_stages.append("dorado_align")
    if has_bam and has_reference:
        display_stages.append("dorado_align" if bam_force_realign else "bam_prepare")
    # Reference-free assembly aligns the reads to the assembled consensus afterwards.
    assembly_only = np_params.get("run_assembly") is True and not has_reference
    if not assembly_only and ((has_bam and not has_reference) or (has_pod5 and not has_reference)):
        display_stages.append("bam_prepare")
    if has_fastq and has_reference:
        display_stages.append("fastq_align")
    if fastq_qc_enabled and has_fastq and has_reference and not legacy_multimer_mode:
        display_stages.append("fastq_qc")
    if np_params.get("run_modkit") is not False and (has_pod5 or has_bam):
        display_stages.append("modkit")
    if fastq_qc_enabled and legacy_multimer_mode and has_fastq:
        display_stages.append("multimer_qc")
    if fastq_qc_enabled and legacy_multimer_mode and has_fastq and has_reference:
        display_stages.append("dimer_analysis")
    if np_params.get("run_assembly") is True and (has_pod5 or has_bam or has_fastq):
        display_stages.append("wf_clone_validation")
        if assembly_only:
            display_stages.append("dorado_align")

    return _dedupe_preserve_order(display_stages)


def _infer_nanopore_stage_outputs(
    output_dir: Optional[str],
    params: Optional[dict] = None,
    *,
    mode: Optional[str] = None,
) -> Dict[str, List[str]]:
    output_path = resolve_output_dir(output_dir or "")
    if not output_path or not output_path.exists():
        return {}

    expected = {
        "dorado_basecall": [
            "basecall/calls.bam",
            "basecall/basecall.log",
            "basecall/sequencing_summary.tsv",
        ],
        "dorado_align": [
            "align/aligned.bam",
            "align/aligned.bam.bai",
            "align/reference.fasta",
            "align/reference.fasta.fai",
            "align/align.log",
        ],
        "dorado_demux": [
            "demux/demux_manifest.json",
            "demux/per_barcode_units.json",
            "demux/demux/units",
        ],
        "bam_prepare": [
            "align/aligned.bam",
            "align/aligned.bam.bai",
            "align/bam_prepare.log",
            "align/reference.fasta",
            "align/reference.fasta.fai",
            "align/reference_prepare.log",
        ],
        "fastq_align": [
            "align/aligned.bam",
            "align/aligned.bam.bai",
            "align/reference.fasta",
            "align/reference.fasta.fai",
            "align/fastq_align.log",
        ],
        "fastq_qc": [
            "fastq_qc/read_lengths.tsv",
            "fastq_qc/fastq_qc_summary.tsv",
            "fastq_qc/fastq_alignment_stats.tsv",
            "fastq_qc/fastq_coverage.tsv",
            "fastq_qc/igv_coverage_depth.bedgraph",
            "fastq_qc/igv_position_gradient.bedgraph",
            "fastq_qc/igv_gc_content.bedgraph",
            "fastq_qc/igv_gc_zscore.bedgraph",
            "fastq_qc/igv_split_read_density.bedgraph",
            "fastq_qc/igv_softclip_density.bedgraph",
            "fastq_qc/igv_junction_hotspots.bed",
            "fastq_qc/igv_report_sites.bed",
            "fastq_qc/igv_report_sites.tsv",
            "fastq_qc/igv_track_config.json",
            "fastq_qc/igv_report.html",
            "fastq_qc/igv_report.log",
            "fastq_qc/fastq_consensus.fasta",
            "fastq_qc/fastq_consensus.fasta.fai",
            "fastq_qc/fastq_consensus.log",
            "fastq_qc/fastq_qc.log",
        ],
        "modkit": [
            "methylation/methylation.bed",
            "methylation/pileup.log",
            "methylation/modkit_summary.tsv",
            "methylation/summary.log",
        ],
        "multimer_qc": [
            "multimer_qc/read_lengths.tsv",
            "multimer_qc/multimer_summary.tsv",
            "multimer_qc/multimer_candidates.tsv",
            "multimer_qc/multimer_qc.log",
        ],
        "dimer_analysis": [
            "multimer_qc/dimer_candidates.fastq",
            "multimer_qc/dimer_candidates.fasta",
            "multimer_qc/dimer_read_lengths.tsv",
            "multimer_qc/dimer_analysis_summary.tsv",
            "multimer_qc/dimer_analysis.log",
            "multimer_qc/dimer_breakpoint_call.tsv",
            "multimer_qc/dimer_evidence_by_position.tsv",
            "multimer_qc/dimer_read_events.tsv",
            "multimer_qc/dimer_breakpoint_sequences.tsv",
            "multimer_qc/dimer_secondary_anomalies.tsv",
            "multimer_qc/dimer_secondary_summary.tsv",
            "multimer_qc/dimer_diagnostics.tar.gz",
            "multimer_qc/dimer_candidates.aligned.bam",
            "multimer_qc/dimer_candidates.aligned.bam.bai",
            "multimer_qc/dimer_reference.fasta",
            "multimer_qc/dimer_reference.fasta.fai",
            "multimer_qc/dominant_dimer_consensus.fasta",
            "multimer_qc/dominant_dimer_consensus.log",
            "multimer_qc/dominant_dimer_consensus_metadata.tsv",
            # Legacy fallback artifacts (older runs)
            "multimer_qc/dimer_breakpoint_screen.tsv",
            "multimer_qc/dimer_junction_clusters.tsv",
            "multimer_qc/dimer_junction_events.tsv",
            "multimer_qc/dimer_read_junctions.tsv",
            "multimer_qc/dimer_read_ledger.tsv",
            "multimer_qc/dimer_single_ref_split_profile.tsv",
        ],
        "wf_clone_validation": [
            "assembly/wf_clone.log",
            "assembly/runtime_provenance.json",
            "assembly/wf_clone_out",
            "assembly/wf_clone_out/wf-clone-validation-report.html",
            "assembly/wf_clone_out/sample_status.txt",
            "assembly/adapter/adapter_manifest.json",
            "verification/qc_manifest.json",
            "verification/verification_summary.tsv",
        ],
    }

    allowed_stages = set(expected.keys())
    if isinstance(params, dict):
        has_pod5 = _is_meaningful_param_value(params.get("pod5_dir"))
        has_bam = _is_meaningful_param_value(params.get("bam_path"))
        has_fastq = _is_meaningful_param_value(params.get("fastq_path"))
        has_reference = _is_meaningful_param_value(params.get("reference_fasta"))
        fastq_qc_enabled, legacy_multimer_mode = _resolve_nanopore_fastq_qc_mode(params)
        bam_force_realign = _resolve_nanopore_bam_realign(params)

        if mode in {"basecall_dna", "basecall_rna"}:
            allowed_stages = set(_planned_nanopore_stages(params, mode=mode))
        else:
            allowed_stages = set()
            if has_pod5:
                allowed_stages.add("dorado_basecall")
            if has_pod5 and has_reference:
                allowed_stages.add("dorado_align")
            if has_bam and has_reference and bam_force_realign:
                allowed_stages.add("dorado_align")
            if has_bam:
                allowed_stages.add("bam_prepare")
            if has_pod5 and not has_reference:
                allowed_stages.add("bam_prepare")
            if has_fastq and has_reference:
                allowed_stages.add("fastq_align")
            if fastq_qc_enabled and has_fastq and has_reference and not legacy_multimer_mode:
                allowed_stages.add("fastq_qc")
            if params.get("run_modkit") is not False and (has_pod5 or has_bam):
                allowed_stages.add("modkit")
            if fastq_qc_enabled and legacy_multimer_mode and has_fastq:
                allowed_stages.add("multimer_qc")
            if fastq_qc_enabled and legacy_multimer_mode and has_fastq and has_reference:
                allowed_stages.add("dimer_analysis")
            if params.get("run_assembly") is True and (has_pod5 or has_bam or has_fastq):
                allowed_stages.add("wf_clone_validation")
                if not has_reference:
                    allowed_stages.add("dorado_align")

    inferred: Dict[str, List[str]] = {}
    for stage, rel_paths in expected.items():
        if stage not in allowed_stages:
            continue
        found: List[str] = []
        for rel in rel_paths:
            p = output_path / rel
            if p.exists():
                found.append(_to_stage_output_path(p))
        if found:
            inferred[stage] = _dedupe_preserve_order(found)
    return inferred


def _resolve_stage_state_for_response(job: Job) -> tuple[List[str], Dict[str, List[str]]]:
    completed = _dedupe_preserve_order(list(job.completed_stages or []))
    stage_outputs = dict(job.stage_outputs or {})
    is_terminal = str(job.status or "").strip().lower() in {
        JobStatus.COMPLETED.value,
        JobStatus.FAILED.value,
        JobStatus.CANCELLED.value,
    }
    has_recorded_outputs = any(
        isinstance(value, list) and bool(value) for value in stage_outputs.values()
    )
    if not (is_terminal and has_recorded_outputs):
        if _uses_nanopore_stage_response(job):
            stage_outputs = _sanitize_nanopore_stage_outputs(stage_outputs, job.output_dir)
            inferred_outputs = _infer_nanopore_stage_outputs(job.output_dir, job.params, mode=job.mode)
            for stage, outputs in inferred_outputs.items():
                existing = stage_outputs.get(stage)
                if isinstance(existing, list):
                    merged = _dedupe_preserve_order([*existing, *outputs])
                else:
                    merged = outputs
                stage_outputs[stage] = merged

        _inferred_completed, stage_outputs = infer_antibody_stage_state(job, list(completed), stage_outputs)

    return completed, stage_outputs


def _public_job_output_dir(job: Any) -> str | None:
    return job.output_dir



import hashlib
import json
import re
from collections.abc import Mapping
from urllib.parse import quote

EXECUTION_READBACK_SCHEMA = "bms.execution_readback.v1"
COLABFOLD_CUDA_BUILD_PROVENANCE_SCHEMA = "bms.colabfold_cuda.build_provenance.v1"
IMPLEMENTATION_REVISION_UNKNOWN = "unknown"
_HEX_40_RE = re.compile(r"^[0-9a-f]{40}$")
_HEX_64_RE = re.compile(r"^[0-9a-f]{64}$")
_CF_IMPL_REV_RE = re.compile(
    r"^cf-[0-9a-f]{8}\+cpp-[0-9a-f]{8}\+(?:patch-[0-9a-f]{12}|unpatched)$"
)
_PREVIEW_JOB_STATUSES = frozenset({"preview", "draft", "queued", "pending", "preparing", "paused"})
_TERMINAL_JOB_STATUSES = frozenset({"completed", "failed", "cancelled", "canceled"})
_ACTIVE_JOB_STATUSES = frozenset({"running", "awaiting_input"})


def _as_mapping(value: Any) -> Dict[str, Any]:
    return dict(value) if isinstance(value, Mapping) else {}


def _hydrate_readonly(value: Any) -> Any:
    """Hydrate a Tier-2 blob ref read-only without mutating SQL or failing on missing blobs."""
    if value is None:
        return None
    try:
        from services.storage_blobs import hydrate_if_blob_ref, is_blob_ref
        if is_blob_ref(value):
            return hydrate_if_blob_ref(value)
    except (OSError, ValueError, ImportError):
        return None
    return value


def _clean_str(value: Any) -> Optional[str]:
    if not isinstance(value, str):
        return None
    cleaned = value.strip()
    return cleaned or None


def _normalize_backend_token(value: Any) -> Optional[str]:
    raw = _clean_str(value)
    if not raw:
        return None
    low = raw.lower()
    if low in {"colabfold_cuda", "colabfold-cuda", "cf_cuda", "cf-cuda"}:
        return "colabfold_cuda"
    if low in {"pytorch", "reference", "torch", "native_pytorch", "cpu"}:
        return "pytorch"
    if low in {"boltz_api", "boltz-api"}:
        return "boltz_api"
    if low == "unknown":
        return "unknown"
    return low


def _is_stale_implementation_label(label: str) -> bool:
    low = label.strip().lower()
    if not low or low == IMPLEMENTATION_REVISION_UNKNOWN:
        return True
    if "bms-v2" in low or "bms_v2" in low:
        return True
    # Bare git commit hashes without build-receipt components are not immutable build labels.
    if _HEX_40_RE.fullmatch(low) or re.fullmatch(r"^[0-9a-f]{7,12}$", low):
        return True
    return False


def _compute_patch_set_sha256(patches: Any) -> Optional[str]:
    if not isinstance(patches, list) or not patches:
        return None
    rows: List[tuple[str, str]] = []
    seen: set[str] = set()
    for item in patches:
        if not isinstance(item, Mapping):
            return None
        fname = item.get("file")
        digest = item.get("sha256")
        if not isinstance(fname, str) or not fname or fname in seen:
            return None
        if not isinstance(digest, str) or not _HEX_64_RE.fullmatch(digest.lower()):
            return None
        seen.add(fname)
        rows.append((fname, digest.lower()))
    rows.sort(key=lambda pair: pair[0])
    payload = "\n".join(f"{digest}  {fname}" for fname, digest in rows) + "\n"
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def derive_implementation_revision_from_build_provenance(
    provenance: Any,
) -> tuple[str, Dict[str, Any]]:
    """Derive an immutable implementation revision strictly from a persisted build receipt.

    Never reads host containers, environment paths, or live installation files.
    Rejects stale bms-v2 labels, bare upstream commits, missing cpp/patch fields,
    and tampered patch manifests.
    """
    if not isinstance(provenance, Mapping):
        return IMPLEMENTATION_REVISION_UNKNOWN, {"status": "unknown", "reason": "missing_build_provenance"}
    if provenance.get("schema") != COLABFOLD_CUDA_BUILD_PROVENANCE_SCHEMA:
        return IMPLEMENTATION_REVISION_UNKNOWN, {"status": "unverified", "reason": "unexpected_build_provenance_schema"}
    upstream = provenance.get("upstream_commit")
    cpp_commit = provenance.get("cpp_submodule_commit")
    if not isinstance(upstream, str) or not _HEX_40_RE.fullmatch(upstream.lower()):
        return IMPLEMENTATION_REVISION_UNKNOWN, {"status": "unverified", "reason": "invalid_upstream_commit"}
    if not isinstance(cpp_commit, str) or not _HEX_40_RE.fullmatch(cpp_commit.lower()):
        return IMPLEMENTATION_REVISION_UNKNOWN, {"status": "unverified", "reason": "missing_cpp_submodule_commit"}
    upstream_l = upstream.lower()
    cpp_l = cpp_commit.lower()
    modified = provenance.get("upstream_modified")
    patch_sha: Optional[str] = None
    if modified is False:
        if provenance.get("bms_patches"):
            return IMPLEMENTATION_REVISION_UNKNOWN, {"status": "unverified", "reason": "unpatched_receipt_has_patches"}
        derived = f"cf-{upstream_l[:8]}+cpp-{cpp_l[:8]}+unpatched"
    elif modified is True:
        raw_patch_sha = provenance.get("bms_patch_set_sha256")
        if not isinstance(raw_patch_sha, str) or not _HEX_64_RE.fullmatch(raw_patch_sha.lower()):
            return IMPLEMENTATION_REVISION_UNKNOWN, {"status": "unverified", "reason": "missing_patch_set_sha256"}
        patch_sha = raw_patch_sha.lower()
        if "bms_patches" in provenance:
            recomputed = _compute_patch_set_sha256(provenance.get("bms_patches"))
            if recomputed != patch_sha:
                return IMPLEMENTATION_REVISION_UNKNOWN, {"status": "unverified", "reason": "patch_manifest_digest_mismatch"}
        derived = f"cf-{upstream_l[:8]}+cpp-{cpp_l[:8]}+patch-{patch_sha[:12]}"
    else:
        return IMPLEMENTATION_REVISION_UNKNOWN, {"status": "unverified", "reason": "invalid_upstream_modified_flag"}
    declared = provenance.get("implementation_revision")
    if declared is not None and str(declared).strip() != derived:
        return IMPLEMENTATION_REVISION_UNKNOWN, {"status": "unverified", "reason": "implementation_revision_mismatch"}
    canonical = (json.dumps(dict(provenance), sort_keys=True, separators=(",", ":")) + "\n").encode("utf-8")
    return derived, {
        "status": "verified",
        "label": derived,
        "sha256": hashlib.sha256(canonical).hexdigest(),
        "upstream_commit": upstream_l,
        "cpp_submodule_commit": cpp_l,
        "patch_set_sha256": patch_sha,
        "reason": None,
    }


def _extract_receipt_identity(record: Mapping[str, Any], *, backend: Optional[str] = None) -> Dict[str, Any]:
    """Resolve immutable build-receipt fields from one persisted record without consulting live installs."""
    embedded = record.get("build_provenance")
    if isinstance(embedded, Mapping):
        derived, meta = derive_implementation_revision_from_build_provenance(embedded)
        declared = _clean_str(record.get("implementation_revision"))
        if declared is not None and derived != IMPLEMENTATION_REVISION_UNKNOWN and declared != derived:
            return {
                "implementation_revision": IMPLEMENTATION_REVISION_UNKNOWN,
                "status": "unverified",
                "reason": "implementation_revision_disagrees_with_receipt",
                "sha256": _clean_str(record.get("build_provenance_sha256")) or meta.get("sha256"),
                "upstream_commit": meta.get("upstream_commit"),
                "cpp_submodule_commit": meta.get("cpp_submodule_commit"),
                "patch_set_sha256": meta.get("patch_set_sha256"),
            }
        if derived == IMPLEMENTATION_REVISION_UNKNOWN:
            return {
                "implementation_revision": IMPLEMENTATION_REVISION_UNKNOWN,
                "status": "unverified",
                "reason": meta.get("reason") or "unverified_build_provenance",
                "sha256": _clean_str(record.get("build_provenance_sha256")),
                "upstream_commit": None,
                "cpp_submodule_commit": None,
                "patch_set_sha256": None,
            }
        return {
            "implementation_revision": derived,
            "status": "verified",
            "reason": None,
            "sha256": _clean_str(record.get("build_provenance_sha256")) or meta.get("sha256"),
            "upstream_commit": meta.get("upstream_commit"),
            "cpp_submodule_commit": meta.get("cpp_submodule_commit"),
            "patch_set_sha256": meta.get("patch_set_sha256"),
        }

    upstream = _clean_str(record.get("producer_runtime_commit") or record.get("upstream_commit"))
    cpp_commit = _clean_str(record.get("producer_cpp_commit") or record.get("cpp_submodule_commit"))
    patch_sha = _clean_str(record.get("producer_patch_set_sha256") or record.get("bms_patch_set_sha256"))
    prov_sha = _clean_str(record.get("build_provenance_sha256"))
    declared = _clean_str(record.get("implementation_revision"))

    derived_from_tuple: Optional[str] = None
    if (
        upstream and _HEX_40_RE.fullmatch(upstream.lower())
        and cpp_commit and _HEX_40_RE.fullmatch(cpp_commit.lower())
        and patch_sha and _HEX_64_RE.fullmatch(patch_sha.lower())
    ):
        derived_from_tuple = f"cf-{upstream.lower()[:8]}+cpp-{cpp_commit.lower()[:8]}+patch-{patch_sha.lower()[:12]}"

    if declared is not None:
        if _is_stale_implementation_label(declared):
            return {
                "implementation_revision": IMPLEMENTATION_REVISION_UNKNOWN,
                "status": "unverified",
                "reason": "stale_or_incomplete_implementation_revision",
                "sha256": prov_sha,
                "upstream_commit": upstream.lower() if upstream and _HEX_40_RE.fullmatch(upstream.lower()) else None,
                "cpp_submodule_commit": cpp_commit.lower() if cpp_commit and _HEX_40_RE.fullmatch(cpp_commit.lower()) else None,
                "patch_set_sha256": patch_sha.lower() if patch_sha and _HEX_64_RE.fullmatch(patch_sha.lower()) else None,
            }
        if derived_from_tuple is not None and declared != derived_from_tuple:
            return {
                "implementation_revision": IMPLEMENTATION_REVISION_UNKNOWN,
                "status": "unverified",
                "reason": "implementation_revision_disagrees_with_receipt",
                "sha256": prov_sha,
                "upstream_commit": upstream.lower() if upstream else None,
                "cpp_submodule_commit": cpp_commit.lower() if cpp_commit else None,
                "patch_set_sha256": patch_sha.lower() if patch_sha else None,
            }
        if backend == "colabfold_cuda" and not _CF_IMPL_REV_RE.fullmatch(declared):
            return {
                "implementation_revision": IMPLEMENTATION_REVISION_UNKNOWN,
                "status": "unverified",
                "reason": "noncanonical_colabfold_cuda_revision",
                "sha256": prov_sha,
                "upstream_commit": upstream.lower() if upstream and _HEX_40_RE.fullmatch(upstream.lower()) else None,
                "cpp_submodule_commit": cpp_commit.lower() if cpp_commit and _HEX_40_RE.fullmatch(cpp_commit.lower()) else None,
                "patch_set_sha256": patch_sha.lower() if patch_sha and _HEX_64_RE.fullmatch(patch_sha.lower()) else None,
            }
        return {
            "implementation_revision": declared,
            "status": "verified",
            "reason": None,
            "sha256": prov_sha,
            "upstream_commit": upstream.lower() if upstream and _HEX_40_RE.fullmatch(upstream.lower()) else None,
            "cpp_submodule_commit": cpp_commit.lower() if cpp_commit and _HEX_40_RE.fullmatch(cpp_commit.lower()) else None,
            "patch_set_sha256": patch_sha.lower() if patch_sha and _HEX_64_RE.fullmatch(patch_sha.lower()) else None,
        }

    if derived_from_tuple is not None:
        return {
            "implementation_revision": derived_from_tuple,
            "status": "verified",
            "reason": None,
            "sha256": prov_sha,
            "upstream_commit": upstream.lower() if upstream else None,
            "cpp_submodule_commit": cpp_commit.lower() if cpp_commit else None,
            "patch_set_sha256": patch_sha.lower() if patch_sha else None,
        }

    return {
        "implementation_revision": IMPLEMENTATION_REVISION_UNKNOWN,
        "status": "unknown",
        "reason": "missing_build_receipt",
        "sha256": prov_sha,
        "upstream_commit": upstream.lower() if upstream and _HEX_40_RE.fullmatch(upstream.lower()) else None,
        "cpp_submodule_commit": cpp_commit.lower() if cpp_commit and _HEX_40_RE.fullmatch(cpp_commit.lower()) else None,
        "patch_set_sha256": patch_sha.lower() if patch_sha and _HEX_64_RE.fullmatch(patch_sha.lower()) else None,
    }


def _extract_model_version(record: Mapping[str, Any]) -> Optional[str]:
    for key in ("model_version", "checkpoint_name", "backend_version", "producer_version"):
        val = _clean_str(record.get(key))
        if val and not _is_stale_implementation_label(val) and not _CF_IMPL_REV_RE.fullmatch(val):
            return val
    return None


def _extract_variant_from_record(record: Mapping[str, Any]) -> Optional[str]:
    for key in ("effective_variant", "model_variant", "variant", "esmfold2_variant", "opendde_checkpoint", "checkpoint_name"):
        val = _clean_str(record.get(key))
        if val:
            return val
    return None


def _collect_persisted_stage_decisions(
    provenance: Dict[str, Any],
    params: Dict[str, Any],
    hydrated_approval: Any,
    explicit: Any = None,
) -> Dict[str, Dict[str, Any]]:
    params_approval = _as_mapping(params.get("execution_plan_approval"))
    prov_approval = _as_mapping(hydrated_approval)
    plan_map = _as_mapping(prov_approval.get("plan"))
    for candidate in (
        explicit,
        provenance.get("colabfold_cuda_stage_decisions"),
        provenance.get("stage_decisions"),
        _as_mapping(provenance.get("colabfold_cuda_policy")).get("stage_decisions"),
        params.get("colabfold_cuda_stage_decisions"),
        params_approval.get("colabfold_cuda_stage_decisions"),
        params_approval.get("stage_decisions"),
        prov_approval.get("colabfold_cuda_stage_decisions"),
        prov_approval.get("stage_decisions"),
        plan_map.get("stage_decisions"),
        _as_mapping(plan_map.get("metadata")).get("stage_decisions"),
        _as_mapping(plan_map.get("native_parameters_json")).get("colabfold_cuda_stage_decisions"),
    ):
        if isinstance(candidate, Mapping) and candidate:
            cleaned: Dict[str, Dict[str, Any]] = {}
            for sid, dec in candidate.items():
                if isinstance(sid, str) and sid.strip() and isinstance(dec, Mapping):
                    cleaned[sid.strip()] = dict(dec)
            if cleaned:
                return cleaned
        elif isinstance(candidate, (list, tuple)) and candidate:
            cleaned = {}
            for item in candidate:
                if not isinstance(item, Mapping):
                    continue
                sid = _clean_str(item.get("stage_id") or item.get("id") or item.get("model_key"))
                if sid:
                    cleaned[sid] = dict(item)
            if cleaned:
                return cleaned
    return {}


def _collect_observed_records(
    provenance: Dict[str, Any],
    hydrated_pub: Any,
    design_provenances: Optional[List[Dict[str, Any]]] = None,
) -> List[Dict[str, Any]]:
    records: List[Dict[str, Any]] = []
    seen_ids: set[int] = set()

    def add_record(item: Any, *, source: str, stage_hint: Optional[str] = None) -> None:
        if not isinstance(item, Mapping):
            return
        oid = id(item)
        if oid in seen_ids:
            return
        seen_ids.add(oid)
        rec = dict(item)
        rec.setdefault("_source", source)
        if stage_hint and not rec.get("stage_id"):
            rec["stage_id"] = stage_hint
        records.append(rec)

    # Explicit per-stage worker execution receipts
    for key in ("stage_execution_receipts", "execution_receipts", "stage_receipts"):
        raw = provenance.get(key)
        if isinstance(raw, Mapping):
            for sid, entry in raw.items():
                add_record(entry, source=key, stage_hint=str(sid))
        elif isinstance(raw, list):
            for entry in raw:
                add_record(entry, source=key)

    # Direct runtime / build provenance receipts (e.g. CM BioEmu2/OpenDDE/Protenix)
    for key in ("execution_receipt", "runtime_attestation", "cm_runtime", "bioemu2_runtime", "native_producer"):
        if isinstance(provenance.get(key), Mapping):
            add_record(provenance.get(key), source=key)

    if isinstance(provenance.get("build_provenance"), Mapping) or provenance.get("implementation_revision") or provenance.get("runtime_backend"):
        add_record(provenance, source="job_provenance")

    # OpenDDE v2 provenance
    if isinstance(provenance.get("opendde_v2_provenance"), Mapping):
        add_record(provenance.get("opendde_v2_provenance"), source="opendde_v2_provenance")

    # Core protein candidate publication manifest
    if isinstance(hydrated_pub, Mapping):
        manifest = hydrated_pub.get("manifest")
        if isinstance(manifest, Mapping):
            add_record(manifest, source="core_protein_candidate_publication")
        if isinstance(hydrated_pub.get("producer_publication"), Mapping):
            add_record(hydrated_pub.get("producer_publication"), source="core_protein_candidate_publication")
        if any(k in hydrated_pub for k in ("runtime_backend", "producer_dialect", "implementation_revision", "build_provenance")):
            add_record(hydrated_pub, source="core_protein_candidate_publication")

    # Protenix / OpenDDE primary publication inventories
    for key in ("protenix_primary_publication", "opendde_primary_publication"):
        inv = provenance.get(key)
        if isinstance(inv, list):
            for entry in inv:
                if isinstance(entry, Mapping):
                    pub = entry.get("publication")
                    if isinstance(pub, Mapping):
                        add_record(pub, source=key)
                    elif any(k in entry for k in ("runtime_backend", "producer_dialect", "implementation_revision", "build_provenance")):
                        add_record(entry, source=key)

    # Execution settings receipts
    for key in ("core_protein_execution_settings", "execution_settings"):
        raw = provenance.get(key)
        if isinstance(raw, Mapping):
            add_record(raw, source=key)
        elif isinstance(raw, list):
            for entry in raw:
                add_record(entry, source=key)

    # RFD4 stage roles (distinct generator / evaluation / refold observations)
    rfd4_roles = provenance.get("rfd4_stage_roles")
    if isinstance(rfd4_roles, Mapping):
        for role_key in ("generator", "evaluation", "refold"):
            role_entry = rfd4_roles.get(role_key)
            if isinstance(role_entry, Mapping) and role_entry.get("requested"):
                add_record(
                    {
                        **role_entry,
                        "stage_id": role_entry.get("stage_id") or role_key,
                        "runtime_backend": role_entry.get("backend"),
                    },
                    source=f"rfd4_stage_roles.{role_key}",
                )

    # Candidate Design provenance (native_producer / external_import)
    for item in design_provenances or ():
        if not isinstance(item, Mapping):
            continue
        d_prov = _as_mapping(item.get("provenance"))
        stage_hint = _clean_str(item.get("source_stage"))
        native_prod = d_prov.get("native_producer")
        if isinstance(native_prod, Mapping):
            add_record(native_prod, source="design.native_producer", stage_hint=stage_hint)
        if isinstance(d_prov.get("opendde_v2_provenance"), Mapping):
            add_record(d_prov.get("opendde_v2_provenance"), source="design.opendde_v2_provenance", stage_hint=stage_hint)
        ext = d_prov.get("external_import")
        if isinstance(ext, Mapping) and ext.get("provider"):
            add_record(
                {"runtime_backend": str(ext.get("provider")), "model_version": ext.get("model_version")},
                source="design.external_import",
                stage_hint=stage_hint,
            )

    return records


def _record_observed_backend(record: Mapping[str, Any]) -> Optional[str]:
    backend = _normalize_backend_token(record.get("runtime_backend") or record.get("backend"))
    if backend:
        return backend
    dialect = _clean_str(record.get("producer_dialect"))
    if dialect and "colabfold_cuda" in dialect.lower():
        return "colabfold_cuda"
    if isinstance(record.get("build_provenance"), Mapping):
        if record["build_provenance"].get("schema") == COLABFOLD_CUDA_BUILD_PROVENANCE_SCHEMA:
            return "colabfold_cuda"
    return None


def _stage_matches_record(
    stage_id: str,
    model_key: Optional[str],
    record: Mapping[str, Any],
    *,
    planned_backend: Optional[str] = None,
    multi_stage: bool = False,
) -> bool:
    rec_stage = _clean_str(record.get("stage_id"))
    if rec_stage:
        if rec_stage.lower() == stage_id.lower():
            return True
        if model_key and rec_stage.lower() == model_key.lower():
            return True
        return False
    rec_model = _clean_str(record.get("model_key") or record.get("producer_method") or record.get("producer_model_id"))
    if rec_model and model_key:
        rm = rec_model.lower()
        mk = model_key.lower()
        if (
            rm == mk
            or (mk == "boltz2" and rm in {"boltz", "boltz2", "boltz_cp_experimental"})
            or (mk == "esmfold2" and rm in {"esmfold2", "esmfold"})
            or (mk == "opendde" and rm.startswith("opendde"))
            or (mk == "rfd4_proteina" and rm in {"rfd4", "rfd4_proteina", "rfd4p"})
        ):
            return True
        return False
    if rec_model is not None:
        return False
    if multi_stage and planned_backend is not None:
        rec_backend = _record_observed_backend(record)
        if rec_backend is not None and rec_backend != planned_backend:
            return False
    return True


def _boltz2_accounting_deviations(accounting: Mapping[str, Any]) -> tuple[List[Dict[str, Any]], Dict[str, Any], bool]:
    deviations: List[Dict[str, Any]] = []
    missing = accounting.get("missing_samples") or accounting.get("missing") or []
    incomplete = accounting.get("incomplete_roles") or accounting.get("incomplete_samples") or []
    duplicates = (
        accounting.get("duplicate_occurrences")
        or accounting.get("duplicate_samples")
        or accounting.get("duplicates")
        or []
    )
    extras = accounting.get("extra_samples") or accounting.get("extras") or []
    expected_count = accounting.get("expected_sample_count")
    if expected_count is None:
        expected_count = accounting.get("requested_samples")
    observed_count = accounting.get("observed_sample_count")
    if observed_count is None:
        observed_count = accounting.get("ingested_samples")
    if isinstance(missing, list) and missing:
        deviations.append({
            "stage_id": "boltz2",
            "code": "boltz2_missing_samples",
            "message": f"{len(missing)} expected Boltz-2 sample(s) missing from returned output.",
            "severity": "warning",
        })
    if isinstance(incomplete, list) and incomplete:
        deviations.append({
            "stage_id": "boltz2",
            "code": "boltz2_incomplete_roles",
            "message": f"{len(incomplete)} Boltz-2 sample(s) returned with incomplete file roles.",
            "severity": "warning",
        })
    if isinstance(duplicates, list) and duplicates:
        deviations.append({
            "stage_id": "boltz2",
            "code": "boltz2_duplicate_occurrences",
            "message": f"{len(duplicates)} duplicate Boltz-2 sample occurrence(s) observed.",
            "severity": "warning",
        })
    if isinstance(extras, list) and extras:
        deviations.append({
            "stage_id": "boltz2",
            "code": "boltz2_extra_samples",
            "message": f"{len(extras)} unexpected extra Boltz-2 sample(s) observed.",
            "severity": "warning",
        })
    if (
        isinstance(expected_count, int)
        and isinstance(observed_count, int)
        and observed_count != expected_count
        and not deviations
    ):
        deviations.append({
            "stage_id": "boltz2",
            "code": "boltz2_sample_count_mismatch",
            "message": f"Observed {observed_count} of {expected_count} expected Boltz-2 samples.",
            "severity": "warning",
        })
    summary = {
        "expected_sample_count": expected_count,
        "observed_sample_count": observed_count,
        "missing_count": len(missing) if isinstance(missing, list) else 0,
        "incomplete_role_count": len(incomplete) if isinstance(incomplete, list) else 0,
        "duplicate_count": len(duplicates) if isinstance(duplicates, list) else 0,
        "extra_count": len(extras) if isinstance(extras, list) else 0,
        "complete": len(deviations) == 0 and accounting.get("complete") is not False,
    }
    is_incomplete = len(deviations) > 0 or accounting.get("complete") is False
    if is_incomplete and not deviations:
        deviations.append({
            "stage_id": "boltz2",
            "code": "boltz2_incomplete_sample_accounting",
            "message": "Boltz-2 sample accounting reported incomplete ingestion.",
            "severity": "warning",
        })
    return deviations, summary, is_incomplete


_KNOWN_STAGE_MODEL_KEYS: Dict[str, str] = {
    "protenixpredict": "protenix",
    "protenixfromcomplex": "protenix",
    "batchprotenixvalidation": "protenix",
    "openddepredict": "opendde",
    "openddefromcomplex": "opendde",
    "openddedesignbackbone": "opendde",
    "batchopenddevalidation": "opendde",
    "boltzfromcomplex": "boltz2",
    "boltzfromsequencetask": "boltz2",
    "boltzfromsequencewithmsatask": "boltz2",
    "runboltz": "boltz2",
    "batchboltzvalidation": "boltz2",
    "esmfold2predict": "esmfold2",
    "esmfold2msapredict": "esmfold2",
    "esmfold2frompdb": "esmfold2",
    "binderblindposeesmfold2": "esmfold2",
    "batchesmfold2validation": "esmfold2",
    "canonicalbioemu2ensemble": "bioemu2",
    "runrfd4proteina": "rfd4_proteina",
}


def _infer_known_stage_model_key(stage_id: str) -> Optional[str]:
    raw = _clean_str(stage_id)
    if not raw:
        return None
    base = raw.split(":", 1)[0].strip().lower()
    return _KNOWN_STAGE_MODEL_KEYS.get(base)


def _mapping_has_build_receipt(entry: Any) -> bool:
    if not isinstance(entry, Mapping):
        return False
    if isinstance(entry.get("build_provenance"), Mapping):
        return True
    if _clean_str(entry.get("implementation_revision")) is not None:
        return True
    if (
        _clean_str(entry.get("producer_runtime_commit") or entry.get("upstream_commit")) is not None
        and _clean_str(entry.get("producer_cpp_commit") or entry.get("cpp_submodule_commit")) is not None
        and _clean_str(entry.get("producer_patch_set_sha256") or entry.get("bms_patch_set_sha256")) is not None
    ):
        return True
    return False


def _provenance_has_build_receipt(provenance: Any) -> bool:
    if not isinstance(provenance, Mapping):
        return False
    if _mapping_has_build_receipt(provenance):
        return True
    for key in (
        "execution_receipt",
        "runtime_attestation",
        "cm_runtime",
        "bioemu2_runtime",
        "native_producer",
        "opendde_v2_provenance",
    ):
        if _mapping_has_build_receipt(provenance.get(key)):
            return True
    for key in ("stage_execution_receipts", "execution_receipts", "stage_receipts"):
        raw = provenance.get(key)
        if isinstance(raw, Mapping) and any(_mapping_has_build_receipt(v) for v in raw.values()):
            return True
        if isinstance(raw, list) and any(_mapping_has_build_receipt(v) for v in raw):
            return True
    for key in ("protenix_primary_publication", "opendde_primary_publication"):
        inv = provenance.get(key)
        if isinstance(inv, list):
            for entry in inv:
                if isinstance(entry, Mapping) and (
                    _mapping_has_build_receipt(entry)
                    or _mapping_has_build_receipt(entry.get("publication"))
                ):
                    return True
    pub = provenance.get("core_protein_candidate_publication")
    if isinstance(pub, Mapping):
        if (
            _mapping_has_build_receipt(pub)
            or _mapping_has_build_receipt(pub.get("manifest"))
            or _mapping_has_build_receipt(pub.get("producer_publication"))
        ):
            return True
    rfd4_roles = provenance.get("rfd4_stage_roles")
    if isinstance(rfd4_roles, Mapping):
        for role_key in ("generator", "evaluation", "refold"):
            role_entry = rfd4_roles.get(role_key)
            if isinstance(role_entry, Mapping) and role_entry.get("requested") and _mapping_has_build_receipt(role_entry):
                return True
    return False


def build_execution_readback(
    job: Any,
    *,
    execution_stages: Optional[List[Dict[str, Any]]] = None,
    design_provenances: Optional[List[Dict[str, Any]]] = None,
    preview: bool = False,
    stage_decisions: Any = None,
) -> Dict[str, Any]:
    """Project R1.13 stage-level backend, variant, deviations and immutable build-receipt readback.

    Distinguishes preview intent from completed execution observation.
    Never reads today's live installation or synthesizes confidence metrics.
    """
    job_id = _clean_str(job.get("id") if isinstance(job, Mapping) else getattr(job, "id", None))
    model_id = _clean_str(job.get("model_id") if isinstance(job, Mapping) else getattr(job, "model_id", None)) or "unknown"
    mode = _clean_str(job.get("mode") if isinstance(job, Mapping) else getattr(job, "mode", None))
    raw_status = job.get("status") if isinstance(job, Mapping) else getattr(job, "status", None)
    status = str(getattr(raw_status, "value", raw_status) or "unknown").strip().lower()
    params = _as_mapping(job.get("params") if isinstance(job, Mapping) else getattr(job, "params", None))
    provenance = _as_mapping(job.get("provenance") if isinstance(job, Mapping) else getattr(job, "provenance", None))
    target_id = _clean_str(
        job.get("execution_target_id") if isinstance(job, Mapping) else getattr(job, "execution_target_id", None)
    )

    hydrated_approval = _hydrate_readonly(provenance.get("execution_plan_approval"))
    hydrated_pub = _hydrate_readonly(provenance.get("core_protein_candidate_publication"))

    persisted_decisions = _collect_persisted_stage_decisions(
        provenance, params, hydrated_approval, explicit=stage_decisions
    )
    observed_records = _collect_observed_records(provenance, hydrated_pub, design_provenances)
    has_observed_receipt = any(
        _record_observed_backend(rec) is not None
        or rec.get("build_provenance") is not None
        or rec.get("implementation_revision") is not None
        for rec in observed_records
    )

    is_preview = bool(preview) or (status in _PREVIEW_JOB_STATUSES and not has_observed_receipt)

    # In pure preview mode only (never for terminal/legacy records!), resolve science-only preview intent
    # without inspecting host containers or weights.
    planned_decisions = dict(persisted_decisions)
    if is_preview and not planned_decisions:
        try:
            from services.colabfold_cuda_policy import resolve_workflow_colabfold_cuda_flags
            cf_preview = resolve_workflow_colabfold_cuda_flags(
                model_id,
                params,
                mode=mode,
                container_root=None,
                weights_root=None,
                require_installed=False,
                target_kind="preview",
                target_id=target_id,
            )
            if isinstance(cf_preview.get("stage_decisions"), Mapping):
                planned_decisions = {
                    str(k): dict(v)
                    for k, v in cf_preview["stage_decisions"].items()
                    if isinstance(v, Mapping)
                }
        except Exception:
            planned_decisions = {}

    stage_progress = execution_stages if execution_stages is not None else project_execution_stages(job)
    progress_by_id: Dict[str, Dict[str, Any]] = {
        str(s["id"]): dict(s) for s in stage_progress if isinstance(s, Mapping) and s.get("id")
    }
    terminals = _as_mapping(provenance.get("stage_terminal_states"))

    # Assemble ordered stage IDs from persisted decisions, explicit stage receipts, and stage progress.
    ordered_stage_ids: List[str] = []
    for sid in planned_decisions:
        if sid not in ordered_stage_ids:
            ordered_stage_ids.append(sid)
    for rec in observed_records:
        rsid = _clean_str(rec.get("stage_id"))
        if rsid and rsid not in ordered_stage_ids:
            ordered_stage_ids.append(rsid)
    for s in stage_progress:
        sid = _clean_str(s.get("id")) if isinstance(s, Mapping) else None
        if sid and sid not in ordered_stage_ids:
            # Avoid duplicating synthetic model-level fallback if concrete stage decisions already exist.
            if not (ordered_stage_ids and s.get("source") == "model" and sid == model_id):
                ordered_stage_ids.append(sid)
    if not ordered_stage_ids:
        ordered_stage_ids.append(model_id)

    stage_entries: List[Dict[str, Any]] = []
    all_deviations: List[Dict[str, Any]] = []
    verified_revisions: List[str] = []
    any_unverified_receipt = False
    any_observed_stage = False
    any_missing_evidence_stage = False
    any_partial_stage = False
    first_receipt_meta: Optional[Dict[str, Any]] = None
    top_model_versions: List[str] = []

    for sid in ordered_stage_ids:
        dec = planned_decisions.get(sid) or {}
        prog = progress_by_id.get(sid) or {}
        term = _as_mapping(terminals.get(sid))
        stage_model_key = (
            _clean_str(dec.get("model_key"))
            or _infer_known_stage_model_key(sid)
            or (model_id if sid == model_id or len(ordered_stage_ids) == 1 else None)
        )
        planned_backend = _normalize_backend_token(dec.get("backend"))
        matching_records = [
            rec for rec in observed_records
            if _stage_matches_record(
                sid,
                stage_model_key,
                rec,
                planned_backend=planned_backend,
                multi_stage=len(ordered_stage_ids) > 1,
            )
        ]
        rec_status = next(
            (_clean_str(rec.get("status")) for rec in matching_records if _clean_str(rec.get("status"))),
            None,
        )
        stage_state = (
            _clean_str(term.get("status"))
            or rec_status
            or _clean_str(prog.get("state"))
            or ("planned" if is_preview else (status if status in _TERMINAL_JOB_STATUSES else "unknown"))
        )

        planned_variant = _clean_str(dec.get("effective_variant"))
        eligibility_status = _clean_str(dec.get("eligibility_status"))

        observed_backend: Optional[str] = None
        observed_variant: Optional[str] = None
        stage_model_version: Optional[str] = None
        receipt_info: Dict[str, Any] = {
            "implementation_revision": IMPLEMENTATION_REVISION_UNKNOWN,
            "status": "unknown",
            "reason": "missing_build_receipt",
            "sha256": None,
            "upstream_commit": None,
            "cpp_submodule_commit": None,
            "patch_set_sha256": None,
        }
        for rec in matching_records:
            if observed_backend is None:
                observed_backend = _record_observed_backend(rec)
            if observed_variant is None:
                observed_variant = _extract_variant_from_record(rec)
            if stage_model_version is None:
                stage_model_version = _extract_model_version(rec)
            candidate_receipt = _extract_receipt_identity(rec, backend=observed_backend or planned_backend)
            if candidate_receipt["status"] == "verified" and receipt_info["status"] != "verified":
                receipt_info = candidate_receipt
            elif candidate_receipt["status"] == "unverified" and receipt_info["status"] == "unknown":
                receipt_info = candidate_receipt

        if stage_model_version and stage_model_version not in top_model_versions:
            top_model_versions.append(stage_model_version)

        stage_deviations: List[Dict[str, Any]] = []
        raw_reasons = dec.get("reason")
        reason_list: List[str] = []
        if isinstance(raw_reasons, list):
            reason_list.extend(r for r in (_clean_str(item) for item in raw_reasons) if r)
        elif isinstance(raw_reasons, str) and raw_reasons.strip():
            reason_list.append(raw_reasons.strip())
        fallback_reason = _clean_str(dec.get("fallback_reason")) or next(
            (_clean_str(rec.get("fallback_reason")) for rec in matching_records if _clean_str(rec.get("fallback_reason"))),
            None,
        )
        if fallback_reason and fallback_reason not in reason_list:
            reason_list.append(fallback_reason)
        for r_text in reason_list:
            stage_deviations.append({
                "stage_id": sid,
                "code": r_text,
                "message": f"{sid}: {r_text.replace('_', ' ')}",
                "severity": "info" if eligibility_status == "disabled" else "warning",
            })

        if is_preview:
            obs_kind = "preview_intent"
            eff_backend = planned_backend or IMPLEMENTATION_REVISION_UNKNOWN
            eff_variant = planned_variant
            stage_impl_rev: Optional[str] = None
            build_receipt_status = "pending"
        else:
            stage_has_receipt = observed_backend is not None or receipt_info["status"] in {"verified", "unverified"}
            if stage_has_receipt:
                any_observed_stage = True
                obs_kind = "observed"
                eff_backend = observed_backend or planned_backend or IMPLEMENTATION_REVISION_UNKNOWN
                eff_variant = observed_variant or planned_variant
                stage_impl_rev = receipt_info["implementation_revision"]
                build_receipt_status = receipt_info["status"]
                if receipt_info["status"] == "verified":
                    if stage_impl_rev not in verified_revisions:
                        verified_revisions.append(stage_impl_rev)
                    if first_receipt_meta is None:
                        first_receipt_meta = receipt_info
                elif receipt_info["status"] == "unverified":
                    any_unverified_receipt = True
                    any_partial_stage = True
                    stage_deviations.append({
                        "stage_id": sid,
                        "code": receipt_info.get("reason") or "unverified_build_receipt",
                        "message": f"{sid}: build receipt unverified ({receipt_info.get('reason') or 'unknown reason'}); implementation revision reported as unknown.",
                        "severity": "warning",
                    })
                elif eff_backend == "colabfold_cuda":
                    # colabfold_cuda stage without immutable build receipt stays unknown and partial.
                    any_missing_evidence_stage = True
            elif planned_backend is not None and status in _ACTIVE_JOB_STATUSES and stage_state in {"planned", "running"}:
                obs_kind = "preview_intent"
                eff_backend = planned_backend
                eff_variant = planned_variant
                stage_impl_rev = None
                build_receipt_status = "pending"
                any_partial_stage = True
            elif planned_backend is not None and persisted_decisions:
                any_observed_stage = True
                any_missing_evidence_stage = True
                obs_kind = "partial"
                eff_backend = planned_backend
                eff_variant = planned_variant
                stage_impl_rev = IMPLEMENTATION_REVISION_UNKNOWN
                build_receipt_status = "unknown"
            else:
                any_missing_evidence_stage = True
                obs_kind = "unknown"
                eff_backend = IMPLEMENTATION_REVISION_UNKNOWN
                eff_variant = observed_variant or planned_variant
                stage_impl_rev = IMPLEMENTATION_REVISION_UNKNOWN
                build_receipt_status = "unknown"

            if planned_backend and observed_backend and planned_backend != observed_backend:
                any_partial_stage = True
                stage_deviations.append({
                    "stage_id": sid,
                    "code": "backend_deviation",
                    "message": f"{sid}: planned {planned_backend} but observed {observed_backend}.",
                    "severity": "warning",
                })
            if planned_variant and observed_variant and planned_variant != observed_variant:
                any_partial_stage = True
                stage_deviations.append({
                    "stage_id": sid,
                    "code": "variant_deviation",
                    "message": f"{sid}: planned variant {planned_variant} but observed {observed_variant}.",
                    "severity": "warning",
                })
            if stage_state in {"failed", "cancelled", "canceled", "skipped", "partial", "not_observed"}:
                any_partial_stage = True
                stage_deviations.append({
                    "stage_id": sid,
                    "code": f"stage_{stage_state}",
                    "message": f"{sid}: stage ended with state {stage_state}.",
                    "severity": "error" if stage_state == "failed" else "warning",
                })

        all_deviations.extend(stage_deviations)
        stage_entries.append({
            "stage_id": sid,
            "label": _clean_str(prog.get("label")) or sid,
            "model_key": stage_model_key,
            "state": stage_state,
            "observation_kind": obs_kind,
            "backend": eff_backend,
            "planned_backend": planned_backend,
            "effective_variant": eff_variant,
            "model_version": stage_model_version,
            "implementation_revision": stage_impl_rev,
            "build_receipt_status": build_receipt_status,
            "build_provenance_sha256": receipt_info.get("sha256") if not is_preview else None,
            "eligibility_status": eligibility_status,
            "deviations": stage_deviations,
        })

    # Boltz-2 pre-ranking sample accounting deviations (R1.12)
    accounting = provenance.get("boltz2_sample_accounting")
    accounting_summary: Optional[Dict[str, Any]] = None
    has_partial_accounting = False
    if isinstance(accounting, Mapping) and (accounting.get("schema_name") == "boltz2_sample_accounting" or any(k in accounting for k in ("expected_sample_count", "requested_samples", "observed_sample_count", "ingested_samples", "missing_samples", "duplicate_occurrences", "duplicate_samples", "extra_samples", "incomplete_roles", "complete"))):
        acc_devs, accounting_summary, has_partial_accounting = _boltz2_accounting_deviations(accounting)
        all_deviations.extend(acc_devs)

    # Result integrity partial state
    integrity = _as_mapping(provenance.get("result_integrity"))
    if integrity.get("partial") is True:
        has_partial_accounting = True
        all_deviations.append({
            "stage_id": model_id,
            "code": "partial_result_integrity",
            "message": str(integrity.get("error") or "Only partial results were persisted."),
            "severity": "warning",
        })

    # Deduplicate deviations while preserving order
    deduped_deviations: List[Dict[str, Any]] = []
    seen_dev_keys: set[tuple[str, str]] = set()
    for dev in all_deviations:
        dk = (str(dev.get("stage_id") or ""), str(dev.get("code") or ""))
        if dk not in seen_dev_keys:
            seen_dev_keys.add(dk)
            deduped_deviations.append(dev)

    # Top-level classification: preview_intent vs execution_observation vs partial_observation vs legacy_unknown
    if is_preview:
        evidence_kind = "preview_intent"
        label_basis = "planned_intent"
        top_impl_rev: Optional[str] = None
        build_receipt: Dict[str, Any] = {
            "status": "pending",
            "label": "Pending execution",
            "sha256": None,
            "upstream_commit": None,
            "cpp_submodule_commit": None,
            "patch_set_sha256": None,
            "revisions": [],
        }
    elif not any_observed_stage and not verified_revisions and not any_unverified_receipt:
        evidence_kind = "legacy_unknown"
        label_basis = "legacy_unrecorded"
        top_impl_rev = IMPLEMENTATION_REVISION_UNKNOWN
        build_receipt = {
            "status": "unknown",
            "label": IMPLEMENTATION_REVISION_UNKNOWN,
            "sha256": None,
            "upstream_commit": None,
            "cpp_submodule_commit": None,
            "patch_set_sha256": None,
            "revisions": [],
        }
    else:
        is_partial = (
            any_partial_stage
            or has_partial_accounting
            or any_missing_evidence_stage
            or status in _ACTIVE_JOB_STATUSES
        )
        evidence_kind = "partial_observation" if is_partial else "execution_observation"
        label_basis = "partial_worker_receipt" if is_partial else "worker_receipt"
        if len(verified_revisions) == 1 and not any_unverified_receipt:
            top_impl_rev = verified_revisions[0]
            receipt_status = "verified"
        elif len(verified_revisions) > 1 and not any_unverified_receipt:
            top_impl_rev = "mixed"
            receipt_status = "verified"
        elif any_unverified_receipt:
            top_impl_rev = IMPLEMENTATION_REVISION_UNKNOWN
            receipt_status = "unverified"
        else:
            top_impl_rev = IMPLEMENTATION_REVISION_UNKNOWN
            receipt_status = "unknown"
        build_receipt = {
            "status": receipt_status,
            "label": " / ".join(verified_revisions) if top_impl_rev == "mixed" else top_impl_rev,
            "sha256": first_receipt_meta.get("sha256") if first_receipt_meta else None,
            "upstream_commit": first_receipt_meta.get("upstream_commit") if first_receipt_meta else None,
            "cpp_submodule_commit": first_receipt_meta.get("cpp_submodule_commit") if first_receipt_meta else None,
            "patch_set_sha256": first_receipt_meta.get("patch_set_sha256") if first_receipt_meta else None,
            "revisions": verified_revisions,
        }

    backends = _dedupe_preserve_order([s["backend"] for s in stage_entries if s.get("backend")])
    concrete_backends = [b for b in backends if b != IMPLEMENTATION_REVISION_UNKNOWN]
    has_mixed_backends = len(concrete_backends) > 1
    variants = _dedupe_preserve_order([s["effective_variant"] for s in stage_entries if s.get("effective_variant")])

    # Reuse links (never duplicate raw manifests, never expose a log viewer here).
    links: List[Dict[str, str]] = []
    if job_id:
        encoded_id = quote(job_id, safe="")
        links.append({"rel": "job", "label": "Job record", "href": f"/api/jobs/{encoded_id}"})
        links.append({"rel": "stages", "label": "Stage progress", "href": f"/api/jobs/{encoded_id}/stages"})

    return {
        "schema": EXECUTION_READBACK_SCHEMA,
        "evidence_kind": evidence_kind,
        "is_preview": is_preview,
        "label_basis": label_basis,
        "has_mixed_backends": has_mixed_backends,
        "backends": backends or [IMPLEMENTATION_REVISION_UNKNOWN],
        "effective_variant": variants[0] if len(variants) == 1 else None,
        "effective_variants": variants,
        "model_version": top_model_versions[0] if top_model_versions else None,
        "implementation_revision": top_impl_rev,
        "build_receipt": build_receipt,
        "stages": stage_entries,
        "deviations": deduped_deviations,
        "available_evidence": {
            "has_stage_decisions": bool(planned_decisions),
            "has_build_receipt": bool(verified_revisions),
            "has_publication_receipt": isinstance(hydrated_pub, Mapping) and bool(hydrated_pub),
            "has_sample_accounting": accounting_summary is not None,
            "sample_accounting_summary": accounting_summary,
            "links": links,
        },
        "live_install_consulted": False,
    }


def build_preview_execution_readback(
    model_id: str,
    params: Optional[Mapping[str, Any]] = None,
    *,
    mode: Optional[str] = None,
    target_id: Optional[str] = None,
    stage_decisions: Any = None,
) -> Dict[str, Any]:
    """Build an explicit R1.13 preview-intent readback without writing or consulting live installs."""
    pseudo_job = {
        "id": None,
        "model_id": model_id,
        "mode": mode,
        "status": "preview",
        "params": dict(params or {}),
        "provenance": {},
        "execution_target_id": target_id,
    }
    return build_execution_readback(
        pseudo_job,
        execution_stages=[],
        preview=True,
        stage_decisions=stage_decisions,
    )


def _public_job_params(job: Any) -> dict[str, Any]:
    from services.execution_ownership import strip_execution_metadata
    from services.resource_usage_evidence import strip_resource_execution_metadata

    return strip_execution_metadata(strip_resource_execution_metadata(job.params))


async def read_job(
    session: AsyncSession,
    job_id: str,
    projection: Optional[Literal["binder_navigation"]] = None,
) -> JobResponse | BinderNavigationJob | None:
    """Read one Job as its public response; None when it does not exist."""
    if projection == "binder_navigation":
        row = (await session.execute(select(*navigation_columns()).where(Job.id == job_id))).mappings().one_or_none()
        if row is None:
            return None
        return navigation_job(row)
    result = await session.execute(select(Job).where(Job.id == job_id))
    job = result.scalar_one_or_none()
    
    if not job:
        return None

    # Get design count
    design_count_query = select(func.count(Design.id)).where(Design.job_id == job.id)
    design_count = (await session.execute(design_count_query)).scalar()
    if (design_count or 0) == 0:
        child_design_count_query = (
            select(func.count(Design.id))
            .select_from(Job)
            .join(Design, Design.job_id == Job.id)
            .where(Job.parent_job_id == job.id)
        )
        child_design_count = (await session.execute(child_design_count_query)).scalar()
        if child_design_count:
            design_count = child_design_count
    if (design_count or 0) == 0:
        review_count = _review_candidate_count(job)
        if review_count is not None:
            design_count = review_count
    completed_stages, stage_outputs = _resolve_stage_state_for_response(job)
    native_result_count = 0
    if (design_count or 0) == 0 and job.status in {JobStatus.COMPLETED.value, JobStatus.AWAITING_INPUT.value}:
        from services.rfd4_proteina_results import native_result_counts
        native_result_count = (await native_result_counts(session, [job.id])).get(job.id, 0)
    conformational_mapping_request_id = None
    if job.model_id == "conformational_mapping":
        conformational_mapping_request_id = await session.scalar(
            select(ConformationalMappingRequest.request_id).where(
                ConformationalMappingRequest.job_id == job.id,
            )
        )

    execution_stages = project_execution_stages(job)
    design_provenances: List[Dict[str, Any]] = []
    if (
        (design_count or 0) > 0
        and str(job.model_id or "").strip().lower() != "nanopore"
        and not _provenance_has_build_receipt(job.provenance)
    ):
        prov_rows = (
            await session.execute(
                select(Design.provenance, Design.producer_model_id, Design.source_stage)
                .where(Design.job_id == job.id)
                .limit(16)
            )
        ).all()
        design_provenances = [
            {
                "provenance": row[0],
                "producer_model_id": row[1],
                "source_stage": row[2],
            }
            for row in prov_rows
            if isinstance(row[0], dict)
        ]
    execution_readback = build_execution_readback(
        job,
        execution_stages=execution_stages,
        design_provenances=design_provenances,
    )
    base_provenance = dict(job.provenance) if isinstance(job.provenance, dict) else {}
    public_provenance = {**base_provenance, "execution_readback": execution_readback}

    return JobResponse(
        id=job.id,
        name=job.name,
        status=job.status,
        model_id=job.model_id,
        mode=job.mode,
        params=_public_job_params(job),
        created_at=job.created_at,
        started_at=job.started_at,
        completed_at=job.completed_at,
        output_dir=_public_job_output_dir(job),
        error_message=job.error_message,
        design_count=design_count or 0,
        requested_design_count=_resolve_requested_design_count(job),
        batch_id=job.batch_id,
        batch_name=job.batch_name,
        parent_job_id=job.parent_job_id,
        child_stage=job.child_stage,
        lineage_root_job_id=job.lineage_root_job_id,
        stage_family=job.stage_family,
        stage_mode=job.stage_mode,
        source_stage_job_id=job.source_stage_job_id,
        source_stage_family=job.source_stage_family,
        source_stage_mode=job.source_stage_mode,
        source_selection_manifest_path=job.source_selection_manifest_path,
        source_selection_count=job.source_selection_count,
        selected_input_artifact_class=job.selected_input_artifact_class,
        selected_input_schema_version=job.selected_input_schema_version,
        selection_source_type=job.selection_source_type,
        selection_source_job_id=job.selection_source_job_id,
        selection_dataset_name=job.selection_dataset_name,
        selected_loop_scope=job.selected_loop_scope,
        provenance=public_provenance,
        saved_selection_sets=_serialized_saved_review_filter_sets(job),
        pinned_gpu=job.pinned_gpu,
        execution_target_id=job.execution_target_id,
        execution_source_revision=job.execution_source_revision,
        execution_source_tree=job.execution_source_tree,
        execution_bundle_sha256=job.execution_bundle_sha256,
        remote_attempt_id=job.remote_attempt_id,
        remote_state=job.remote_state,
        execution_stages=execution_stages,
        current_stage=job.current_stage,
        completed_stages=completed_stages,
        stage_outputs=stage_outputs,
        awaiting_input=job.awaiting_input,
        awaiting_stage=job.awaiting_stage,
        awaiting_payload=job.awaiting_payload,
        decision_history=job.decision_history,
        native_result_count=native_result_count,
        conformational_mapping_request_id=conformational_mapping_request_id,
    )


class SavedReviewFilterSet(BaseModel):
    """Saved review dataset stored in awaiting_payload."""
    id: str
    name: str
    created_at: str
    visible_count: Optional[int] = None
    source_total_count: Optional[int] = None
    design_ids: List[str] = Field(default_factory=list)
    filter_state: Dict[str, Any] = Field(default_factory=dict)
    candidate_refs: list[CandidateRef] = Field(default_factory=list)
    revision: int = Field(default=1, ge=1)
    ranking: Dict[str, Any] = Field(default_factory=dict)
    final_designation: Dict[str, Any] | None = None
