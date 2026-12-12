from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Any, Awaitable, Callable, Dict, Sequence
import hashlib
import inspect
import json

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import load_only

from database import Design, Job
from paths import resolve_runtime_data_path
from services.aligned_error_utils import fingerprint_aligned_error_artifact
from services.result_contracts import resolve_result_contract


def _persisted_job_design_contract(design: Design):
    return resolve_result_contract(review_profile_id=design.review_profile_id)


_COHORT_STATS_CAPABILITIES = frozenset({
    "antibody_backbone_metrics",
    "complex_interface_metrics",
    "structure_confidence_metrics",
    "de_novo_generation_metrics",
    "sequence_design_metrics",
    "ppiflow_maturation_metrics",
})


def _design_supports_binder_metrics(design: Design) -> bool:
    capabilities = _persisted_job_design_contract(design).viewer_capabilities
    return "antibody_backbone_metrics" in capabilities or "complex_interface_metrics" in capabilities


def _design_supports_cohort_stats(design: Design) -> bool:
    capabilities = _persisted_job_design_contract(design).viewer_capabilities
    return bool(set(capabilities) & _COHORT_STATS_CAPABILITIES)


def _design_supports_job_analysis(design: Design, analysis_type: str) -> bool:
    contract = _persisted_job_design_contract(design)
    if not contract.analysis_contract_id or contract.analysis_contract_id == "unsupported_legacy":
        return False
    if analysis_type in {JOB_AA_COMPOSITION_ANALYSIS, JOB_CDR_LOGO_PACK_ANALYSIS}:
        return "antibody_backbone_metrics" in contract.viewer_capabilities
    if analysis_type in {JOB_CORRELATION_MATRIX_ANALYSIS, JOB_METRIC_SUMMARY_ANALYSIS}:
        return _design_supports_cohort_stats(design)
    return False


STRUCTURE_SUMMARY_ANALYSIS = "structure_summary"
CONTACT_MAP_ANALYSIS = "contact_map"
CHAIN_METRICS_ANALYSIS = "chain_metrics"
FAMPNN_PSCE_PROFILE_ANALYSIS = "fampnn_psce_profile"
PAE_MATRIX_ANALYSIS = "pae_matrix"
IPSAE_INTERFACE_ANALYSIS = "ipsae_interface"
BINDER_POSE_COMPARISON_ANALYSIS = "binder_pose_comparison"
ANTIBODY_ANNOTATION_PACK_ANALYSIS = "antibody_annotation_pack"
JOB_METRIC_SUMMARY_ANALYSIS = "job_metric_summary"
JOB_CORRELATION_MATRIX_ANALYSIS = "job_correlation_matrix"
JOB_AA_COMPOSITION_ANALYSIS = "job_aa_composition"
JOB_CDR_LOGO_PACK_ANALYSIS = "job_cdr_logo_pack"
MD_CONVERGENCE_DIAGNOSTICS_ANALYSIS = "md_convergence_diagnostics"
CONFORNETS_MDS_ANALYSIS = "confornets_mds"
FRUSTRATOMETER_SUMMARY_ANALYSIS = "frustratometer_summary"
SELECTION_METRIC_SUMMARY_ANALYSIS = "selection_metric_summary"
SELECTION_BATCH_SUMMARY_ANALYSIS = "selection_batch_summary"
COHORT_STRUCTURAL_COMPARE_ANALYSIS = "cohort_structural_compare_v1"
STRUCTURAL_CROSS_ANALYSIS_V1 = "structural_cross_analysis_v1"
STRUCTURAL_SURFACE_V1 = "structural_surface_v1"
CONFORMATIONAL_POPULATION_ANALYSIS = "conformational_population"
PROTEIN_FACTORIAL_MATRIX_V1 = "protein_factorial_matrix_v1"
PROTEIN_CALIBRATION_SCREENING_V1 = "protein_calibration_screening_v1"
PROTEIN_PAIRED_COMPARE_V1 = "protein_paired_compare_v1"
PROTEIN_COHORT_GROUP_COMPARE_V1 = "protein_cohort_group_compare_v1"

TOOLKIT_BACKED_ANALYSIS_TYPES = frozenset({
    JOB_METRIC_SUMMARY_ANALYSIS,
    JOB_CORRELATION_MATRIX_ANALYSIS,
    SELECTION_METRIC_SUMMARY_ANALYSIS,
    SELECTION_BATCH_SUMMARY_ANALYSIS,
    COHORT_STRUCTURAL_COMPARE_ANALYSIS,
    STRUCTURAL_CROSS_ANALYSIS_V1,
    STRUCTURAL_SURFACE_V1,
    CONFORMATIONAL_POPULATION_ANALYSIS,
    FRUSTRATOMETER_SUMMARY_ANALYSIS,
})

_VALID_CORRELATION_METHODS = frozenset({"pearson", "spearman", "kendall"})
_VALID_P_ADJUST_METHODS = frozenset({"benjamini_hochberg", "holm", "bonferroni", "none"})

AnalysisParamsBuilder = Callable[[dict[str, Any] | None], dict[str, Any]]
InputSignatureBuilder = Callable[[Any, dict[str, Any], AsyncSession], str | Awaitable[str]]


@dataclass(frozen=True)
class AnalysisDefinition:
    analysis_type: str
    subject_kind: str
    version: str
    resource_class: str
    normalize_params: AnalysisParamsBuilder
    build_input_signature: InputSignatureBuilder
    toolkit_backed: bool = False
    persists_result_json: bool = False


def _json_hash(payload: dict[str, Any]) -> str:
    encoded = json.dumps(payload, sort_keys=True, separators=(",", ":"), default=str)
    return hashlib.sha256(encoded.encode("utf-8")).hexdigest()


