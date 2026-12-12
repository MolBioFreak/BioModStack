from __future__ import annotations

import asyncio
from datetime import datetime
import json
from pathlib import Path
import sys
import time
import traceback
from typing import Any

from sqlalchemy import select

from database import AnalysisRun, Design, Job, async_session
from paths import resolve_allowed_path, resolve_runtime_data_path
from services.analysis_registry import (
    ANTIBODY_ANNOTATION_PACK_ANALYSIS,
    CHAIN_METRICS_ANALYSIS,
    CONFORNETS_MDS_ANALYSIS,
    FRUSTRATOMETER_SUMMARY_ANALYSIS,
    CONTACT_MAP_ANALYSIS,
    MD_CONVERGENCE_DIAGNOSTICS_ANALYSIS,
    FAMPNN_PSCE_PROFILE_ANALYSIS,
    JOB_AA_COMPOSITION_ANALYSIS,
    IPSAE_INTERFACE_ANALYSIS,
    BINDER_POSE_COMPARISON_ANALYSIS,
    JOB_CDR_LOGO_PACK_ANALYSIS,
    JOB_CORRELATION_MATRIX_ANALYSIS,
    JOB_METRIC_SUMMARY_ANALYSIS,
    PAE_MATRIX_ANALYSIS,
    COHORT_STRUCTURAL_COMPARE_ANALYSIS,
    CONFORMATIONAL_POPULATION_ANALYSIS,
    STRUCTURAL_CROSS_ANALYSIS_V1,
    STRUCTURAL_SURFACE_V1,
    SELECTION_BATCH_SUMMARY_ANALYSIS,
    SELECTION_METRIC_SUMMARY_ANALYSIS,
    STRUCTURE_SUMMARY_ANALYSIS,
    _design_supports_job_analysis,
    analysis_persists_result_json,
    build_analysis_input_signature,
    get_analysis_definition,
)
import services.analysis_runs as _analysis_runs_mod
from services.analysis_runs import build_artifact_manifest_for_run, validate_job_analysis_request, validate_owned_design_analysis_request
from services.aligned_error_utils import load_aligned_error_artifact
from services.ipsae import compute_ipsae_interface
from services.cdr_annotator import annotate_pdb, extract_sequence_from_pdb, identify_binder_chains
from services.structure_utils import (
    compute_contact_map,
    compute_gyration_radius,
    get_chain_ids,
    get_per_chain_metrics,
    get_residue_count,
    get_secondary_structure,
)


STANDARD_AAS = "ACDEFGHIKLMNPQRSTVWY"


def _write_json(path: Path, payload: dict | list) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload, indent=2, sort_keys=True))


def _safe_allowed_relative(path_str: str | None) -> str | None:
    if not path_str:
        return None
    try:
        from paths import to_allowed_relative

        return to_allowed_relative(Path(path_str))
    except Exception:
        return None


def _round_nullable(value: Any, digits: int) -> float | None:
    try:
        numeric = float(value)
    except (TypeError, ValueError):
        return None
    if not (numeric == numeric and abs(numeric) != float("inf")):
        return None
    return round(numeric, digits)


def _chain_info(chain_metrics: dict[str, Any], chain_id: str | None) -> dict[str, Any]:
    if not chain_id:
        return {}
    value = chain_metrics.get(chain_id)
    return value if isinstance(value, dict) else {}


def _annotation_field(annotation: Any, field: str) -> Any:
    if annotation is None:
        return None
    return getattr(annotation, field, None)


def _design_chain_lists(design: Design, *, allow_detected: bool = True) -> tuple[list[str], list[str]]:
    role_map = design.review_role_map if isinstance(design.review_role_map, dict) else {}

    def _chains(value: Any) -> list[str]:
        values = value if isinstance(value, list) else str(value or "").split(",")
        return [str(chain).strip() for chain in values if str(chain).strip()]

    binder_chains = _chains(role_map.get("binder_chains") or role_map.get("antibody_chains"))
    target_chains = _chains(role_map.get("target_chains"))
    if allow_detected and not binder_chains and str(role_map.get("result_role") or "").strip().lower() in {
        "antibody_binder",
        "binder",
    }:
        binder_chains = _chains(design.detected_antibody_chains)
    return binder_chains, target_chains


def _build_antibody_overlay_selections(
    *,
    imgt_url: str | None,
    annotation: Any,
    binder_chains: dict[str, str],
    chain_metrics: dict[str, Any],
) -> list[dict[str, Any]]:
    if annotation is None:
        return []

    selections: list[dict[str, Any]] = []
    region_specs = [
        ("H1", "H", _annotation_field(annotation, "cdr_h1_range"), _annotation_field(annotation, "cdr_h1_seq_range")),
        ("H2", "H", _annotation_field(annotation, "cdr_h2_range"), _annotation_field(annotation, "cdr_h2_seq_range")),
        ("H3", "H", _annotation_field(annotation, "cdr_h3_range"), _annotation_field(annotation, "cdr_h3_seq_range")),
        ("L1", "L", _annotation_field(annotation, "cdr_l1_range"), _annotation_field(annotation, "cdr_l1_seq_range")),
        ("L2", "L", _annotation_field(annotation, "cdr_l2_range"), _annotation_field(annotation, "cdr_l2_seq_range")),
        ("L3", "L", _annotation_field(annotation, "cdr_l3_range"), _annotation_field(annotation, "cdr_l3_seq_range")),
    ]

    for region, chain_type, imgt_range, seq_range in region_specs:
        if imgt_url and imgt_range:
            selections.append(
                {
                    "region": region,
                    "chain_id": chain_type,
                    "start_residue_number": int(imgt_range[0]),
                    "end_residue_number": int(imgt_range[1]),
                }
            )
            continue

        chain_id = binder_chains.get(chain_type)
        residue_numbers = _chain_info(chain_metrics, chain_id).get("residue_numbers")
        if not chain_id or not seq_range or not isinstance(residue_numbers, list):
            continue

        start_idx, end_idx = int(seq_range[0]), int(seq_range[1])
        if start_idx < 0 or end_idx < start_idx or end_idx >= len(residue_numbers):
            continue

        selections.append(
            {
                "region": region,
                "chain_id": str(chain_id),
                "start_residue_number": int(residue_numbers[start_idx]),
                "end_residue_number": int(residue_numbers[end_idx]),
            }
        )

    return selections


def _confidence_file_candidates(pdb_path: Path) -> list[Path]:
    parent_dir = pdb_path.parent
    design_stem = pdb_path.stem
    candidates: list[Path] = []
    candidates.extend(sorted(parent_dir.glob("*_confidences.json")))
    candidates.extend(sorted(parent_dir.parent.glob("*_confidences.json")))
    candidates.extend(sorted(parent_dir.glob(f"confidence_{design_stem}.json")))
    candidates.extend(sorted(parent_dir.glob("confidence_*.json")))
    candidates.extend(sorted(parent_dir.parent.glob(f"confidence_{design_stem}.json")))
    deduped: list[Path] = []
    seen: set[str] = set()
    for candidate in candidates:
        resolved = str(candidate.resolve())
        if resolved in seen:
            continue
        seen.add(resolved)
        deduped.append(candidate)
    return deduped


def _choose_confidence_file(design: Design) -> Path | None:
    pdb_path = _resolve_design_structure_path(design)
    candidates = _confidence_file_candidates(pdb_path)
    for candidate in candidates:
        if pdb_path.stem in candidate.stem:
            return candidate
    return candidates[0] if candidates else None


def _resolve_design_structure_path(design: Design) -> Path:
    if not design.pdb_path:
        raise ValueError(f"Design {design.id} has no structure file")
    return resolve_runtime_data_path(design.pdb_path)


def _resolve_design_aligned_error_path(design: Design) -> Path:
    if not design.aligned_error_path:
        raise ValueError(f"Design {design.id} has no aligned-error artifact")
    return resolve_runtime_data_path(design.aligned_error_path)


def _compute_structure_summary(design: Design) -> tuple[dict[str, Any], dict[str, Any], Any]:
    structure_path = _resolve_design_structure_path(design)
    result = {
        "design_id": design.id,
        "design_name": design.name,
        "residue_count": get_residue_count(structure_path),
        "chain_ids": [str(chain_id) for chain_id in get_chain_ids(structure_path)],
        "gyration_radius": compute_gyration_radius(structure_path),
        "secondary_structure": get_secondary_structure(structure_path),
    }
    summary = {
        "residue_count": result["residue_count"],
        "chain_count": len(result["chain_ids"]),
        "gyration_radius": result["gyration_radius"],
    }
    return result, summary, result