def _structure_fingerprint(path_str: str | None) -> dict[str, Any]:
    path = Path(path_str or "").expanduser()
    resolved = resolve_runtime_data_path(path)
    if not resolved.exists():
        raise ValueError(f"Structure file not found: {resolved}")
    stat = resolved.stat()
    return {
        "path": str(resolved),
        "size": int(stat.st_size),
        "mtime_ns": int(stat.st_mtime_ns),
    }


def _normalize_bool(value: Any, default: bool) -> bool:
    if value is None:
        return default
    if isinstance(value, bool):
        return value
    normalized = str(value).strip().lower()
    if normalized in {"1", "true", "yes", "on"}:
        return True
    if normalized in {"0", "false", "no", "off"}:
        return False
    return default


def _normalize_design_id_list(value: Any) -> list[str]:
    if isinstance(value, str):
        raw_items = value.split(",")
    elif isinstance(value, Sequence):
        raw_items = list(value)
    else:
        raw_items = []
    cleaned = sorted({str(item).strip() for item in raw_items if str(item).strip()})
    return cleaned


async def scientific_contract_revision(design: Design, session: AsyncSession) -> int | None:
    """Read launch authority, never a Design/user-supplied provenance claim."""
    from services.core_protein_scientific_contract import revision_for_job
    job = await session.scalar(
        select(Job).options(load_only(Job.id, Job.provenance)).where(Job.id == design.job_id)
    )
    return revision_for_job(job)


async def scientific_contract_revisions(designs, session: AsyncSession) -> dict[str, int | None]:
    """Resolve revisions for a page of designs with one Job read per Job."""
    from services.core_protein_scientific_contract import revision_for_job
    job_ids = {design.job_id for design in designs if design.job_id}
    if not job_ids:
        return {}
    jobs = (await session.execute(
        select(Job).options(load_only(Job.id, Job.provenance)).where(Job.id.in_(job_ids))
    )).scalars().all()
    return {job.id: revision_for_job(job) for job in jobs}


def unavailable_scientific_identity(design: Design, metric: str, reason: str) -> dict[str, Any]:
    return {
        "schema_name": "core_protein_viewer_metric", "schema_version": 1,
        "contract_revision": 1, "design_id": design.id, "design_name": design.name,
        "metric": metric, "status": "unavailable", "reason": reason,
        "document": None, "artifact_sha256": None, "producer_binding": None,
        "row_axis": None, "column_axis": None,
        "sampled_row_indices": None, "sampled_column_indices": None,
        "native_shape": None, "native_row_positions": None, "native_column_positions": None, "pae_matrix": None, "size": None,
    }


async def build_analysis_input_signature(
    definition: AnalysisDefinition,
    subject: Any,
    params: dict[str, Any],
    session: AsyncSession,
    *,
    native_selection=None,
) -> str:
    if (definition.subject_kind == "design" and definition.analysis_type in {PAE_MATRIX_ANALYSIS, CHAIN_METRICS_ANALYSIS, IPSAE_INTERFACE_ANALYSIS}
            and await scientific_contract_revision(subject, session) == 1):
        from services.core_protein_scientific_contract import verified_native_spatial_design
        owner = await session.scalar(select(Job).where(Job.id == subject.job_id))
        owner_model = getattr(owner, "model_id", None)
        identity = {"core_protein_scientific_contract": 1, "viewer_identity_adapter": 4,
            "design_id": subject.id, "analysis_type": definition.analysis_type, "params": params}
        if definition.analysis_type == IPSAE_INTERFACE_ANALYSIS:
            identity.update(native_ipsae_adapter=1,
                binder_round_step=(owner.provenance or {}).get('binder_round_step') if owner else None,
                complex_components=(owner.params or {}).get('complex_components') if owner else None)
            identity.update(review_profile_id=subject.review_profile_id,
                review_role_map=subject.review_role_map,
                detected_antibody_chains=subject.detected_antibody_chains,
                detected_target_chain=subject.detected_target_chain,
                producer_record=subject.confidence_metrics)
        if definition.analysis_type == CHAIN_METRICS_ANALYSIS:
            req_roles = ("structure", "metrics", "ledger")
            sig_roles = frozenset({"structure", "metrics", "manifest", "ledger"})
        else:
            req_roles = ("structure", "pae", "ledger")
            sig_roles = frozenset({"structure", "pae", "manifest", "ledger", "native_confidence"})
        try:
            selected = native_selection or await verified_native_spatial_design(
                subject, session, required_roles=req_roles, parse_native=False, verify_only=True, job=owner,
            )
            if selected["design_id"] != subject.id:
                raise ValueError("foreign selected snapshot")
            artifacts = selected.get("artifacts") or {}
            sig_artifacts = {
                role: {"path": art["path"], "sha256": art["sha256"]}
                for role, art in sorted(artifacts.items())
                if isinstance(art, dict) and role in sig_roles and "path" in art and "sha256" in art
            }
            if "structure" not in sig_artifacts:
                raise ValueError("missing required structure artifact")
            if definition.analysis_type == CHAIN_METRICS_ANALYSIS:
                if "metrics" not in sig_artifacts:
                    raise ValueError("missing required metrics artifact")
            elif owner_model != "esmfold2":
                if "pae" not in sig_artifacts:
                    raise ValueError("missing required pae artifact")
        except (ValueError, TypeError, KeyError, IndexError, OSError, RuntimeError):
            # This distinct namespace can only cache unavailable results. It
            # never falls back to legacy paths or reuses a prior healthy run.
            return _json_hash({**identity, "status": "unavailable"})
        raw_block = selected.get("block")
        compact_block = (
            {k: v for k, v in raw_block.items() if k != "metrics"}
            if isinstance(raw_block, dict)
            else raw_block
        )
        sig_payload = {
            **identity,
            "status": "ok",
            "artifacts": sig_artifacts,
            "block": compact_block,
            "source_kind": selected.get("source_kind"),
            "producer_dialect": selected.get("producer_dialect"),
            "producer_version": selected.get("producer_version"),
            "publication_sha256": selected.get("publication_sha256"),
        }
        raw_native = selected.get("native")
        if isinstance(raw_native, dict) and "confidence_dialect" in raw_native:
            sig_payload["confidence_dialect"] = raw_native.get("confidence_dialect")
        return _json_hash(sig_payload)
    value = definition.build_input_signature(subject, params, session)
    if inspect.isawaitable(value):
        value = await value
    if definition.subject_kind == "design" and definition.analysis_type in {
        PAE_MATRIX_ANALYSIS, CHAIN_METRICS_ANALYSIS, CONTACT_MAP_ANALYSIS,
    } and await scientific_contract_revision(subject, session) == 1:
        return _json_hash({"legacy_signature": str(value), "core_protein_scientific_contract": 1,
                           "viewer_identity_adapter": 1, "candidate_id": subject.id})
    return str(value)


def normalize_structure_summary_params(raw: dict[str, Any] | None) -> dict[str, Any]:
    return {}


def normalize_contact_map_params(raw: dict[str, Any] | None) -> dict[str, Any]:
    params = dict(raw or {})
    max_size = params.get("max_size", 300)
    try:
        max_size_value = int(max_size)
    except (TypeError, ValueError):
        max_size_value = 300
    max_size_value = max(50, min(max_size_value, 500))
    return {"max_size": max_size_value}


def normalize_chain_metrics_params(raw: dict[str, Any] | None) -> dict[str, Any]:
    del raw
    return {}


def normalize_fampnn_psce_profile_params(raw: dict[str, Any] | None) -> dict[str, Any]:
    params = dict(raw or {})
    if set(params) - {"chain_id", "ignore_cbeta"}:
        raise ValueError("Unknown pSCE analysis parameter")
    if "chain_id" in params and (not isinstance(params["chain_id"], str) or not params["chain_id"].strip()):
        raise ValueError("pSCE chain_id must be an explicit chain or all_chains")
    if "ignore_cbeta" in params and type(params["ignore_cbeta"]) is not bool:
        raise ValueError("pSCE ignore_cbeta must be boolean")
    return params


def normalize_pae_matrix_params(raw: dict[str, Any] | None) -> dict[str, Any]:
    params = dict(raw or {})
    max_size = params.get("max_size", 200)
    try:
        max_size_value = int(max_size)
    except (TypeError, ValueError):
        max_size_value = 200
    max_size_value = max(50, min(max_size_value, 1024))
    return {"max_size": max_size_value}


def normalize_ipsae_interface_params(raw: dict[str, Any] | None) -> dict[str, Any]:
    params = dict(raw or {})
    try:
        pae_cutoff = float(params.get("pae_cutoff", 10.0))
    except (TypeError, ValueError):
        pae_cutoff = 10.0
    try:
        dist_cutoff = float(params.get("dist_cutoff", 10.0))
    except (TypeError, ValueError):
        dist_cutoff = 10.0
    pae_cutoff = max(0.0, min(pae_cutoff, 50.0))
    dist_cutoff = max(0.0, min(dist_cutoff, 50.0))
    return {"pae_cutoff": pae_cutoff, "dist_cutoff": dist_cutoff}


def normalize_antibody_annotation_pack_params(raw: dict[str, Any] | None) -> dict[str, Any]:
    del raw
    return {}


def normalize_job_scope_params(raw: dict[str, Any] | None) -> dict[str, Any]:
    params = dict(raw or {})
    return {
        "include_children": _normalize_bool(params.get("include_children"), True),
        "design_ids": _normalize_design_id_list(params.get("design_ids")),
    }


def _normalize_histogram_bins(raw: Any, default: int = 10) -> int:
    if raw is None:
        return default
    if isinstance(raw, bool):
        raise ValueError("histogram_bins must be an integer between 2 and 200")
    try:
        value = int(raw)
    except (TypeError, ValueError) as exc:
        raise ValueError("histogram_bins must be an integer between 2 and 200") from exc
    if value < 2 or value > 200:
        raise ValueError("histogram_bins must be between 2 and 200")
    return value


def normalize_job_metric_summary_params(raw: dict[str, Any] | None) -> dict[str, Any]:
    params = dict(raw or {})
    return {
        "include_children": _normalize_bool(params.get("include_children"), True),
        "design_ids": _normalize_design_id_list(params.get("design_ids")),
        "histogram_bins": _normalize_histogram_bins(params.get("histogram_bins"), 10),
        "shared_bins": _normalize_bool(params.get("shared_bins"), False),
    }


def normalize_job_correlation_params(raw: dict[str, Any] | None) -> dict[str, Any]:
    params = dict(raw or {})
    method = str(params.get("method") or "pearson").strip().lower()
    if method not in _VALID_CORRELATION_METHODS:
        raise ValueError(f"Unsupported correlation method: {method}")
    p_adjust_method = str(params.get("p_adjust_method") or "benjamini_hochberg").strip().lower()
    if p_adjust_method not in _VALID_P_ADJUST_METHODS:
        raise ValueError(f"Unsupported p_adjust_method: {p_adjust_method}")
    return {
        "include_children": _normalize_bool(params.get("include_children"), True),
        "design_ids": _normalize_design_id_list(params.get("design_ids")),
        "method": method,
        "p_adjust_method": p_adjust_method,
    }


def normalize_selection_metric_summary_params(raw: dict[str, Any] | None) -> dict[str, Any]:
    params = dict(raw or {})
    return {
        "job_ids": _normalize_design_id_list(params.get("job_ids")),
        "design_ids": _normalize_design_id_list(params.get("design_ids")),
        "histogram_bins": _normalize_histogram_bins(params.get("histogram_bins"), 10),
        "shared_bins": _normalize_bool(params.get("shared_bins"), False),
    }