def _compute_contact_map(design: Design, params: dict[str, Any]) -> tuple[dict[str, Any], dict[str, Any], Any]:
    structure_path = _resolve_design_structure_path(design)
    max_size = int((params or {}).get("max_size") or 300)
    distance_matrix, residue_numbers, chain_ids = compute_contact_map(structure_path, max_size=max_size)
    if distance_matrix is None or residue_numbers is None or chain_ids is None:
        raise ValueError("Could not compute contact map for this structure")
    result = {
        "design_id": design.id,
        "design_name": design.name,
        "distance_matrix": distance_matrix,
        "residue_numbers": residue_numbers,
        "chain_ids": chain_ids,
        "size": len(distance_matrix),
    }
    summary = {
        "size": result["size"],
        "max_size": max_size,
        "chain_count": len(sorted(set(chain_ids))),
    }
    return result, summary, None


def _compute_chain_metrics(design: Design) -> tuple[dict[str, Any], dict[str, Any], Any, dict[str, Any]]:
    structure_path = _resolve_design_structure_path(design)
    metrics = get_per_chain_metrics(str(structure_path))
    result = metrics or {}
    polymer_chains = [value for value in result.values() if isinstance(value, dict) and value.get("type") != "ligand"]
    summary = {
        "chain_count": len(result),
        "polymer_chain_count": len(polymer_chains),
        "residue_count": sum(int(value.get("length") or 0) for value in polymer_chains if isinstance(value, dict)),
    }
    return result, summary, None, {"chain_metrics": result}


def _compute_fampnn_psce_profile(design: Design, params: dict[str, Any]) -> tuple[dict[str, Any], dict[str, Any], Any]:
    from services.structure_utils import fampnn_psce_authority, resolve_fampnn_psce_policy
    policy = resolve_fampnn_psce_policy(design, params)
    result = {"design_id": design.id, "design_name": design.name,
              "metric_kind": "fampnn_psce", "direction": "lower_is_better",
              "policy": policy, "chains": {}}
    if policy is None:
        result.update(status="unavailable", reason="historical_psce_policy_unknown",
                      scope=None, ignore_cbeta=None)
        return result, {"status": "unavailable", "reason": result["reason"]}, result
    profile = fampnn_psce_authority().compute_psce_profile(_resolve_design_structure_path(design), policy)
    result.update(status="ok", scope=policy["chain_id"], ignore_cbeta=policy["ignore_cbeta"], chains=profile["chains"])
    summary = {**profile["summary"], "policy": policy, "ignore_cbeta": policy["ignore_cbeta"]}
    return result, summary, result