def normalize_selection_batch_summary_params(raw: dict[str, Any] | None) -> dict[str, Any]:
    params = dict(raw or {})
    return {
        "job_ids": _normalize_design_id_list(params.get("job_ids")),
        "histogram_bins": _normalize_histogram_bins(params.get("histogram_bins"), 10),
        "shared_bins": _normalize_bool(params.get("shared_bins"), False),
    }


def build_structure_summary_signature(design: Design, params: dict[str, Any], _session: AsyncSession) -> str:
    del params
    return _json_hash({
        "analysis_type": STRUCTURE_SUMMARY_ANALYSIS,
        "structure": _structure_fingerprint(design.pdb_path),
    })


def build_contact_map_signature(design: Design, params: dict[str, Any], _session: AsyncSession) -> str:
    return _json_hash({
        "analysis_type": CONTACT_MAP_ANALYSIS,
        "structure": _structure_fingerprint(design.pdb_path),
        "params": params,
    })


def build_chain_metrics_signature(design: Design, params: dict[str, Any], _session: AsyncSession) -> str:
    del params
    return _json_hash({
        "analysis_type": CHAIN_METRICS_ANALYSIS,
        "structure": _structure_fingerprint(design.pdb_path),
    })


def build_fampnn_psce_profile_signature(design: Design, params: dict[str, Any], _session: AsyncSession) -> str:
    from services.structure_utils import resolve_fampnn_psce_policy
    return _json_hash({
        "analysis_type": FAMPNN_PSCE_PROFILE_ANALYSIS,
        "structure": _structure_fingerprint(design.pdb_path),
        "params": params,
        "psce_policy": resolve_fampnn_psce_policy(design, params),
        "policy_adapter": 2,
    })


def _aligned_error_source_fingerprint(design: Design) -> dict[str, Any]:
    if not design.aligned_error_path or not design.aligned_error_format:
        raise ValueError(f"No raw aligned-error artifact is recorded for design {design.id}")
    return {
        "structure": _structure_fingerprint(design.pdb_path),
        "artifact": fingerprint_aligned_error_artifact(
            aligned_error_path=design.aligned_error_path,
            aligned_error_format=design.aligned_error_format,
            matrix_key=design.aligned_error_key,
        ),
    }


def build_pae_matrix_signature(design: Design, params: dict[str, Any], _session: AsyncSession) -> str:
    return _json_hash({
        "analysis_type": PAE_MATRIX_ANALYSIS,
        "source": _aligned_error_source_fingerprint(design),
        "params": params,
    })


def build_ipsae_interface_signature(design: Design, params: dict[str, Any], _session: AsyncSession) -> str:
    return _json_hash({
        "analysis_type": IPSAE_INTERFACE_ANALYSIS,
        "source": _aligned_error_source_fingerprint(design),
        "params": params,
        "review_profile_id": design.review_profile_id,
        "review_role_map": design.review_role_map if isinstance(design.review_role_map, dict) else {},
        "detected_antibody_chains": design.detected_antibody_chains,
        "detected_target_chain": design.detected_target_chain,
    })


def build_antibody_annotation_pack_signature(design: Design, params: dict[str, Any], _session: AsyncSession) -> str:
    del params
    return _json_hash({
        "analysis_type": ANTIBODY_ANNOTATION_PACK_ANALYSIS,
        "structure": _structure_fingerprint(design.pdb_path),
    })


async def _job_design_scope_rows(
    session: AsyncSession,
    job: Job,
    *,
    include_children: bool,
    design_ids: Sequence[str],
    columns: Sequence[Any],
) -> list[Design]:
    job_ids = [str(job.id)]
    if include_children:
        child_result = await session.execute(select(Job.id).where(Job.parent_job_id == str(job.id)))
        job_ids.extend(str(row[0]) for row in child_result.all())

    query = (
        select(Design)
        .options(load_only(*columns, Design.review_profile_id))
        .where(Design.job_id.in_(job_ids))
        .order_by(Design.id.asc())
    )
    if design_ids:
        query = query.where(Design.id.in_(list(design_ids)))
    result = await session.execute(query)
    return list(result.scalars().all())


async def correlation_scientific_scope(designs, session):
    """One canonical read path for cached computation and source-bound keys (no stats math)."""
    from services.scientific_analytics import (
        bulk_scalar_projections, cohort_structure, owning_jobs, partition_rows, serialize_cohort_metadata,
    )
    from services.core_protein_scientific_contract import revision_for_job
    owners = await owning_jobs(session, designs)
    rev1_designs = []
    rev1_owners = {}
    for design in designs:
        owner = owners.get(design.job_id)
        if owner is None or revision_for_job(owner) != 1:
            continue
        rev1_designs.append(design)
        rev1_owners[owner.id] = owner
    projections = (
        await bulk_scalar_projections(rev1_designs, rev1_owners, session)
        if rev1_designs
        else {}
    )
    owner_prov_digests = {
        job_id: _json_hash(owner.provenance or {})
        for job_id, owner in rev1_owners.items()
    }
    sources = []
    for design in rev1_designs:
        owner = rev1_owners[design.job_id]
        value = projections[design.id]
        sources.append({
            "id": design.id,
            "job_id": design.job_id,
            "revision": 1,
            "owner_model": owner.model_id,
            "owner_provenance_sha256": owner_prov_digests[design.job_id],
            "producer_record": design.confidence_metrics,
            "projection": {
                key: (
                    {k: v.model_dump(mode="json") if hasattr(v, "model_dump") else v for k, v in item.items()}
                    if isinstance(item, dict)
                    else (item.model_dump(mode="json") if hasattr(item, "model_dump") else item)
                )
                for key, item in value.items()
            },
        })
    legacy, grouped = await partition_rows(designs, owners, session, projections=projections)
    cohorts = []
    for key, rows in sorted(grouped.items()):
        meta = serialize_cohort_metadata(key, rows, include_pairs=True)
        struct = cohort_structure(rows, include_pairs=False)
        meta["columns"] = struct["columns"]
        cohorts.append(meta)
    return legacy, cohorts, sources


_JOB_METRIC_SUMMARY_FIELDS = (
    "plddt_overall",
    "plddt_binder",
    "pae_overall",
    "pae_interaction",
    "rmsd_binder",
    "rmsd_overall",
    "mpnn_score",
    "conf_score",
    "ptm",
    "rog",
    "ligand_iptm",
    "affinity_score",
    "binder_probability",
    "fampnn_psce",
    "maturation_interface_score",
    "maturation_rmsd",
    "maturation_delta_interface",
    "maturation_selected_interface_score",
    "maturation_selected_rmsd",
    "maturation_nonselected_rmsd",
    "ppiflow_objective_score",
    "ppiflow_primary_loop_rmsd",
    "frustration_high_count",
    "frustration_min_count",
    "frustration_pct_high",
)


async def build_job_metric_summary_signature(job: Job, params: dict[str, Any], session: AsyncSession) -> str:
    scope_params = {
        "include_children": bool(params.get("include_children", True)),
        "design_ids": list(params.get("design_ids") or []),
    }
    designs = await _job_design_scope_rows(
        session,
        job,
        include_children=scope_params["include_children"],
        design_ids=scope_params["design_ids"],
        columns=tuple(getattr(Design, column.key) for column in Design.__table__.columns),
    )
    designs = [design for design in designs if _design_supports_job_analysis(design, JOB_METRIC_SUMMARY_ANALYSIS)]
    designs, cohorts, sources = await correlation_scientific_scope(designs, session)
    payload = {
        "analysis_type": JOB_METRIC_SUMMARY_ANALYSIS,
        "job_id": str(job.id),
        "scope": scope_params,
        "designs": [
            {
                "id": design.id,
                "review_profile_id": design.review_profile_id,
                **{field: getattr(design, field, None) for field in _JOB_METRIC_SUMMARY_FIELDS},
            }
            for design in designs
        ],
    }
    if sources:
        payload.update(scientific_contract_revision=1, scientific_sources=sources, scientific_cohorts=cohorts)
    return _json_hash(payload)


def normalize_cohort_structural_compare_params(raw: dict[str, Any] | None) -> dict[str, Any]:
    from services.cohort_structural_analytics import (
        normalize_cohort_structural_compare_params as _normalize,
    )

    return _normalize(raw)


def normalize_structural_cross_analysis_params(raw: dict[str, Any] | None) -> dict[str, Any]:
    from services.structural_cross_analysis import (
        normalize_structural_cross_analysis_params as _normalize,
    )

    return _normalize(raw)


def normalize_structural_surface_params(raw: dict[str, Any] | None) -> dict[str, Any]:
    from services.structural_surface_analytics import (
        normalize_structural_surface_params as _normalize,
    )

    return _normalize(raw)


def normalize_conformational_population_params(raw: dict[str, Any] | None) -> dict[str, Any]:
    from services.populations_runner import (
        normalize_conformational_population_params as _normalize,
    )

    return _normalize(raw)


async def build_conformational_population_signature(
    subject: Any,
    params: dict[str, Any],
    session: AsyncSession,
) -> str:
    from services.populations_runner import (
        build_conformational_population_signature as _build,
    )

    return await _build(subject, params, session)


def normalize_protein_stats_selection_params(raw: dict[str, Any] | None) -> dict[str, Any]:
    return dict(raw or {})


def build_selection_input_signature(selection: Any, params: dict[str, Any], _session: AsyncSession) -> str:
    if isinstance(selection, dict):
        sig = str(selection.get("selection_signature") or selection.get("signature") or "").strip()
        if sig:
            return sig
        return _json_hash({"selection": selection, "scope": {k: params.get(k) for k in ("job_ids", "design_ids") if k in params}})
    return str(selection)


async def build_job_correlation_signature(job: Job, params: dict[str, Any], session: AsyncSession) -> str:
    scope_params = {
        "include_children": bool(params.get("include_children", True)),
        "design_ids": list(params.get("design_ids") or []),
    }
    designs = await _job_design_scope_rows(
        session,
        job,
        include_children=scope_params["include_children"],
        design_ids=scope_params["design_ids"],
        columns=tuple(getattr(Design, column.key) for column in Design.__table__.columns),
    )
    designs = [design for design in designs if _design_supports_job_analysis(design, JOB_CORRELATION_MATRIX_ANALYSIS)]
    designs, cohorts, sources = await correlation_scientific_scope(designs, session)
    payload = {
        "analysis_type": JOB_CORRELATION_MATRIX_ANALYSIS,
        "job_id": str(job.id),
        "params": scope_params,
        "designs": [
            {
                "id": design.id,
                "plddt_overall": design.plddt_overall,
                "plddt_binder": design.plddt_binder if _design_supports_binder_metrics(design) else None,
                "pae_overall": design.pae_overall,
                "pae_interaction": design.pae_interaction if _design_supports_binder_metrics(design) else None,
                "rmsd_binder": design.rmsd_binder if _design_supports_binder_metrics(design) else None,
                "rmsd_overall": design.rmsd_overall,
                "mpnn_score": design.mpnn_score,
                "conf_score": design.conf_score,
                "ptm": design.ptm,
                "rog": design.rog,
                "ligand_iptm": design.ligand_iptm if _design_supports_binder_metrics(design) else None,
                "affinity_score": design.affinity_score if _design_supports_binder_metrics(design) else None,
                "binder_probability": design.binder_probability if _design_supports_binder_metrics(design) else None,
            }
            for design in designs
        ],
    }
    if sources:
        payload.update(scientific_contract_revision=1, scientific_sources=sources, scientific_cohorts=cohorts)
    return _json_hash(payload)