def _compute_pae_matrix(
    design: Design, params: dict[str, Any], *, contract_revision: int | None = None,
    identity_evidence: dict[str, Any] | None = None, document_id: str = "primary",
    producer_binding: dict[str, str] | None = None,
) -> tuple[dict[str, Any], dict[str, Any], Any]:
    # Producer registration currently has paths/formats, but no native ordered
    # axis ledger. Never infer that ledger from structure order or matrix size.
    from services.analysis_registry import unavailable_scientific_identity
    if contract_revision == 1 and identity_evidence is None:
        result = unavailable_scientific_identity(design, "pae", "missing_producer_native_axis_ledger")
        return result, {"status": result["status"], "reason": result["reason"]}, None
    if contract_revision == 1 and (not isinstance(producer_binding, dict)
            or set(producer_binding) != {"candidate_id", "document_id"}
            or any(not isinstance(v, str) or not v.strip() for v in producer_binding.values())):
        result = unavailable_scientific_identity(design, "pae", "missing_producer_to_design_identity_binding")
        return result, {"status": result["status"], "reason": result["reason"]}, None
    structure_path = _resolve_design_structure_path(design)
    aligned_error_path = _resolve_design_aligned_error_path(design)
    max_size = int((params or {}).get("max_size") or 200)
    artifact = load_aligned_error_artifact(
        aligned_error_path=str(aligned_error_path),
        aligned_error_format=design.aligned_error_format,
        matrix_key=design.aligned_error_key,
        structure_path=str(structure_path),
        **({"contract_revision": 1, "candidate_id": producer_binding["candidate_id"], "document_id": producer_binding["document_id"],
            "identity_evidence": identity_evidence, "selected_model": 1, "selected_altloc": ""}
           if contract_revision == 1 else {}),
    )
    if contract_revision == 1:
        # The numerical loader validates producer evidence against the native
        # artifact and exact structure. It alone establishes native axis order.
        evidence = artifact.identity_evidence
        rows, columns = artifact.matrix.shape
        row_indices = list(range(0, rows, max(1, (rows + max_size - 1) // max_size)))
        column_indices = list(range(0, columns, max(1, (columns + max_size - 1) // max_size)))
        source_sha = evidence["row_axis"]["source_sha256"]
        result = {
            "schema_name": "core_protein_viewer_metric", "schema_version": 1,
            "contract_revision": 1, "design_id": design.id, "design_name": design.name,
            "metric": "pae", "status": "ok", "reason": None,
            "document": {"documentId": document_id, "candidateId": design.id,
                         "contentSha256": source_sha,
                         "sourceKind": "mmcif" if structure_path.suffix.lower() in {".cif", ".mmcif"} else "pdb"},
            "artifact_sha256": evidence["artifact_sha256"], "producer_binding": dict(producer_binding),
            "row_axis": evidence["row_axis"], "column_axis": evidence["column_axis"],
            "native_shape": [rows, columns], "native_row_positions": list(artifact.row_positions),
            "native_column_positions": list(artifact.column_positions), "sampled_row_indices": row_indices,
            "sampled_column_indices": column_indices,
            "pae_matrix": artifact.matrix[row_indices][:, column_indices].tolist(),
            "size": len(row_indices),
        }
        from services.scientific_viewer_contract import ScientificViewerMetric
        result = ScientificViewerMetric.model_validate(result).model_dump()
        return result, {"status": "ok", "native_shape": [rows, columns]}, None
    pae_matrix = artifact.matrix.tolist()
    size = len(pae_matrix)
    if size > max_size:
        step = max(1, size // max_size)
        pae_matrix = [[pae_matrix[i][j] for j in range(0, size, step)] for i in range(0, size, step)]
        size = len(pae_matrix)

    result = {
        "design_id": design.id,
        "design_name": design.name,
        "pae_matrix": pae_matrix,
        "size": size,
        "source_mode": artifact.format,
        "aligned_error_path": _safe_allowed_relative(str(artifact.path)),
    }
    summary = {
        "size": size,
        "max_size": max_size,
        "source_mode": artifact.format,
    }
    return result, summary, None


async def _dispatch_ipsae_interface(design, params, session, *, selected=None):
    from types import SimpleNamespace
    from services.analysis_registry import scientific_contract_revision
    from services.core_protein_scientific_contract import verified_native_spatial_design
    from services.boltz_scientific_persistence import _revalidate

    if await scientific_contract_revision(design, session) != 1:
        return _compute_ipsae_interface(design, params)
    try:
        selected = selected or await verified_native_spatial_design(design, session)
        if selected["design_id"] != design.id:
            raise ValueError("foreign selected snapshot")
        if 'token_axis' in selected['native'] and 'pae' in selected['native']:
            from services.protenix_scientific_consumer import native_ipsae_artifact, project_round_roles, _document
            artifact = native_ipsae_artifact(selected)
            binder, target = _design_chain_lists(design, allow_detected=False)
            role_evidence = {'source': 'review_role_map'}
            if not binder or not target:
                job = await session.scalar(select(Job).where(Job.id == design.job_id))
                roles, role_evidence = project_round_roles(selected, job)
                binder, target = roles['binder_chains'], roles['target_chains']
            available = {r.chain_id for r in artifact.residues}
            if (not binder or not target or set(binder) & set(target)
                    or not set(binder + target) <= available):
                raise ValueError('missing_or_invalid_producer_roles')
            result = compute_ipsae_interface(artifact,
                pae_cutoff=float(params.get('pae_cutoff', 10.0)),
                dist_cutoff=float(params.get('dist_cutoff', 10.0)),
                binder_chains=binder, target_chains=target)
            result.update(design_id=design.id, design_name=design.name, contract_revision=1,
                status='ok', reason=None, metric_authority='derived_ipSAE',
                document=_document(design, selected).model_dump(mode='json'),
                producer_binding=selected['block'], identity_evidence=artifact.identity_evidence,
                binder_chains=binder, target_chains=target, role_assignment=role_evidence,
                native_chain_iptm_authority='separate_native_chain_metrics')
            summary = {k: result[k] for k in ('ipsae', 'pae_cutoff', 'dist_cutoff', 'status', 'reason')}
            summary['pair_count'] = len(result['pair_scores'])
            return result, summary, result, {}
        if 'aligned_error' not in selected['native']:
            raise ValueError('unsupported_model_native_spatial_metric')
        native = selected["native"]
        # Use the existing verified producer descriptors, not Design paths or
        # inferred matrix/structure order. No additional producer is admitted.
        adapted = SimpleNamespace(id=design.id, name=design.name,
            pdb_path=selected["artifacts"]["structure"]["path"],
            aligned_error_path=selected["artifacts"]["pae"]["path"],
            aligned_error_format="boltz_pae_npz", aligned_error_key=native["aligned_error"]["matrix_key"],
            review_role_map=design.review_role_map,
            detected_antibody_chains=design.detected_antibody_chains)
        evidence = native["aligned_error"]["identity_evidence"]
        evidence = {key: evidence[key] for key in ("artifact_sha256", "matrix_key", "row_axis", "column_axis")}
        binding = {key: selected["block"][key] for key in ("candidate_id", "document_id")}
        result, summary, _, _ = _compute_ipsae_interface(adapted, params,
            contract_revision=1, identity_evidence=evidence, producer_binding=binding)
        _revalidate(selected["publication_root"], selected["publication_receipt"])
        result.update(contract_revision=1, status="ok", reason=None,
            producer_binding=binding, identity_evidence=evidence)
        # Marked derived evidence lives in the bound analysis artifact, never
        # backfilled into historical scalar interpretations.
        return result, dict(summary, status="ok", reason=None), result, {}
    except (ValueError, TypeError, KeyError, IndexError, OSError, RuntimeError) as exc:
        result = {"design_id": design.id, "design_name": design.name,
            "contract_revision": 1, "status": "unavailable", "ipsae": None,
            "reason": ("unsupported_model_native_spatial_metric"
                       if str(exc) == "unsupported_model_native_spatial_metric"
                       else "missing_or_invalid_producer_identity_or_roles")}
        return result, {"status": result["status"], "reason": result["reason"]}, result, {}


def _compute_ipsae_interface(
    design: Design, params: dict[str, Any], *, contract_revision: int | None = None,
    identity_evidence: dict[str, Any] | None = None,
    producer_binding: dict[str, str] | None = None,
) -> tuple[dict[str, Any], dict[str, Any], Any, dict[str, Any]]:
    structure_path = _resolve_design_structure_path(design)
    aligned_error_path = _resolve_design_aligned_error_path(design)
    artifact = load_aligned_error_artifact(
        aligned_error_path=str(aligned_error_path),
        aligned_error_format=design.aligned_error_format,
        matrix_key=design.aligned_error_key,
        structure_path=str(structure_path),
        **({"contract_revision": 1, "candidate_id": producer_binding["candidate_id"],
            "document_id": producer_binding["document_id"], "identity_evidence": identity_evidence,
            "selected_model": 1, "selected_altloc": ""} if contract_revision == 1 else {}),
    )
    binder_chains, target_chains = _design_chain_lists(design, allow_detected=contract_revision != 1)
    if contract_revision == 1:
        available = {residue.chain_id for residue in artifact.residues}
        if (not binder_chains or not target_chains or set(binder_chains) & set(target_chains)
                or not set(binder_chains + target_chains) <= available):
            raise ValueError("missing_or_invalid_producer_roles")
    result = compute_ipsae_interface(
        artifact,
        pae_cutoff=float((params or {}).get("pae_cutoff") or 10.0),
        dist_cutoff=float((params or {}).get("dist_cutoff") or 10.0),
        binder_chains=binder_chains or None,
        target_chains=target_chains or None,
    )
    summary = {
        "ipsae": result.get("ipsae"),
        "ipsae_chain_pair": result.get("ipsae_chain_pair"),
        "pair_count": len(result.get("pair_scores") or []),
        "pae_cutoff": result.get("pae_cutoff"),
        "dist_cutoff": result.get("dist_cutoff"),
    }
    design_updates = {
        "ipsae": result.get("ipsae"),
        "ipsae_binder_to_target": result.get("ipsae_binder_to_target"),
        "ipsae_target_to_binder": result.get("ipsae_target_to_binder"),
        "ipsae_d0chn": result.get("ipsae_d0chn"),
        "ipsae_d0dom": result.get("ipsae_d0dom"),
        "ipsae_chain_pair": result.get("ipsae_chain_pair"),
        "ipsae_pae_cutoff": result.get("pae_cutoff"),
        "ipsae_dist_cutoff": result.get("dist_cutoff"),
    }
    return result, summary, result, design_updates


def _compute_antibody_annotation_pack(design: Design) -> tuple[dict[str, Any], dict[str, Any], Any, dict[str, Any]]:
    structure_path = _resolve_design_structure_path(design)
    sequences = extract_sequence_from_pdb(str(structure_path))
    binder_chains = identify_binder_chains(sequences, str(structure_path)) if sequences else {}
    detected_antibody_chains = ",".join(
        binder_chains[chain_type] for chain_type in ("H", "L") if binder_chains.get(chain_type)
    ) or None

    annotation = annotate_pdb(str(structure_path), binder_chains or None)
    annotation_payload = annotation.to_dict() if annotation else {}
    chain_metrics = design.chain_metrics if isinstance(design.chain_metrics, dict) else get_per_chain_metrics(str(structure_path))

    imgt_url = None
    if "_imgt" in structure_path.name:
        imgt_url = f"/api/designs/{design.id}/pdb"
    else:
        imgt_path = structure_path.parent / f"{structure_path.stem}_imgt.pdb"
        if imgt_path.exists():
            imgt_url = f"/api/designs/{design.id}/pdb-imgt"

    overlay_selections = _build_antibody_overlay_selections(
        imgt_url=imgt_url,
        annotation=annotation,
        binder_chains=binder_chains,
        chain_metrics=chain_metrics if isinstance(chain_metrics, dict) else {},
    )

    cdrs = {
        "H1": _annotation_field(annotation, "cdr_h1"),
        "H2": _annotation_field(annotation, "cdr_h2"),
        "H3": _annotation_field(annotation, "cdr_h3"),
        "L1": _annotation_field(annotation, "cdr_l1"),
        "L2": _annotation_field(annotation, "cdr_l2"),
        "L3": _annotation_field(annotation, "cdr_l3"),
    }
    cdr_lengths = {
        "H1": _annotation_field(annotation, "cdr_h1_length"),
        "H2": _annotation_field(annotation, "cdr_h2_length"),
        "H3": _annotation_field(annotation, "cdr_h3_length"),
        "L1": _annotation_field(annotation, "cdr_l1_length"),
        "L2": _annotation_field(annotation, "cdr_l2_length"),
        "L3": _annotation_field(annotation, "cdr_l3_length"),
    }

    result = {
        "design_id": design.id,
        "cdrs": cdrs,
        "cdr_lengths": cdr_lengths,
        "binder_length": _annotation_field(annotation, "binder_length") or design.binder_length,
        "antibody_type": _annotation_field(annotation, "antibody_type") or design.antibody_type,
        "humanness_score": design.humanness_score,
        "stability_data": design.stability_data,
        "imgt_pdb_url": imgt_url,
        "detected_antibody_chains": detected_antibody_chains or design.detected_antibody_chains,
        "overlay_selections": overlay_selections,
        "framework_regions": {
            "fr2_contacts": _annotation_field(annotation, "fr2_contacts") or design.fr2_contacts,
            "de_loop": _annotation_field(annotation, "de_loop") or design.de_loop,
            "fr3_contacts": _annotation_field(annotation, "fr3_contacts") or design.fr3_contacts,
            "fr4_contacts": _annotation_field(annotation, "fr4_contacts") or design.fr4_contacts,
        },
        "binder_chains": binder_chains,
    }
    summary = {
        "detected_antibody_chains": result["detected_antibody_chains"],
        "overlay_count": len(overlay_selections),
        "antibody_type": result["antibody_type"],
        "binder_length": result["binder_length"],
    }
    design_updates = {
        "detected_antibody_chains": result["detected_antibody_chains"],
        "binder_length": result["binder_length"],
        "antibody_type": result["antibody_type"],
        "cdr_h1": cdrs["H1"],
        "cdr_h2": cdrs["H2"],
        "cdr_h3": cdrs["H3"],
        "cdr_l1": cdrs["L1"],
        "cdr_l2": cdrs["L2"],
        "cdr_l3": cdrs["L3"],
        "cdr_h1_length": cdr_lengths["H1"],
        "cdr_h2_length": cdr_lengths["H2"],
        "cdr_h3_length": cdr_lengths["H3"],
        "cdr_l1_length": cdr_lengths["L1"],
        "cdr_l2_length": cdr_lengths["L2"],
        "cdr_l3_length": cdr_lengths["L3"],
        "fr2_contacts": result["framework_regions"]["fr2_contacts"],
        "de_loop": result["framework_regions"]["de_loop"],
        "fr3_contacts": result["framework_regions"]["fr3_contacts"],
        "fr4_contacts": result["framework_regions"]["fr4_contacts"],
    }
    return result, summary, result, design_updates


JOB_CORRELATION_METRICS = (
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
)


def _metric_value(design: Design, metric_name: str) -> float | None:
    value = getattr(design, metric_name, None)
    if value is None:
        return None
    try:
        numeric = float(value)
    except (TypeError, ValueError):
        return None
    if not (numeric == numeric and abs(numeric) != float("inf")):
        return None
    return numeric


def _extract_metric_values(designs: list[Design], metric_name: str) -> list[float]:
    values: list[float] = []
    for design in designs:
        value = _metric_value(design, metric_name)
        if value is not None:
            values.append(value)
    return values


def _extract_metric_pairs(designs: list[Design], metric_x: str, metric_y: str) -> list[tuple[float, float]]:
    pairs: list[tuple[float, float]] = []
    for design in designs:
        value_x = _metric_value(design, metric_x)
        value_y = _metric_value(design, metric_y)
        if value_x is None or value_y is None:
            continue
        pairs.append((value_x, value_y))
    return pairs


async def _job_scope_designs(session, job: Job, params: dict[str, Any], columns: tuple[Any, ...]) -> list[Design]:
    include_children = bool(params.get("include_children", True))
    requested_design_ids = [str(design_id) for design_id in (params.get("design_ids") or []) if str(design_id).strip()]

    job_ids = [str(job.id)]
    if include_children:
        child_result = await session.execute(select(Job.id).where(Job.parent_job_id == str(job.id)))
        job_ids.extend(str(row[0]) for row in child_result.all())

    query = select(Design).where(Design.job_id.in_(job_ids)).order_by(Design.id.asc())
    if requested_design_ids:
        query = query.where(Design.id.in_(requested_design_ids))
    if columns:
        from sqlalchemy.orm import load_only

        query = query.options(load_only(*columns, Design.review_profile_id))
    result = await session.execute(query)
    return list(result.scalars().all())


def _select_complete_metric_columns(
    designs: list[Design],
    metric_names: list[str],
) -> tuple[list[str], dict[str, list[float]]]:
    """Select metrics with >=3 complete rows across designs for inference.correlation_matrix."""
    active = list(metric_names[:50])
    while len(active) >= 2:
        cols: dict[str, list[float]] = {name: [] for name in active}
        for design in designs:
            vals = [_metric_value(design, name) for name in active]
            if all(v is not None for v in vals):
                for name, val in zip(active, vals):
                    cols[name].append(float(val))  # type: ignore[arg-type]
        if len(cols[active[0]]) >= 3:
            return active, cols
        # Drop the metric with fewest non-null values and retry
        counts = {name: len(_extract_metric_values(designs, name)) for name in active}
        drop_metric = min(active, key=lambda m: (counts[m], m))
        active.remove(drop_metric)
    return [], {}


async def _compute_job_correlation_matrix(
    session,
    job: Job,
    params: dict[str, Any],
    *,
    bms_run_id: str,
) -> tuple[dict[str, Any] | None, dict[str, Any], None, dict[str, Any] | None]:
    """Compute job correlation matrix exclusively via a durable Stats Toolkit run (R06/R12)."""
    from services.scientific_analytics import (
        owning_jobs,
        partition_rows,
        serialize_cohort_metadata,
    )
    from services.stats_toolkit_client import get_stats_toolkit_client

    designs = await _job_scope_designs(
        session,
        job,
        params,
        tuple(getattr(Design, column.key) for column in Design.__table__.columns),
    )
    designs = [design for design in designs if _design_supports_job_analysis(design, JOB_CORRELATION_MATRIX_ANALYSIS)]
    owners = await owning_jobs(session, designs)
    legacy_designs, grouped_cohorts = await partition_rows(designs, owners, session)

    cohort_metadata = [
        serialize_cohort_metadata(key, rows, include_pairs=True)
        for key, rows in sorted(grouped_cohorts.items())
    ]
    metric_names = [
        metric_name
        for metric_name in JOB_CORRELATION_METRICS
        if len(_extract_metric_values(legacy_designs, metric_name)) >= 5
    ]
    method = str(params.get("method") or "pearson").strip().lower()
    if method not in {"pearson", "spearman", "kendall"}:
        method = "pearson"
    p_adjust_method = str(params.get("p_adjust_method") or "benjamini_hochberg").strip().lower()
    if p_adjust_method not in {"benjamini_hochberg", "holm", "bonferroni", "none"}:
        p_adjust_method = "benjamini_hochberg"

    chosen_metrics, complete_columns = _select_complete_metric_columns(legacy_designs, metric_names)
    cohort_correlation_scope: dict[str, Any] | None = None
    if len(chosen_metrics) >= 2:
        sample_sizes = [
            [len(_extract_metric_pairs(legacy_designs, mx, my)) for my in chosen_metrics]
            for mx in chosen_metrics
        ]
    else:
        # Fall back to rev-1 scientific cohort columns when no legacy metrics qualify.
        sample_sizes = []
        for key, rows in sorted(grouped_cohorts.items()):
            all_keys = sorted({mk for _, proj in rows for mk in proj["metrics"]})
            if len(all_keys) < 2:
                continue
            complete_rows = [proj for _, proj in rows if all(mk in proj["metrics"] for mk in all_keys)]
            if len(complete_rows) >= 3:
                chosen_metrics = all_keys[:50]
                complete_columns = {
                    mk: [float(proj["metrics"][mk]) for proj in complete_rows]
                    for mk in chosen_metrics
                }
                n_rows = len(complete_rows)
                sample_sizes = [[n_rows] * len(chosen_metrics) for _ in chosen_metrics]
                cohort_correlation_scope = {"cohort_key": key, "metrics": chosen_metrics}
                break

    if len(chosen_metrics) < 2:
        from services.scientific_analytics import assemble_cohort_from_metadata
        assembled_cohorts = [
            assemble_cohort_from_metadata(
                cmeta,
                summary_columns=None,
                correlation_lookup=None,
            ).model_dump(mode="json")
            for cmeta in cohort_metadata
        ]
        result = {
            "job_id": str(job.id),
            "metrics": [],
            "matrix": [],
            "sample_sizes": [],
            "scientific_cohorts": assembled_cohorts,
            "method": method,
            "p_adjust_method": p_adjust_method,
            "stats_backend": "not_applicable",
        }
        summary = {
            "job_id": str(job.id),
            "metric_count": 0,
            "design_count": len(designs),
            "metrics": [],
            "sample_sizes": [],
            "cohort_metadata": cohort_metadata,
            "method": method,
            "p_adjust_method": p_adjust_method,
            "stats_backend": "not_applicable",
        }
        return result, summary, None, None

    client = get_stats_toolkit_client()
    workspace_id = client.resolve_workspace_id()
    stats_run, _outputs = client.run_tool(
        workspace_id,
        "inference.correlation_matrix",
        {
            "columns": complete_columns,
            "method": method,
            "p_adjust_method": p_adjust_method,
        },
        idempotency_key=f"bms-analysis-{bms_run_id}",
    )
    summary = {
        "job_id": str(job.id),
        "metric_count": len(chosen_metrics),
        "design_count": len(designs),
        "metrics": chosen_metrics,
        "sample_sizes": sample_sizes,
        "cohort_metadata": cohort_metadata,
        "cohort_correlation_scope": cohort_correlation_scope,
        "method": method,
        "p_adjust_method": p_adjust_method,
        "stats_backend": "stats_toolkit",
        "stats_tool_id": "inference.correlation_matrix",
    }
    return None, summary, None, stats_run


async def _compute_job_aa_composition(session, job: Job, params: dict[str, Any]) -> tuple[dict[str, Any], dict[str, Any], Any]:
    designs = await _job_scope_designs(
        session,
        job,
        params,
        (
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
    cdr_fields = ["cdr_h1", "cdr_h2", "cdr_h3", "cdr_l1", "cdr_l2", "cdr_l3"]
    overall_counts = {aa: 0 for aa in STANDARD_AAS}
    by_cdr: list[dict[str, Any]] = []

    for cdr_name in cdr_fields:
        cdr_counts = {aa: 0 for aa in STANDARD_AAS}
        total = 0
        for design in designs:
            seq = getattr(design, cdr_name, None)
            if not seq:
                continue
            for aa in str(seq).upper():
                if aa in cdr_counts:
                    cdr_counts[aa] += 1
                    overall_counts[aa] += 1
                    total += 1
        if total > 0:
            by_cdr.append(
                {
                    "cdr_name": cdr_name.upper().replace("_", "-"),
                    "total_residues": total,
                    "composition": [
                        {"aa": aa, "count": count, "frequency": round(count / total, 4)}
                        for aa, count in sorted(cdr_counts.items())
                        if count > 0
                    ],
                }
            )

    overall_total = sum(overall_counts.values())
    result = {
        "job_id": job.id,
        "overall": [
            {"aa": aa, "count": count, "frequency": round(count / overall_total, 4) if overall_total else 0.0}
            for aa, count in sorted(overall_counts.items())
            if count > 0
        ],
        "by_cdr": by_cdr,
    }
    summary = {
        "design_count": len(designs),
        "overall_residue_total": overall_total,
        "cdr_count": len(by_cdr),
    }
    return result, summary, result


async def _compute_job_cdr_logo_pack(session, job: Job, params: dict[str, Any]) -> tuple[dict[str, Any], dict[str, Any], Any]:
    designs = await _job_scope_designs(
        session,
        job,
        params,
        (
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
    cdr_fields = ["cdr_h1", "cdr_h2", "cdr_h3", "cdr_l1", "cdr_l2", "cdr_l3"]
    logos: list[dict[str, Any]] = []
    for cdr_name in cdr_fields:
        sequences = [str(getattr(design, cdr_name)).upper() for design in designs if getattr(design, cdr_name, None)]
        if len(sequences) < 2:
            continue
        lengths = [len(sequence) for sequence in sequences]
        modal_length = max(set(lengths), key=lengths.count)
        aligned = [sequence for sequence in sequences if len(sequence) == modal_length]
        if len(aligned) < 2:
            continue

        positions: list[dict[str, Any]] = []
        consensus = ""
        for index in range(modal_length):
            counts = {aa: 0 for aa in STANDARD_AAS}
            for sequence in aligned:
                aa = sequence[index]
                if aa in counts:
                    counts[aa] += 1
            total = sum(counts.values())
            frequencies = {aa: round(count / total, 4) for aa, count in counts.items() if count > 0}
            positions.append({"position": index + 1, "frequencies": frequencies})
            if frequencies:
                consensus += max(frequencies, key=frequencies.get)

        logos.append(
            {
                "cdr_name": cdr_name.upper().replace("_", "-"),
                "length": modal_length,
                "positions": positions,
                "consensus": consensus,
                "sequence_count": len(aligned),
            }
        )

    result = {
        "job_id": job.id,
        "logos": logos,
    }
    summary = {
        "design_count": len(designs),
        "logo_count": len(logos),
    }
    return result, summary, result


def _extract_finite_columns_for_designs(
    legacy_designs: list[Design],
    grouped_cohorts: dict[str, list[tuple[str, dict[str, Any]]]],
    *,
    column_prefix: str = "",
) -> tuple[dict[str, list[float]], list[dict[str, Any]], list[str]]:
    from routers.analytics import extract_metrics
    from services.scientific_analytics import cohort_structure, serialize_cohort_metadata

    columns: dict[str, list[float]] = {}
    legacy_keys: list[str] = []
    raw_legacy = extract_metrics(legacy_designs)
    for metric_name, values in raw_legacy.items():
        finite = [
            float(v)
            for v in values
            if v is not None and float(v) == float(v) and abs(float(v)) != float("inf")
        ]
        if finite:
            columns[f"{column_prefix}{metric_name}"] = finite
            legacy_keys.append(metric_name)

    cohort_metadata: list[dict[str, Any]] = []
    for cohort_key, rows in sorted(grouped_cohorts.items()):
        meta = serialize_cohort_metadata(cohort_key, rows, include_pairs=True)
        cohort_metadata.append(meta)
        struct = cohort_structure(rows, include_pairs=False)
        for metric_key, values in sorted(struct["columns"].items()):
            finite = [float(v) for v in values if v is not None and float(v) == float(v) and abs(float(v)) != float("inf")]
            if finite:
                columns[f"{column_prefix}cohort::{cohort_key}::{metric_key}"] = finite
    return columns, cohort_metadata, sorted(legacy_keys)


async def _compute_job_metric_summary(
    session,
    job: Job,
    params: dict[str, Any],
    *,
    bms_run_id: str,
) -> tuple[dict[str, Any] | None, dict[str, Any], None, dict[str, Any] | None]:
    """Compute cohort descriptive summary via a durable Stats Toolkit run (R06/R11)."""
    from services.scientific_analytics import owning_jobs, partition_rows
    from services.stats_toolkit_client import get_stats_toolkit_client

    designs = await _job_scope_designs(
        session,
        job,
        params,
        tuple(getattr(Design, column.key) for column in Design.__table__.columns),
    )
    designs = [design for design in designs if _design_supports_job_analysis(design, JOB_METRIC_SUMMARY_ANALYSIS)]
    owners = await owning_jobs(session, designs)
    legacy_designs, grouped_cohorts = await partition_rows(designs, owners, session)
    columns, cohort_metadata, legacy_keys = _extract_finite_columns_for_designs(legacy_designs, grouped_cohorts)

    histogram_bins = int(params.get("histogram_bins", 10))
    shared_bins = bool(params.get("shared_bins", False))
    if not columns:
        summary = {
            "job_id": str(job.id),
            "design_count": len(designs),
            "metric_count": 0,
            "columns": [],
            "legacy_keys": legacy_keys,
            "cohort_metadata": cohort_metadata,
            "histogram_bins": histogram_bins,
            "shared_bins": shared_bins,
            "stats_backend": "stats_toolkit",
            "empty": True,
        }
        return None, summary, None, None

    client = get_stats_toolkit_client()
    workspace_id = client.resolve_workspace_id()
    stats_run, _outputs = client.run_tool(
        workspace_id,
        "descriptive.summary",
        {
            "columns": columns,
            "histogram_bins": histogram_bins,
            "shared_bins": shared_bins,
        },
        idempotency_key=f"bms-analysis-{bms_run_id}",
    )
    summary = {
        "job_id": str(job.id),
        "design_count": len(designs),
        "metric_count": len(columns),
        "columns": sorted(columns.keys()),
        "legacy_keys": legacy_keys,
        "cohort_metadata": cohort_metadata,
        "histogram_bins": histogram_bins,
        "shared_bins": shared_bins,
        "stats_backend": "stats_toolkit",
    }
    return None, summary, None, stats_run


async def _compute_selection_metric_summary(
    session,
    selection_signature: str,
    params: dict[str, Any],
    *,
    bms_run_id: str,
) -> tuple[dict[str, Any] | None, dict[str, Any], None, dict[str, Any] | None]:
    from services.scientific_analytics import owning_jobs, partition_rows
    from services.stats_toolkit_client import get_stats_toolkit_client

    design_ids = [str(item).strip() for item in (params.get("design_ids") or []) if str(item).strip()]
    job_ids = [str(item).strip() for item in (params.get("job_ids") or []) if str(item).strip()]
    query = select(Design).order_by(Design.id.asc())
    if design_ids:
        query = query.where(Design.id.in_(design_ids))
    elif job_ids:
        query = query.where(Design.job_id.in_(job_ids))
    else:
        designs = []
    if design_ids or job_ids:
        designs = list((await session.execute(query)).scalars().all())

    owners = await owning_jobs(session, designs)
    legacy_designs, grouped_cohorts = await partition_rows(designs, owners, session)
    columns, cohort_metadata, legacy_keys = _extract_finite_columns_for_designs(legacy_designs, grouped_cohorts)
    histogram_bins = int(params.get("histogram_bins", 10))
    shared_bins = bool(params.get("shared_bins", False))

    if not columns:
        summary = {
            "selection_signature": selection_signature,
            "design_count": len(designs),
            "metric_count": 0,
            "columns": [],
            "legacy_keys": legacy_keys,
            "cohort_metadata": cohort_metadata,
            "histogram_bins": histogram_bins,
            "shared_bins": shared_bins,
            "stats_backend": "stats_toolkit",
            "empty": True,
        }
        return None, summary, None, None

    client = get_stats_toolkit_client()
    workspace_id = client.resolve_workspace_id()
    stats_run, _outputs = client.run_tool(
        workspace_id,
        "descriptive.summary",
        {
            "columns": columns,
            "histogram_bins": histogram_bins,
            "shared_bins": shared_bins,
        },
        idempotency_key=f"bms-analysis-{bms_run_id}",
    )
    summary = {
        "selection_signature": selection_signature,
        "design_count": len(designs),
        "metric_count": len(columns),
        "columns": sorted(columns.keys()),
        "legacy_keys": legacy_keys,
        "cohort_metadata": cohort_metadata,
        "histogram_bins": histogram_bins,
        "shared_bins": shared_bins,
        "stats_backend": "stats_toolkit",
    }
    return None, summary, None, stats_run


async def _compute_selection_batch_summary(
    session,
    selection_signature: str,
    params: dict[str, Any],
    *,
    bms_run_id: str,
) -> tuple[dict[str, Any] | None, dict[str, Any], None, dict[str, Any] | None]:
    from services.scientific_analytics import owning_jobs, partition_rows
    from services.stats_toolkit_client import get_stats_toolkit_client

    job_ids = [str(item).strip() for item in (params.get("job_ids") or []) if str(item).strip()]
    columns: dict[str, list[float]] = {}
    legacy_keys_by_job: dict[str, list[str]] = {}
    cohort_metadata_by_job: dict[str, list[dict[str, Any]]] = {}
    total_designs = 0

    from routers.analytics import _scalar_design_query

    for jid in job_ids:
        designs = list((await session.execute(_scalar_design_query().where(Design.job_id == jid).order_by(Design.id.asc()))).scalars().all())
        if not designs:
            continue
        total_designs += len(designs)
        owners = await owning_jobs(session, designs)
        legacy_designs, grouped_cohorts = await partition_rows(designs, owners, session)
        job_cols, job_cohorts, job_legacy_keys = _extract_finite_columns_for_designs(
            legacy_designs, grouped_cohorts, column_prefix=f"job::{jid}::"
        )
        columns.update(job_cols)
        legacy_keys_by_job[jid] = job_legacy_keys
        cohort_metadata_by_job[jid] = job_cohorts

    histogram_bins = int(params.get("histogram_bins", 10))
    shared_bins = bool(params.get("shared_bins", False))
    if not columns:
        summary = {
            "selection_signature": selection_signature,
            "job_ids": job_ids,
            "design_count": total_designs,
            "metric_count": 0,
            "columns": [],
            "legacy_keys_by_job": legacy_keys_by_job,
            "cohort_metadata_by_job": cohort_metadata_by_job,
            "histogram_bins": histogram_bins,
            "shared_bins": shared_bins,
            "stats_backend": "stats_toolkit",
            "empty": True,
        }
        return None, summary, None, None

    client = get_stats_toolkit_client()
    workspace_id = client.resolve_workspace_id()
    stats_run, _outputs = client.run_tool(
        workspace_id,
        "descriptive.summary",
        {
            "columns": columns,
            "histogram_bins": histogram_bins,
            "shared_bins": shared_bins,
        },
        idempotency_key=f"bms-analysis-{bms_run_id}",
    )
    summary = {
        "selection_signature": selection_signature,
        "job_ids": job_ids,
        "design_count": total_designs,
        "metric_count": len(columns),
        "columns": sorted(columns.keys()),
        "legacy_keys_by_job": legacy_keys_by_job,
        "cohort_metadata_by_job": cohort_metadata_by_job,
        "histogram_bins": histogram_bins,
        "shared_bins": shared_bins,
        "stats_backend": "stats_toolkit",
    }
    return None, summary, None, stats_run


async def _compute_job_frustratometer_summary(session, job, params, *, bms_run_id):
    from services.frustratometer.jobs import load_frustratometer_job_output_root
    from services.frustratometer.reader import extract_summary_columns
    from services.stats_toolkit_client import get_stats_toolkit_client
    cid = str((params or {}).get("candidate_id") or "").strip()
    bins = max(2, min(200, int((params or {}).get("histogram_bins") or 20)))
    shared = bool((params or {}).get("shared_bins", False))
    _j, root = await load_frustratometer_job_output_root(session, str(job.id), cid or None)
    cols, _sig, meta = await asyncio.to_thread(extract_summary_columns, root)
    if not cols:
        return None, {"job_id": str(job.id), "candidate_id": cid, "mode_count": 0, "modes": [], "column_count": 0, "mutation_aa_column_count": 0, "mutation_res_alt_column_count": 0, "per_residue_alternatives_truncated": False, "histogram_bins": bins, "shared_bins": shared, "stats_backend": "stats_toolkit", "empty": True}, None, None
    cl = get_stats_toolkit_client(); ws = cl.resolve_workspace_id()
    sr, _o = cl.run_tool(ws, "descriptive.summary", {"columns": cols, "histogram_bins": bins, "shared_bins": shared}, idempotency_key=f"bms-analysis-{bms_run_id}")
    mode_keys = list(meta.get("modes") or [])
    return None, {"job_id": str(job.id), "candidate_id": cid, "mode_count": len(mode_keys), "modes": mode_keys, "column_count": len(cols), "mutation_aa_column_count": sum(1 for k in cols if k.startswith("aa:")), "mutation_res_alt_column_count": sum(1 for k in cols if k.startswith("res_alt:")), "per_residue_alternatives_truncated": bool(meta.get("per_residue_alternatives_truncated", False)), "histogram_bins": bins, "shared_bins": shared, "stats_backend": "stats_toolkit", "stats_tool_id": "descriptive.summary"}, None, sr

async def _mark_failed(
    run_id: str,
    message: str,
    *,
    summary_json: dict[str, Any] | None = None,
) -> int:
    async with async_session() as session:
        result = await session.execute(select(AnalysisRun).where(AnalysisRun.id == run_id))
        run = result.scalar_one_or_none()
        if run is None:
            return 1
        if run.status == "cancelled":
            return 0
        run.status = "failed"
        run.error_message = message[:4000]
        if summary_json is not None:
            run.summary_json = summary_json
        run.completed_at = datetime.utcnow()
        await session.commit()
    return 1


async def _run_analysis(run_id: str) -> int:
    async with async_session() as session:
        return await _run_analysis_with_session(session, run_id)


async def _run_analysis_with_session(session, run_id: str) -> int:
    started_at = datetime.utcnow()
    started_perf = time.perf_counter()
    if True:
        result = await session.execute(select(AnalysisRun).where(AnalysisRun.id == run_id))
        run = result.scalar_one_or_none()
        if run is None:
            return 1

        if run.status not in {"queued", "running"}:
            return 0

        if not isinstance(run.artifact_manifest, dict):
            run.artifact_manifest = _analysis_runs_mod.build_artifact_manifest_for_run(run)
        manifest = dict(run.artifact_manifest or {})
        cache_dir_rel = manifest.get("cache_dir") or manifest.get("root")
        if not cache_dir_rel:
            manifest = _analysis_runs_mod.build_artifact_manifest_for_run(run)
            run.artifact_manifest = manifest
            cache_dir_rel = manifest.get("cache_dir") or manifest["root"]
        cache_dir = resolve_allowed_path(str(cache_dir_rel))
        cache_dir.mkdir(parents=True, exist_ok=True)

        run.status = "running"
        run.started_at = started_at
        run.error_message = None
        await session.commit()

        params = dict(run.params_json or {})

        design_updates: dict[str, Any] | None = None
        inline_payload = None
        stats_run: dict[str, Any] | None = None
        is_contract_v1_spatial = False
        if run.subject_kind == "design":
            design_result = await session.execute(select(Design).where(Design.id == run.subject_id))
            design = design_result.scalar_one_or_none()
            if design is None:
                raise ValueError(f"Design {run.subject_id} not found")
            contract_error = await validate_owned_design_analysis_request(design, run.analysis_type, session)
            if contract_error:
                raise ValueError(f"Design analysis authority changed after queueing: {contract_error}")
            definition = get_analysis_definition(run.analysis_type)
            if definition is None or definition.subject_kind != "design":
                raise ValueError(f"Unsupported design analysis type: {run.analysis_type}")
            native_selection = None
            if run.analysis_type in {CHAIN_METRICS_ANALYSIS, PAE_MATRIX_ANALYSIS, IPSAE_INTERFACE_ANALYSIS}:
                from services.analysis_registry import scientific_contract_revision
                if await scientific_contract_revision(design, session) == 1:
                    is_contract_v1_spatial = True
                    from services.core_protein_scientific_contract import verified_native_spatial_design
                    try:
                        native_selection = await verified_native_spatial_design(design, session)
                    except (ValueError, TypeError, KeyError, IndexError, OSError, RuntimeError):
                        pass  # Signature below occupies the unavailable namespace.
            current_signature = await build_analysis_input_signature(
                definition, design, params, session,
                **({"native_selection": native_selection} if native_selection is not None else {}))
            if current_signature != run.input_signature:
                raise ValueError("Design analysis input signature changed after queueing")
            structure_path = _resolve_design_structure_path(design)
            if not structure_path.exists():
                raise FileNotFoundError(f"Structure file not found: {design.pdb_path}")

            if run.analysis_type == STRUCTURE_SUMMARY_ANALYSIS:
                result_payload, summary_payload, inline_payload = _compute_structure_summary(design)
            elif run.analysis_type == CONTACT_MAP_ANALYSIS:
                result_payload, summary_payload, inline_payload = _compute_contact_map(design, params)
            elif run.analysis_type == CHAIN_METRICS_ANALYSIS:
                from services.analysis_registry import scientific_contract_revision
                if await scientific_contract_revision(design, session) == 1:
                    from services.core_protein_scientific_contract import compute_persisted_native_metric
                    metric = await compute_persisted_native_metric(design, 'chain_metrics', session, selected=native_selection)
                    result_payload = metric.model_dump(mode='json')
                    summary_payload = {'status': metric.status, 'reason': metric.reason}
                    inline_payload = None
                else:
                    result_payload, summary_payload, inline_payload, design_updates = _compute_chain_metrics(design)
            elif run.analysis_type == FAMPNN_PSCE_PROFILE_ANALYSIS:
                result_payload, summary_payload, inline_payload = _compute_fampnn_psce_profile(design, params)
            elif run.analysis_type == PAE_MATRIX_ANALYSIS:
                from services.analysis_registry import scientific_contract_revision
                if await scientific_contract_revision(design, session) == 1:
                    from services.core_protein_scientific_contract import compute_persisted_pae
                    result_payload, summary_payload, inline_payload = await compute_persisted_pae(design, params, session, selected=native_selection)
                else:
                    result_payload, summary_payload, inline_payload = _compute_pae_matrix(design, params)
            elif run.analysis_type == BINDER_POSE_COMPARISON_ANALYSIS:
                from services.binder_pose_comparison import compute_comparison
                result_payload, summary_payload, inline_payload = await compute_comparison(design, params, session)
            elif run.analysis_type == IPSAE_INTERFACE_ANALYSIS:
                result_payload, summary_payload, inline_payload, design_updates = await _dispatch_ipsae_interface(design, params, session, selected=native_selection)
            elif run.analysis_type == ANTIBODY_ANNOTATION_PACK_ANALYSIS:
                result_payload, summary_payload, inline_payload, design_updates = _compute_antibody_annotation_pack(design)
            else:
                raise ValueError(f"Unsupported design analysis type: {run.analysis_type}")
        elif run.subject_kind == "job":
            job_result = await session.execute(select(Job).where(Job.id == run.subject_id))
            job = job_result.scalar_one_or_none()
            if job is None:
                raise ValueError(f"Job {run.subject_id} not found")
            authority_error = await validate_job_analysis_request(session, job, run.analysis_type, params)
            if authority_error:
                raise ValueError(authority_error)
            definition = get_analysis_definition(run.analysis_type)
            if definition is None or definition.subject_kind != "job":
                raise ValueError(f"Unsupported job analysis type: {run.analysis_type}")
            current_signature = await build_analysis_input_signature(definition, job, params, session)
            if current_signature != run.input_signature:
                raise ValueError("Job analysis input signature changed after queueing")

            if run.analysis_type == JOB_METRIC_SUMMARY_ANALYSIS:
                result_payload, summary_payload, inline_payload, stats_run = await _compute_job_metric_summary(
                    session, job, params, bms_run_id=str(run.id)
                )
            elif run.analysis_type == JOB_CORRELATION_MATRIX_ANALYSIS:
                result_payload, summary_payload, inline_payload, stats_run = await _compute_job_correlation_matrix(
                    session, job, params, bms_run_id=str(run.id)
                )
            elif run.analysis_type == JOB_AA_COMPOSITION_ANALYSIS:
                result_payload, summary_payload, inline_payload = await _compute_job_aa_composition(session, job, params)
            elif run.analysis_type == JOB_CDR_LOGO_PACK_ANALYSIS:
                result_payload, summary_payload, inline_payload = await _compute_job_cdr_logo_pack(session, job, params)
            elif run.analysis_type == CONFORNETS_MDS_ANALYSIS:
                result_payload, summary_payload, inline_payload, stats_run = await _compute_job_confornets_mds(
                    session, job, params, bms_run_id=str(run.id)
                )
            elif run.analysis_type == MD_CONVERGENCE_DIAGNOSTICS_ANALYSIS:
                result_payload, summary_payload, inline_payload, stats_run = await _compute_job_md_convergence_diagnostics(
                    session, job, params, bms_run_id=str(run.id)
                )
            elif run.analysis_type == FRUSTRATOMETER_SUMMARY_ANALYSIS:
                result_payload, summary_payload, inline_payload, stats_run = await _compute_job_frustratometer_summary(
                    session, job, params, bms_run_id=str(run.id)
                )
            else:
                raise ValueError(f"Unsupported job analysis type: {run.analysis_type}")
        elif run.subject_kind == "selection":
            if run.analysis_type == SELECTION_METRIC_SUMMARY_ANALYSIS:
                result_payload, summary_payload, inline_payload, stats_run = await _compute_selection_metric_summary(
                    session, str(run.subject_id), params, bms_run_id=str(run.id)
                )
            elif run.analysis_type == SELECTION_BATCH_SUMMARY_ANALYSIS:
                result_payload, summary_payload, inline_payload, stats_run = await _compute_selection_batch_summary(
                    session, str(run.subject_id), params, bms_run_id=str(run.id)
                )
            elif run.analysis_type == COHORT_STRUCTURAL_COMPARE_ANALYSIS:
                result_payload, summary_payload, inline_payload, stats_run = await _compute_cohort_structural_compare(
                    session,
                    str(run.subject_id),
                    params,
                    cache_key=str(run.cache_key),
                    bms_run_id=str(run.id),
                )
            elif run.analysis_type == STRUCTURAL_CROSS_ANALYSIS_V1:
                result_payload, summary_payload, inline_payload, stats_run = await _compute_structural_cross_analysis(
                    session,
                    str(run.subject_id),
                    params,
                    cache_key=str(run.cache_key),
                    bms_run_id=str(run.id),
                )
            elif run.analysis_type == STRUCTURAL_SURFACE_V1:
                result_payload, summary_payload, inline_payload, stats_run = await _compute_structural_surface(
                    session,
                    str(run.subject_id),
                    params,
                    cache_key=str(run.cache_key),
                    bms_run_id=str(run.id),
                )
            elif run.analysis_type == CONFORMATIONAL_POPULATION_ANALYSIS:
                result_payload, summary_payload, inline_payload, stats_run = await _compute_conformational_population(
                    session,
                    str(run.subject_id),
                    params,
                    cache_key=str(run.cache_key),
                    bms_run_id=str(run.id),
                    artifact_manifest=manifest,
                    supersedes_run_id=run.supersedes_run_id,
                )
            else:
                raise ValueError(f"Unsupported selection analysis type: {run.analysis_type}")
        else:
            raise ValueError(f"Unsupported subject kind: {run.subject_kind}")

        # Re-check cancellation right before persisting artifacts/completion.
        live_status = (
            await session.execute(select(AnalysisRun.status).where(AnalysisRun.id == run.id))
        ).scalar_one_or_none()
        if live_status == "cancelled":
            return 0
        completed_at = datetime.utcnow()
        summary_record = {
            "analysis_type": run.analysis_type,
            "analysis_version": run.code_version,
            "subject_kind": run.subject_kind,
            "subject_id": run.subject_id,
            "params": params,
            "input_signature": run.input_signature,
            "code_version": run.code_version,
            "started_at": started_at.isoformat(),
            "completed_at": completed_at.isoformat(),
            "duration_seconds": round(time.perf_counter() - started_perf, 3),
            "summary": summary_payload,
        }
        if stats_run is not None:
            summary_record["stats_run"] = stats_run

        summary_path = resolve_allowed_path(str(manifest["summary_json"]))
        _write_json(summary_path, summary_record)
        if result_payload is not None and (
            stats_run is None or analysis_persists_result_json(run.analysis_type)
        ):
            result_path = resolve_allowed_path(str(manifest["result_json"]))
            _write_json(result_path, result_payload)

        await _analysis_runs_mod.complete_analysis_run(
            session,
            run,
            summary_record=summary_record,
            result_payload=result_payload,
            inline_payload=inline_payload,
            artifact_manifest=manifest,
            design_updates=design_updates,
            update_design_columns=not is_contract_v1_spatial,
            completed_at=completed_at,
            commit=True,
        )
        # Publication is already durable. A rebuildable index must never change Job status.
        if run.analysis_type in {STRUCTURAL_SURFACE_V1, STRUCTURAL_CROSS_ANALYSIS_V1, COHORT_STRUCTURAL_COMPARE_ANALYSIS}:
            from services.subjects import index_published
            await index_published(session,run,result_payload)
    return 0


async def _compute_cohort_structural_compare(
    session,
    selection_signature: str,
    params: dict[str, Any],
    *,
    cache_key: str,
    bms_run_id: str,
) -> tuple[dict[str, Any], dict[str, Any], None, dict[str, Any] | None]:
    from services.cohort_structural_analytics import compute_cohort_structural_compare

    return await compute_cohort_structural_compare(
        session,
        selection_signature=selection_signature,
        params=params,
        cache_key=cache_key,
        bms_run_id=bms_run_id,
    )


async def _compute_structural_cross_analysis(
    session,
    selection_signature: str,
    params: dict[str, Any],
    *,
    cache_key: str,
    bms_run_id: str,
) -> tuple[dict[str, Any], dict[str, Any], None, dict[str, Any] | None]:
    from services.structural_cross_analysis import compute_structural_cross_analysis

    return await compute_structural_cross_analysis(
        session,
        selection_signature=selection_signature,
        params=params,
        cache_key=cache_key,
        bms_run_id=bms_run_id,
    )


async def _compute_structural_surface(
    session,
    selection_signature: str,
    params: dict[str, Any],
    *,
    cache_key: str,
    bms_run_id: str,
) -> tuple[dict[str, Any], dict[str, Any], None, dict[str, Any] | None]:
    from services.structural_surface_analytics import compute_structural_surface

    return await compute_structural_surface(
        session,
        selection_signature=selection_signature,
        params=params,
        cache_key=cache_key,
        bms_run_id=bms_run_id,
    )


async def _compute_conformational_population(
    session,
    selection_signature: str,
    params: dict[str, Any],
    *,
    cache_key: str,
    bms_run_id: str,
    artifact_manifest: dict[str, Any] | None = None,
    supersedes_run_id: str | None = None,
) -> tuple[dict[str, Any], dict[str, Any], dict[str, Any] | None, dict[str, Any]]:
    from services.populations_runner import compute_conformational_population

    return await compute_conformational_population(
        session,
        selection_signature=selection_signature,
        params=params,
        cache_key=cache_key,
        bms_run_id=bms_run_id,
        artifact_manifest=artifact_manifest,
        supersedes_run_id=supersedes_run_id,
    )


async def _compute_job_confornets_mds(
    session,
    job: Job,
    params: dict[str, Any],
    *,
    bms_run_id: str,
) -> tuple[None, dict[str, Any], None, dict[str, Any]]:
    del session, params
    import hashlib
    from starlette.concurrency import run_in_threadpool
    from services.conformational_mapping.confornets_mds import (
        CONFORNETS_MDS_ARTIFACT_FILENAME,
        find_confornets_pairwise_rmsd_csv,
        load_pairwise_rmsd_matrix,
    )
    from services.stats_toolkit_client import get_stats_toolkit_client
    if not job.output_dir:
        raise ValueError("ConforNets job has no output directory")
    out = resolve_runtime_data_path(job.output_dir)
    csv_path = find_confornets_pairwise_rmsd_csv(out, output_path=out)
    if csv_path is None or not csv_path.is_file():
        raise ValueError("ConforNets pairwise RMSD matrix is absent")
    csv_sha256 = hashlib.sha256(csv_path.read_bytes()).hexdigest()
    sample_ids, matrix = load_pairwise_rmsd_matrix(csv_path)
    if len(matrix) < 3:
        raise ValueError("ConforNets MDS requires at least 3 samples")
    n_clusters = max(2, min(3, len(matrix) - 1))
    run_ref, _result = await run_in_threadpool(
        lambda: get_stats_toolkit_client().run_tool(
            None,
            "multivariate.distance_clustering",
            {
                "distance_matrix": [[float(x) for x in row] for row in matrix],
                "method": "hierarchical",
                "n_clusters": n_clusters,
                "mds_components": 2,
            },
            idempotency_key=f"bms:confornets-mds:{job.id}:{bms_run_id}",
        )
    )
    summary_payload = {
        "sample_ids": sample_ids,
        "source_pairwise_rmsd_sha256": csv_sha256,
        "source_pairwise_rmsd_path": csv_path.name,
    }
    try:
        receipt_dir = csv_path.parents[2] if len(csv_path.parents) >= 3 else out
        receipt_path = receipt_dir / CONFORNETS_MDS_ARTIFACT_FILENAME
        if receipt_dir.is_dir():
            receipt_path.parent.mkdir(parents=True, exist_ok=True)
            receipt_path.write_text(
                json.dumps({
                    "schema_name": "confornets_mds",
                    "schema_version": 1,
                    "status": "available",
                    "stats_backend": "stats_toolkit",
                    "stats_tool_id": "multivariate.distance_clustering",
                    "stats_method_version": run_ref.get("method_version"),
                    "stats_run": run_ref,
                    "analysis_run_id": bms_run_id,
                    "sample_ids": sample_ids,
                    "source_pairwise_rmsd_sha256": csv_sha256,
                    "source_pairwise_rmsd_path": csv_path.name,
                }, indent=2),
                encoding="utf-8",
            )
    except OSError:
        pass
    return None, summary_payload, None, run_ref


async def _compute_job_md_convergence_diagnostics(
    session,
    job: Job,
    params: dict[str, Any],
    *,
    bms_run_id: str,
) -> tuple[None, dict[str, Any], None, dict[str, Any]]:
    del session, params
    from starlette.concurrency import run_in_threadpool
    from services.md.results import (
        _compute_replica_convergence_diagnostics,
        analysis_report,
        completed_rmsd_reports,
        resolve_md_analysis_dir,
        result_record,
    )
    from services.stats_toolkit_client import STATS_TOOLKIT_UNAVAILABLE_REASON, StatsToolkitUnavailableError
    record = result_record(job)
    report = await run_in_threadpool(analysis_report, record)
    completed_reports = completed_rmsd_reports(report.get("reports") or [])
    conv = await run_in_threadpool(
        lambda: _compute_replica_convergence_diagnostics(
            completed_reports,
            idempotency_prefix=f"bms:md-conv:{job.id}:{bms_run_id}",
            analysis_dir=resolve_md_analysis_dir(record),
        )
    )
    if conv is None:
        raise ValueError("MD job has no eligible RMSD convergence series")
    if conv.get("status") == "unavailable" and conv.get("reason") == STATS_TOOLKIT_UNAVAILABLE_REASON:
        raise StatsToolkitUnavailableError("Stats Toolkit unavailable during MD convergence")
    stats_run = conv.get("stats_run")
    if not isinstance(stats_run, dict):
        raise ValueError("MD convergence diagnostics produced no Toolkit run reference")
    summary_payload = {
        "stats_runs": conv.get("stats_runs") or [],
        "stats_method_version": conv.get("stats_method_version"),
        "replica_runs": [
            {"replica": r.get("replica"), "stats_run": r.get("stats_run")}
            for r in (conv.get("replicas") or [])
        ],
    }
    return None, summary_payload, None, stats_run


async def execute_analysis_run_in_session(session, run_id: str) -> int:
    from services.stats_toolkit_client import (
        STATS_TOOLKIT_UNAVAILABLE_REASON,
        StatsToolkitUnavailableError,
    )

    try:
        return await _run_analysis_with_session(session, run_id)
    except asyncio.CancelledError:
        return 0
    except StatsToolkitUnavailableError as exc:
        result = await session.execute(select(AnalysisRun).where(AnalysisRun.id == run_id))
        run = result.scalar_one_or_none()
        if run is not None and run.status != "cancelled":
            run.status = "failed"
            run.error_message = STATS_TOOLKIT_UNAVAILABLE_REASON
            run.summary_json = {
                "reason": STATS_TOOLKIT_UNAVAILABLE_REASON,
                "detail": str(exc)[:1000],
            }
            run.completed_at = datetime.utcnow()
            await session.commit()
        return 1
    except Exception:
        message = traceback.format_exc()
        result = await session.execute(select(AnalysisRun).where(AnalysisRun.id == run_id))
        run = result.scalar_one_or_none()
        if run is not None and run.status != "cancelled":
            run.status = "failed"
            run.error_message = message[:4000]
            run.completed_at = datetime.utcnow()
            await session.commit()
        return 1


async def _async_main(run_id: str) -> int:
    from services.stats_toolkit_client import (
        STATS_TOOLKIT_UNAVAILABLE_REASON,
        StatsToolkitUnavailableError,
    )

    try:
        return await _run_analysis(run_id)
    except StatsToolkitUnavailableError as exc:
        return await _mark_failed(
            run_id,
            STATS_TOOLKIT_UNAVAILABLE_REASON,
            summary_json={
                "reason": STATS_TOOLKIT_UNAVAILABLE_REASON,
                "detail": str(exc)[:1000],
            },
        )
    except Exception:
        message = traceback.format_exc()
        return await _mark_failed(run_id, message)


def main(argv: list[str]) -> int:
    if len(argv) != 2:
        print("Usage: python -m services.analysis_subprocess <run_id>", file=sys.stderr)
        return 2
    return asyncio.run(_async_main(argv[1]))


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