async def build_job_aa_composition_signature(job: Job, params: dict[str, Any], session: AsyncSession) -> str:
    designs = await _job_design_scope_rows(
        session,
        job,
        include_children=bool(params.get("include_children", True)),
        design_ids=params.get("design_ids") or [],
        columns=(
            Design.id,
            Design.cdr_h1,
            Design.cdr_h2,
            Design.cdr_h3,
            Design.cdr_l1,
            Design.cdr_l2,
            Design.cdr_l3,
        ),
    )
    designs = [design for design in designs if _design_supports_job_analysis(design, JOB_AA_COMPOSITION_ANALYSIS)]
    payload = {
        "analysis_type": JOB_AA_COMPOSITION_ANALYSIS,
        "job_id": str(job.id),
        "params": params,
        "designs": [
            {
                "id": design.id,
                "cdr_h1": design.cdr_h1,
                "cdr_h2": design.cdr_h2,
                "cdr_h3": design.cdr_h3,
                "cdr_l1": design.cdr_l1,
                "cdr_l2": design.cdr_l2,
                "cdr_l3": design.cdr_l3,
            }
            for design in designs
        ],
    }
    return _json_hash(payload)


async def build_job_cdr_logo_signature(job: Job, params: dict[str, Any], session: AsyncSession) -> str:
    designs = await _job_design_scope_rows(
        session,
        job,
        include_children=bool(params.get("include_children", True)),
        design_ids=params.get("design_ids") or [],
        columns=(
            Design.id,
            Design.cdr_h1,
            Design.cdr_h2,
            Design.cdr_h3,
            Design.cdr_l1,
            Design.cdr_l2,
            Design.cdr_l3,
        ),
    )
    designs = [design for design in designs if _design_supports_job_analysis(design, JOB_CDR_LOGO_PACK_ANALYSIS)]
    payload = {
        "analysis_type": JOB_CDR_LOGO_PACK_ANALYSIS,
        "job_id": str(job.id),
        "params": params,
        "designs": [
            {
                "id": design.id,
                "cdr_h1": design.cdr_h1,
                "cdr_h2": design.cdr_h2,
                "cdr_h3": design.cdr_h3,
                "cdr_l1": design.cdr_l1,
                "cdr_l2": design.cdr_l2,
                "cdr_l3": design.cdr_l3,
            }
            for design in designs
        ],
    }
    return _json_hash(payload)


from services.binder_pose_comparison import normalize_params as normalize_pose_comparison_params, build_signature as build_pose_comparison_signature


ANALYSIS_DEFINITIONS: Dict[str, AnalysisDefinition] = {
    BINDER_POSE_COMPARISON_ANALYSIS: AnalysisDefinition(
        analysis_type=BINDER_POSE_COMPARISON_ANALYSIS, subject_kind="design",
        version="2026-09-25-v1", resource_class="cpu_light",
        normalize_params=normalize_pose_comparison_params,
        build_input_signature=build_pose_comparison_signature,
    ),
    STRUCTURE_SUMMARY_ANALYSIS: AnalysisDefinition(
        analysis_type=STRUCTURE_SUMMARY_ANALYSIS,
        subject_kind="design",
        version="2026-03-18-v1",
        resource_class="cpu_light",
        normalize_params=normalize_structure_summary_params,
        build_input_signature=build_structure_summary_signature,
    ),
    CONTACT_MAP_ANALYSIS: AnalysisDefinition(
        analysis_type=CONTACT_MAP_ANALYSIS,
        subject_kind="design",
        version="2026-03-18-v1",
        resource_class="cpu_heavy",
        normalize_params=normalize_contact_map_params,
        build_input_signature=build_contact_map_signature,
    ),
    CHAIN_METRICS_ANALYSIS: AnalysisDefinition(
        analysis_type=CHAIN_METRICS_ANALYSIS,
        subject_kind="design",
        version="2026-03-18-v1",
        resource_class="cpu_light",
        normalize_params=normalize_chain_metrics_params,
        build_input_signature=build_chain_metrics_signature,
    ),
    FAMPNN_PSCE_PROFILE_ANALYSIS: AnalysisDefinition(
        analysis_type=FAMPNN_PSCE_PROFILE_ANALYSIS,
        subject_kind="design",
        version="2026-09-12-policy-v2",
        resource_class="cpu_light",
        normalize_params=normalize_fampnn_psce_profile_params,
        build_input_signature=build_fampnn_psce_profile_signature,
    ),
    PAE_MATRIX_ANALYSIS: AnalysisDefinition(
        analysis_type=PAE_MATRIX_ANALYSIS,
        subject_kind="design",
        version="2026-03-21-v2",
        resource_class="cpu_heavy",
        normalize_params=normalize_pae_matrix_params,
        build_input_signature=build_pae_matrix_signature,
    ),
    IPSAE_INTERFACE_ANALYSIS: AnalysisDefinition(
        analysis_type=IPSAE_INTERFACE_ANALYSIS,
        subject_kind="design",
        version="2026-03-21-v1",
        resource_class="cpu_light",
        normalize_params=normalize_ipsae_interface_params,
        build_input_signature=build_ipsae_interface_signature,
    ),
    ANTIBODY_ANNOTATION_PACK_ANALYSIS: AnalysisDefinition(
        analysis_type=ANTIBODY_ANNOTATION_PACK_ANALYSIS,
        subject_kind="design",
        version="2026-03-18-v1",
        resource_class="cpu_light",
        normalize_params=normalize_antibody_annotation_pack_params,
        build_input_signature=build_antibody_annotation_pack_signature,
    ),
    JOB_METRIC_SUMMARY_ANALYSIS: AnalysisDefinition(
        analysis_type=JOB_METRIC_SUMMARY_ANALYSIS,
        subject_kind="job",
        version="2026-11-25-v1",
        resource_class="cpu_light",
        normalize_params=normalize_job_metric_summary_params,
        build_input_signature=build_job_metric_summary_signature,
        toolkit_backed=True,
    ),
    JOB_CORRELATION_MATRIX_ANALYSIS: AnalysisDefinition(
        analysis_type=JOB_CORRELATION_MATRIX_ANALYSIS,
        subject_kind="job",
        version="2026-03-18-v2",
        resource_class="cpu_heavy",
        normalize_params=normalize_job_correlation_params,
        build_input_signature=build_job_correlation_signature,
        toolkit_backed=True,
    ),
    SELECTION_METRIC_SUMMARY_ANALYSIS: AnalysisDefinition(
        analysis_type=SELECTION_METRIC_SUMMARY_ANALYSIS,
        subject_kind="selection",
        version="2026-11-25-v1",
        resource_class="cpu_light",
        normalize_params=normalize_selection_metric_summary_params,
        build_input_signature=build_selection_input_signature,
        toolkit_backed=True,
    ),
    SELECTION_BATCH_SUMMARY_ANALYSIS: AnalysisDefinition(
        analysis_type=SELECTION_BATCH_SUMMARY_ANALYSIS,
        subject_kind="selection",
        version="2026-11-25-v1",
        resource_class="cpu_light",
        normalize_params=normalize_selection_batch_summary_params,
        build_input_signature=build_selection_input_signature,
        toolkit_backed=True,
    ),
    COHORT_STRUCTURAL_COMPARE_ANALYSIS: AnalysisDefinition(
        analysis_type=COHORT_STRUCTURAL_COMPARE_ANALYSIS,
        subject_kind="selection",
        version="2026-12-05-v1",
        resource_class="cpu_heavy",
        normalize_params=normalize_cohort_structural_compare_params,
        build_input_signature=build_selection_input_signature,
        toolkit_backed=True,
        persists_result_json=True,
    ),
    STRUCTURAL_CROSS_ANALYSIS_V1: AnalysisDefinition(
        analysis_type=STRUCTURAL_CROSS_ANALYSIS_V1,
        subject_kind="selection",
        version="2026-12-06-v1",
        resource_class="cpu_heavy",
        normalize_params=normalize_structural_cross_analysis_params,
        build_input_signature=build_selection_input_signature,
        toolkit_backed=True,
        persists_result_json=True,
    ),
    STRUCTURAL_SURFACE_V1: AnalysisDefinition(
        analysis_type=STRUCTURAL_SURFACE_V1,
        subject_kind="selection",
        version="2026-12-06-v1",
        resource_class="cpu_heavy",
        normalize_params=normalize_structural_surface_params,
        build_input_signature=build_selection_input_signature,
        toolkit_backed=True,
        persists_result_json=True,
    ),
    CONFORMATIONAL_POPULATION_ANALYSIS: AnalysisDefinition(
        analysis_type=CONFORMATIONAL_POPULATION_ANALYSIS,
        subject_kind="selection",
        version="2026-12-12-v1",
        resource_class="cpu_heavy",
        normalize_params=normalize_conformational_population_params,
        build_input_signature=build_conformational_population_signature,
        toolkit_backed=True,
        persists_result_json=True,
    ),
    PROTEIN_FACTORIAL_MATRIX_V1: AnalysisDefinition(
        analysis_type=PROTEIN_FACTORIAL_MATRIX_V1,
        subject_kind="selection",
        version="2026-12-12-v1",
        resource_class="cpu_light",
        normalize_params=normalize_protein_stats_selection_params,
        build_input_signature=build_selection_input_signature,
        toolkit_backed=True,
        persists_result_json=True,
    ),
    PROTEIN_CALIBRATION_SCREENING_V1: AnalysisDefinition(
        analysis_type=PROTEIN_CALIBRATION_SCREENING_V1,
        subject_kind="selection",
        version="2026-12-12-v1",
        resource_class="cpu_light",
        normalize_params=normalize_protein_stats_selection_params,
        build_input_signature=build_selection_input_signature,
        toolkit_backed=True,
        persists_result_json=True,
    ),
    PROTEIN_PAIRED_COMPARE_V1: AnalysisDefinition(
        analysis_type=PROTEIN_PAIRED_COMPARE_V1,
        subject_kind="selection",
        version="2026-12-12-v1",
        resource_class="cpu_light",
        normalize_params=normalize_protein_stats_selection_params,
        build_input_signature=build_selection_input_signature,
        toolkit_backed=True,
        persists_result_json=True,
    ),
    PROTEIN_COHORT_GROUP_COMPARE_V1: AnalysisDefinition(
        analysis_type=PROTEIN_COHORT_GROUP_COMPARE_V1,
        subject_kind="selection",
        version="2026-12-12-v1",
        resource_class="cpu_light",
        normalize_params=normalize_protein_stats_selection_params,
        build_input_signature=build_selection_input_signature,
        toolkit_backed=True,
        persists_result_json=True,
    ),
    JOB_AA_COMPOSITION_ANALYSIS: AnalysisDefinition(
        analysis_type=JOB_AA_COMPOSITION_ANALYSIS,
        subject_kind="job",
        version="2026-03-18-v1",
        resource_class="cpu_heavy",
        normalize_params=normalize_job_scope_params,
        build_input_signature=build_job_aa_composition_signature,
    ),
    MD_CONVERGENCE_DIAGNOSTICS_ANALYSIS: AnalysisDefinition(
        analysis_type=MD_CONVERGENCE_DIAGNOSTICS_ANALYSIS,
        subject_kind="job",
        version="2026-11-26-v1",
        resource_class="cpu_light",
        normalize_params=normalize_job_scope_params,
        build_input_signature=lambda job, params, session: build_md_convergence_job_signature(job, params, session),
        toolkit_backed=True,
    ),
    FRUSTRATOMETER_SUMMARY_ANALYSIS: AnalysisDefinition(
        analysis_type=FRUSTRATOMETER_SUMMARY_ANALYSIS, subject_kind="job", version="2026-11-30-v2", resource_class="cpu_light",
        normalize_params=lambda raw: normalize_frustratometer_summary_params(raw),
        build_input_signature=lambda job, params, session: build_frustratometer_summary_job_signature(job, params, session),
        toolkit_backed=True,
    ),
    CONFORNETS_MDS_ANALYSIS: AnalysisDefinition(
        analysis_type=CONFORNETS_MDS_ANALYSIS,
        subject_kind="job",
        version="2026-11-26-v1",
        resource_class="cpu_light",
        normalize_params=normalize_job_scope_params,
        build_input_signature=lambda job, params, session: build_confornets_mds_job_signature(job, params, session),
        toolkit_backed=True,
    ),
    JOB_CDR_LOGO_PACK_ANALYSIS: AnalysisDefinition(
        analysis_type=JOB_CDR_LOGO_PACK_ANALYSIS,
        subject_kind="job",
        version="2026-03-18-v1",
        resource_class="cpu_heavy",
        normalize_params=normalize_job_scope_params,
        build_input_signature=build_job_cdr_logo_signature,
    ),
}


def get_analysis_definition(analysis_type: str) -> AnalysisDefinition | None:
    return ANALYSIS_DEFINITIONS.get(str(analysis_type or "").strip().lower())


def analysis_persists_result_json(analysis_type: str) -> bool:
    definition = get_analysis_definition(analysis_type)
    return bool(definition and definition.persists_result_json)


def is_toolkit_backed_analysis(analysis_type: str) -> bool:
    definition = get_analysis_definition(analysis_type)
    return bool(definition and definition.toolkit_backed)


async def build_confornets_mds_job_signature(job: Job, params: dict[str, Any], session: AsyncSession) -> str:
    del params
    from database import AnalysisRun
    from services.conformational_mapping.confornets_mds import find_confornets_pairwise_rmsd_csv
    if job.output_dir:
        out = resolve_runtime_data_path(job.output_dir)
        csv_path = find_confornets_pairwise_rmsd_csv(out, output_path=out)
        if csv_path is not None and csv_path.is_file():
            return hashlib.sha256(csv_path.read_bytes()).hexdigest()
    existing = (
        await session.execute(
            select(AnalysisRun.input_signature)
            .where(
                AnalysisRun.subject_kind == "job",
                AnalysisRun.subject_id == str(job.id),
                AnalysisRun.analysis_type == CONFORNETS_MDS_ANALYSIS,
                AnalysisRun.status == "completed",
            )
            .order_by(AnalysisRun.queued_at.desc())
            .limit(1)
        )
    ).scalar_one_or_none()
    if existing:
        return str(existing)
    return _json_hash({"job_id": str(job.id), "analysis_type": CONFORNETS_MDS_ANALYSIS, "missing": True})


async def build_md_convergence_job_signature(job: Job, params: dict[str, Any], session: AsyncSession) -> str:
    del params
    from database import AnalysisRun
    if job.child_output_dir or job.output_dir:
        try:
            from services.md.results import (
                analysis_report,
                completed_rmsd_reports,
                md_convergence_input_signature,
                result_record,
            )
            from starlette.concurrency import run_in_threadpool
            report = await run_in_threadpool(analysis_report, result_record(job))
            completed_reports = completed_rmsd_reports(report.get("reports") or [])
            if completed_reports:
                return md_convergence_input_signature(completed_reports)
        except Exception:
            pass
    existing = (
        await session.execute(
            select(AnalysisRun.input_signature)
            .where(
                AnalysisRun.subject_kind == "job",
                AnalysisRun.subject_id == str(job.id),
                AnalysisRun.analysis_type == MD_CONVERGENCE_DIAGNOSTICS_ANALYSIS,
                AnalysisRun.status == "completed",
            )
            .order_by(AnalysisRun.queued_at.desc())
            .limit(1)
        )
    ).scalar_one_or_none()
    if existing:
        return str(existing)
    return _json_hash({"job_id": str(job.id), "analysis_type": MD_CONVERGENCE_DIAGNOSTICS_ANALYSIS, "missing": True})

def normalize_frustratometer_summary_params(raw):
    p = dict(raw or {}); cid = str(p.get("candidate_id") or "").strip()
    try: b = int(p.get("histogram_bins", 20))
    except (TypeError, ValueError): b = 20
    return {"candidate_id": cid, "histogram_bins": max(2, min(200, b)), "shared_bins": _normalize_bool(p.get("shared_bins"), False)}

async def build_frustratometer_summary_job_signature(job, params, session):
    import asyncio
    from database import AnalysisRun
    from services.frustratometer.jobs import load_frustratometer_job_output_root
    from services.frustratometer.reader import extract_mode_scores
    cid = str((params or {}).get("candidate_id") or "").strip() or None
    try:
        _j, root = await load_frustratometer_job_output_root(session, str(job.id), cid)
        _c, sig = await asyncio.to_thread(extract_mode_scores, root)
        return sig
    except Exception: pass
    rows = (await session.execute(select(AnalysisRun).where(AnalysisRun.subject_kind == "job", AnalysisRun.subject_id == str(job.id), AnalysisRun.analysis_type == FRUSTRATOMETER_SUMMARY_ANALYSIS, AnalysisRun.status == "completed").order_by(AnalysisRun.queued_at.desc()))).scalars().all()
    for r in rows:
        if str((r.params_json or {}).get("candidate_id") or "").strip() == (cid or ""): return str(r.input_signature)
    return _json_hash({"job_id": str(job.id), "candidate_id": cid or "", "analysis_type": FRUSTRATOMETER_SUMMARY_ANALYSIS, "missing": True})
