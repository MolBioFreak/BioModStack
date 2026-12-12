"""
Result Ingester Service - Parse pipeline outputs into database.

Reads all_designs.csv and success_metrics.json from completed jobs
and populates the Design table in SQLite.
"""

from services.result_contracts import (
    _parse_job_params,
)

import asyncio
import csv
import copy
import hashlib
import json
import math
import os
import re
import stat
import uuid
from pathlib import Path
from datetime import datetime
from types import SimpleNamespace
from typing import Optional, Dict, List, Any, Mapping

from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy import delete, func, select
from sqlalchemy.orm import load_only
from sqlalchemy.orm.attributes import flag_modified

from antibody_pipeline_contract import (
    ANTIBODY_PIPELINE_CONTRACT_VERSION,
    infer_antibody_artifact_class_from_stage,
    is_antibody_pipeline_mode,
    normalize_antibody_artifact_class,
    normalize_antibody_pipeline_contract_version,
)
from database import (
    Design,
    ConformationalMappingRequest,
    Job,
)
from paths import get_data_root, resolve_runtime_data_path
from services.cdr_annotator import extract_sequence_from_pdb, identify_binder_chains
from .aligned_error_utils import detect_aligned_error_artifact, load_aligned_error_artifact
from .ipsae import compute_ipsae_interface
from .result_contracts import REVIEW_ARTIFACT_SCHEMA, REVIEW_CONTRACT_VERSION, resolve_result_contract
def file_sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with Path(path).open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()
from .canonical_json import canonical_json_bytes, canonical_json_loads, deterministic_candidate_id


class CanonicalPublicationError(ValueError):
    """Raised when canonical workflow publication metadata or artifacts fail validation."""


from .structure_utils import calculate_epitope_contacts, compute_contact_geometry_metrics, compute_gyration_radius


def _normalize_boltzgen_design_name(design_name: str) -> str:
    """Normalize upstream ``rankN_name`` artifacts to the UI/API ``name_N`` contract."""
    import re

    normalized = str(design_name or "").strip()
    ranked = re.fullmatch(r"rank(\d+)_(.+)", normalized, flags=re.IGNORECASE)
    if not ranked:
        return normalized
    rank, base_name = ranked.groups()
    return f"{base_name}_{int(rank)}"


def _boltzgen_filtered_output_dir(output_path: Path) -> Optional[Path]:
    filtered = output_path / "collected" / "boltzgen_filtered"
    return filtered if filtered.is_dir() else None


def parse_backbone_id(design_name: str) -> Optional[int]:
    """
    Extract backbone ID from design name.
    
    Formats:
    - antibody_job_gpu0_99 -> 99
    - antibody_job_2_seq_15_model_0 -> 2
    - boltzgen_input_5 -> 5
    - rfd_design_3 -> 3
    """
    import re
    
    normalized = str(design_name or "").strip()
    while re.match(r'^\d+_', normalized):
        normalized = normalized.split('_', 1)[1]

    patterns = (
        r"(?:^|[_-])antibody[_-]?job(?:[_-]?gpu\d+)?[_-]?(\d+)(?=[_-]|$)",
        r"(?:^|[_-])rfantibody[_-]?child[_-]?(\d+)(?=[_-]|$)",
        r"(?:^|[_-])child[_-]?(\d+)(?=[_-]|$)",
        r"(?:^|[_-])(?:job|input|design)[_-]?(\d+)(?=[_-]|$)",
    )
    for pattern in patterns:
        matches = re.findall(pattern, normalized)
        if matches:
            return int(matches[-1])
    return None


def _job_has_explicit_binder_target_roles(job: Optional[Job]) -> bool:
    if not job:
        return False
    params = _parse_job_params(job.params)
    model_id = str(job.model_id or "").strip().lower()
    mode = str(job.mode or "").strip().lower()
    rfd_mode = str(params.get("rfd_mode") or "").strip().lower()
    boltzgen_mode = str(params.get("boltzgen_mode") or mode or "").strip().lower()

    if is_antibody_pipeline_mode(rfd_mode):
        return True
    if "antibody" in model_id or "antibody" in mode:
        return True
    if model_id == "boltzgen" and boltzgen_mode in {"nanobody_binder", "antibody_binder"}:
        return True
    if params.get("antibody_chains"):
        return True
    if params.get("binder_chains") or params.get("target_chains"):
        return True
    complex_components = params.get("complex_components")
    if isinstance(complex_components, list):
        protein_like = [
            comp
            for comp in complex_components
            if isinstance(comp, dict) and str(comp.get("type") or "").strip().lower() in {"protein", "peptide"}
        ]
        if len(protein_like) >= 2:
            return True
    return False


def _infer_antibody_type_from_job_params(job_params: Dict[str, Any]) -> Optional[str]:
    framework_type = str(job_params.get("framework_type") or "").strip().lower()
    boltzgen_mode = str(job_params.get("boltzgen_mode") or job_params.get("mode") or "").strip().lower()

    if framework_type in {"nanobody", "vhh"} or boltzgen_mode == "nanobody_binder":
        return "vhh"
    if framework_type in {"fab", "scfv", "antibody"}:
        return framework_type
    if boltzgen_mode == "antibody_binder":
        return "fab"
    return None


def _job_has_reference_target_structure(job_params: Dict[str, Any]) -> bool:
    target_pdb_value = str(
        job_params.get("target_pdb")
        or job_params.get("fixed_target_source_path")
        or ""
    ).strip()
    return bool(target_pdb_value)


def _job_supports_inferred_validation_roles(job: Optional[Job], job_params: Dict[str, Any]) -> bool:
    return _job_has_explicit_binder_target_roles(job) or _job_has_reference_target_structure(job_params)


def _parse_epitope_residues(raw_value: Any) -> Optional[List[str]]:
    if not raw_value:
        return None
    if isinstance(raw_value, list):
        cleaned = [str(item).strip() for item in raw_value if str(item).strip()]
        return cleaned or None
    if isinstance(raw_value, str):
        cleaned = [item.strip() for item in raw_value.split(",") if item.strip()]
        return cleaned or None
    return None


def _parse_chain_ids(raw_value: Any) -> List[str]:
    import re

    if not raw_value:
        return []
    if isinstance(raw_value, (list, tuple, set)):
        values = [str(item).strip() for item in raw_value if str(item).strip()]
    else:
        values = [token.strip() for token in re.split(r"[,;|\s]+", str(raw_value)) if token.strip()]

    ordered: List[str] = []
    seen: set[str] = set()
    for value in values:
        if value in seen:
            continue
        seen.add(value)
        ordered.append(value)
    return ordered


def _infer_complex_role_chain_ids(job_params: Dict[str, Any]) -> tuple[List[str], List[str]]:
    components = job_params.get("complex_components")
    if not isinstance(components, list):
        return [], []

    protein_like_ids: List[str] = []
    for comp in components:
        if not isinstance(comp, dict):
            continue
        comp_type = str(comp.get("type") or "").strip().lower()
        if comp_type not in {"protein", "peptide"}:
            continue
        chain_id = str(comp.get("id") or "").strip()
        if chain_id:
            protein_like_ids.append(chain_id)

    if len(protein_like_ids) < 2:
        return [], []
    return [protein_like_ids[0]], protein_like_ids[1:]


def _validation_role_fields(job: Optional[Job], job_params: Dict[str, Any]) -> Dict[str, Optional[str]]:
    binder_chains = _parse_chain_ids(job_params.get("antibody_chains") or job_params.get("binder_chains"))
    target_chains = _parse_chain_ids(job_params.get("antigen_chains") or job_params.get("target_chains"))
    inferred_target_chains, inferred_binder_chains = _infer_complex_role_chain_ids(job_params)
    if not target_chains:
        target_chains = inferred_target_chains
    if not binder_chains:
        binder_chains = inferred_binder_chains
    return {
        "detected_antibody_chains": ",".join(binder_chains) or None,
        "detected_target_chain": ",".join(target_chains) or None,
    }


def _sequence_match_score(seq_a: str, seq_b: str) -> float:
    left = str(seq_a or "").strip().upper()
    right = str(seq_b or "").strip().upper()
    if not left or not right:
        return 0.0
    if left == right:
        return 1.0
    shorter, longer = (left, right) if len(left) <= len(right) else (right, left)
    if shorter and shorter in longer:
        return len(shorter) / len(longer)
    overlap = sum(1 for aa, bb in zip(left, right) if aa == bb)
    return overlap / max(len(left), len(right))


def _resolve_validation_structure_role_fields(
    *,
    structure_path: Path,
    job_params: Dict[str, Any],
    detected_antibody_chains: Optional[str],
    detected_target_chain: Optional[str],
) -> Dict[str, Optional[str]]:
    resolved = {
        "detected_antibody_chains": detected_antibody_chains,
        "detected_target_chain": detected_target_chain,
    }

    target_pdb_value = str(
        job_params.get("target_pdb")
        or job_params.get("fixed_target_source_path")
        or ""
    ).strip()
    if not target_pdb_value:
        return resolved

    try:
        structure_sequences = extract_sequence_from_pdb(str(structure_path)) or {}
    except Exception:
        return resolved
    if len(structure_sequences) < 2:
        return resolved

    target_pdb = Path(target_pdb_value).expanduser()
    if not target_pdb.is_absolute():
        target_pdb = (get_data_root() / target_pdb).resolve()
    if not target_pdb.exists():
        return resolved

    try:
        target_sequences = extract_sequence_from_pdb(str(target_pdb)) or {}
    except Exception:
        return resolved
    # Source-PDB chain selectors and validated-output role selectors are distinct.
    # Binder workflows commonly read target chain A and publish it as output chain B.
    configured_target_chain_ids = _parse_chain_ids(
        job_params.get("target_source_chain")
        or job_params.get("target_source_chains")
        or job_params.get("antigen_source_chains")
        or job_params.get("antigen_chains")
    )
    if configured_target_chain_ids:
        target_sequences = {
            chain_id: seq for chain_id, seq in target_sequences.items()
            if chain_id in configured_target_chain_ids
        }
    if not target_sequences:
        return resolved

    scored_actual_chains: List[tuple[float, str]] = []
    for actual_chain_id, actual_sequence in structure_sequences.items():
        best_score = max(
            (_sequence_match_score(actual_sequence, target_sequence) for target_sequence in target_sequences.values()),
            default=0.0,
        )
        scored_actual_chains.append((best_score, actual_chain_id))
    scored_actual_chains.sort(reverse=True)

    matched_target_chains = [chain_id for score, chain_id in scored_actual_chains if score >= 0.85]
    if not matched_target_chains and scored_actual_chains and scored_actual_chains[0][0] > 0.0:
        matched_target_chains = [scored_actual_chains[0][1]]
    if not matched_target_chains:
        return resolved

    matched_target_set = set(matched_target_chains)
    matched_binder_chains = [
        chain_id for chain_id in structure_sequences.keys()
        if chain_id not in matched_target_set
    ]
    if not matched_binder_chains:
        return resolved

    return {
        "detected_antibody_chains": ",".join(matched_binder_chains),
        "detected_target_chain": ",".join(matched_target_chains),
    }


_GEOMETRY_METRIC_FIELDS = (
    "epitope_contact_count",
    "epitope_min_distance",
    "epitope_min_atom_distance",
    "epitope_nearest_antibody_residue",
    "epitope_nearest_target_residue",
    "epitope_nearest_antibody_atom",
    "epitope_nearest_target_atom",
    "epitope_mapping_mode",
    "epitope_centroid_distance",
    "target_contact_count",
    "target_min_distance",
    "target_min_atom_distance",
    "target_nearest_antibody_residue",
    "target_nearest_target_residue",
    "target_nearest_antibody_atom",
    "target_nearest_target_atom",
    "target_centroid_distance",
    "detected_antibody_chains",
    "detected_target_chain",
    "antibody_residue_count",
    "target_residue_count",
    "epitope_residue_count",
)


def _geometry_design_fields(metrics: Dict[str, Any]) -> Dict[str, Any]:
    return {
        field_name: metrics.get(field_name)
        for field_name in _GEOMETRY_METRIC_FIELDS
        if field_name in metrics
    }


def _compute_validation_geometry_fields(
    *,
    structure_path: Path,
    job_params: Dict[str, Any],
    detected_antibody_chains: Optional[str],
    detected_target_chain: Optional[str],
    epitope_residues: Optional[List[str]],
) -> Dict[str, Any]:
    if not detected_antibody_chains or not detected_target_chain:
        return {}

    try:
        metrics = compute_contact_geometry_metrics(
            pdb_path=structure_path,
            epitope_residues=epitope_residues or [],
            antibody_chain=detected_antibody_chains,
            target_chain=detected_target_chain,
            reference_target_pdb=job_params.get("target_pdb") or job_params.get("fixed_target_source_path"),
        )
    except Exception as exc:
        print(f"[Ingester] Failed validation geometry scoring for {structure_path}: {exc}")
        return {}

    if not epitope_residues:
        for field_name in tuple(metrics.keys()):
            if field_name.startswith("epitope_"):
                metrics.pop(field_name, None)
    return metrics


def _strict_aligned_error_fields(
    *,
    structure_path: Path,
    summary_json_path: Optional[Path],
    detected_antibody_chains: Optional[str],
    detected_target_chain: Optional[str],
) -> Dict[str, Any]:
    detected = detect_aligned_error_artifact(
        structure_path=structure_path,
        summary_json_path=summary_json_path,
    )
    if not detected:
        return {}

    artifact_path, artifact_format, artifact_key = detected
    fields: Dict[str, Any] = {
        "aligned_error_path": _portable_design_path(artifact_path),
        "aligned_error_format": artifact_format,
        "aligned_error_key": artifact_key,
    }
    try:
        artifact = load_aligned_error_artifact(
            aligned_error_path=artifact_path,
            aligned_error_format=artifact_format,
            matrix_key=artifact_key,
            structure_path=structure_path,
        )
        ipsae_result = compute_ipsae_interface(
            artifact,
            binder_chains=_parse_chain_ids(detected_antibody_chains),
            target_chains=_parse_chain_ids(detected_target_chain),
        )
        fields.update(
            {
                "ipsae": safe_float(ipsae_result.get("ipsae")),
                "ipsae_binder_to_target": safe_float(ipsae_result.get("ipsae_binder_to_target")),
                "ipsae_target_to_binder": safe_float(ipsae_result.get("ipsae_target_to_binder")),
                "ipsae_d0chn": safe_float(ipsae_result.get("ipsae_d0chn")),
                "ipsae_d0dom": safe_float(ipsae_result.get("ipsae_d0dom")),
                "ipsae_chain_pair": str(ipsae_result.get("ipsae_chain_pair")).strip() if ipsae_result.get("ipsae_chain_pair") else None,
                "ipsae_pae_cutoff": safe_float(ipsae_result.get("pae_cutoff")),
                "ipsae_dist_cutoff": safe_float(ipsae_result.get("dist_cutoff")),
            }
        )
    except Exception as exc:
        print(f"[Ingester] Failed strict aligned-error processing for {structure_path}: {exc}")
    return fields


def _load_json_payload(json_path: Optional[Path]) -> Optional[Dict[str, Any]]:
    if not json_path or not json_path.exists():
        return None
    try:
        payload = json.loads(json_path.read_text())
    except Exception:
        return None
    return payload if isinstance(payload, dict) else None


def _trusted_producer_review_fields(job: Optional[Job], payload: Any) -> Dict[str, Any]:
    """Accept canonical producer intent only within server-owned job boundaries.

    Request parameters and arbitrary provenance never enter this path. The
    producer declaration must use the current schema and a profile allowed for
    the persisted job model. Artifact readiness is deliberately not copied;
    it is rebuilt from the material Design paths during contract finalization.
    """
    if job is None or not isinstance(payload, dict):
        return {}
    profile_id = str(payload.get("review_profile_id") or "").strip().lower()
    source = str(payload.get("review_contract_source") or "").strip().lower()
    role_map = payload.get("review_role_map")
    manifest = payload.get("review_artifact_manifest")
    raw_version = payload.get("review_contract_version")
    if raw_version is None:
        return {}
    try:
        version = int(str(raw_version))
    except (TypeError, ValueError):
        return {}
    if (
        not profile_id
        or source != "producer"
        or version != REVIEW_CONTRACT_VERSION
        or not isinstance(role_map, dict)
        or not isinstance(manifest, dict)
        or manifest.get("schema") != REVIEW_ARTIFACT_SCHEMA
    ):
        return {}

    result_role = role_map.get("result_role")
    if not isinstance(result_role, str) or not result_role.strip():
        return {}
    for role_key, role_value in role_map.items():
        if not isinstance(role_key, str) or not role_key.strip():
            return {}
        if role_key.endswith("_chains") and (
            not isinstance(role_value, list)
            or not all(isinstance(chain, str) and chain.strip() for chain in role_value)
        ):
            return {}

    artifacts = manifest.get("artifacts")
    if not isinstance(artifacts, dict) or not artifacts:
        return {}
    contract = resolve_result_contract(review_profile_id=profile_id)
    for artifact_name in contract.required_artifacts:
        descriptor = artifacts.get(artifact_name)
        if not isinstance(descriptor, dict):
            return {}
        if descriptor.get("kind") != artifact_name:
            return {}
        if descriptor.get("state") not in {"ready", "missing"}:
            return {}
        path = descriptor.get("path")
        if path is not None and (not isinstance(path, str) or not path.strip()):
            return {}

    model_id = str(getattr(job, "model_id", None) or "").strip().lower()
    job_mode = str(getattr(job, "mode", None) or "").strip().lower()
    job_params = getattr(job, "params", None) or {}
    modification_mode = str(job_params.get("modification_mode") or "").strip().lower()
    generator_family = str(payload.get("generator_family") or "").strip().lower()
    if generator_family == "caliby":
        if model_id == "caliby_binder" and job_mode == "design":
            allowed_profiles = {"sequence_design_v1"}
        else:
            return {}
    elif model_id == "protein_local_redesign" or (
        model_id == "protein_modification_experimental"
        and (job_mode == "region_redesign" or modification_mode == "region_redesign")
    ):
        allowed_profiles = {"de_novo_generation_v1"}
    else:
        server_contract = resolve_result_contract(model_type=model_id)
        allowed_profiles = {server_contract.analysis_contract_id} if server_contract.analysis_contract_id else set()
    if profile_id not in allowed_profiles:
        return {}
    if profile_id == "binder_design_v1":
        raw_ipsae = payload.get("ipsae")
        if not isinstance(raw_ipsae, (int, float, str)):
            return {}
        try:
            ipsae = float(raw_ipsae)
        except (TypeError, ValueError):
            return {}
        if not math.isfinite(ipsae) or not 0.0 <= ipsae <= 1.0:
            return {}
        if (
            str(payload.get("artifact_class") or "").strip() != "validated_binder_complex"
            or str(payload.get("result_set") or "").strip() != "binder_candidates"
            or str(payload.get("stage_family") or "").strip() != "binder_design"
        ):
            return {}
    fields = {
        "review_profile_id": profile_id,
        "review_contract_version": REVIEW_CONTRACT_VERSION,
        "review_contract_source": "producer",
        "review_role_map": role_map,
    }
    if profile_id == "binder_design_v1":
        fields.update(
            {
                "artifact_class": "validated_binder_complex",
                "artifact_schema_version": 1,
            }
        )
    return fields


def _resolve_protenix_dialect_producer_model_id(
    job: Optional[Job],
    job_params: Dict[str, Any],
    metrics: Optional[Dict[str, Any]] = None,
) -> str:
    """Distinguish OpenDDE v2 from Protenix when sharing the Protenix-dialect ingester."""
    opendde_tokens = {"opendde", "opendde_v2", "opendde_v2_co"}
    if isinstance(metrics, dict):
        validator = str(metrics.get("validator") or "").strip().lower()
        if validator in opendde_tokens:
            return "opendde"
        if validator in {"protenix", "protenix_v2"}:
            return "protenix"
        if str(metrics.get("model_version") or "").strip().lower() == "opendde_v2":
            return "opendde"
        if str(metrics.get("aligned_error_format") or "").strip().lower() == "opendde_full_json":
            return "opendde"
    if (
        str(getattr(job, "model_id", "") or "").strip().lower() == "opendde"
        or str(job_params.get("pred_method", "") or "").strip().lower() in opendde_tokens
        or str(job_params.get("structure_validator", "") or "").strip().lower() in opendde_tokens
        or str(job_params.get("generator", "") or "").strip().lower() == "opendde_co"
        or str(job_params.get("pcad_backend", "") or "").strip().lower() == "opendde_co"
    ):
        return "opendde"
    return "protenix"


def _fampnn_producer_identity(payload: Any, structure_path: Optional[Path]) -> Optional[str]:
    # The native sidecar binds the produced structure, not an upstream sequence
    # whose scores may also accompany a later prediction. No path/name inference.
    if (not isinstance(payload, dict) or payload.get("producer_model_id") != "fampnn"
            or not structure_path or not payload.get("producer_structure_sha256")):
        return None
    return ("fampnn" if hashlib.sha256(structure_path.read_bytes()).hexdigest()
            == payload["producer_structure_sha256"] else None)


def _default_fampnn_metrics() -> Dict[str, Any]:
    return {
        "avg_psce": None,
        "max_residue_psce": None,
        "min_residue_psce": None,
        "chain_avg_psce": None,
        "sequence": None,
        "binder_sequence": None,
        "binder_length": None,
        "mpnn_score": None,
        "seq_probs_available": False,
        "mean_sampled_prob": None,
        "min_sampled_prob": None,
        "mean_sampled_log_prob": None,
        "total_sampled_log_prob": None,
        "mean_entropy": None,
        "max_entropy": None,
        "low_confidence_positions": None,
        "mutation_scoring_available": False,
        "mutation_score_source": None,
        "mutation_score_scope": None,
        "mutation_opportunity_count": None,
        "top_model_favored_mutations": None,
    }


def _compute_binder_metrics_from_structure(structure_path: Optional[Path]) -> Dict[str, Any]:
    metrics = {
        "binder_sequence": None,
        "binder_length": None,
    }
    if not structure_path or not structure_path.exists():
        return metrics

    try:
        sequences = extract_sequence_from_pdb(str(structure_path))
        if not sequences:
            return metrics
        if len(sequences) < 2:
            return metrics

        binder_chains = identify_binder_chains(sequences, str(structure_path))
        ordered_chain_ids = [
            chain_id
            for chain_id in dict.fromkeys(binder_chains.values())
            if chain_id in sequences
        ]

        if ordered_chain_ids:
            binder_sequences = [
                sequences[chain_id]
                for chain_id in ordered_chain_ids
                if sequences.get(chain_id)
            ]
            if binder_sequences:
                metrics["binder_sequence"] = "|".join(binder_sequences)
                metrics["binder_length"] = sum(len(seq) for seq in binder_sequences)
                return metrics

        heavy_chain = sequences.get("H")
        if heavy_chain:
            metrics["binder_sequence"] = heavy_chain
            metrics["binder_length"] = len(heavy_chain)
            return metrics


    except Exception as exc:
        print(f"[Ingester] Failed binder metric extraction for {structure_path}: {exc}")

    return metrics


def _compute_fampnn_metrics_from_structure(structure_path: Optional[Path], policy=None) -> Dict[str, Any]:
    metrics = _default_fampnn_metrics()
    if not structure_path or not structure_path.exists():
        return metrics
    metrics.update(_compute_binder_metrics_from_structure(structure_path))
    from services.structure_utils import fampnn_psce_authority
    owner = fampnn_psce_authority()
    # Sidecar-free imports retain the historical fallback's all-chain/CB scope,
    # but now record it. Never apply this policy to an existing unknown scalar.
    policy = policy if policy is not None else owner.psce_policy("all_chains", False)
    try:
        profile = owner.compute_psce_profile(structure_path, policy)
    except owner.NoScoredSidechainError:
        return metrics
    summary = profile["summary"]
    metrics.update(avg_psce=round(summary["avg_psce"], 2),
                   max_residue_psce=round(summary["max_psce"], 2),
                   min_residue_psce=round(summary["min_psce"], 2),
                   chain_avg_psce={c: round(v["avg_psce"], 2) for c, v in profile["chains"].items()},
                   psce_policy=policy)
    return metrics


def _build_fampnn_payload(fam_payload: Optional[Dict[str, Any]], fam_metrics: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    payload = dict(fam_payload or {})
    if fam_metrics.get("psce_policy") is not None:
        payload["psce_policy"] = fam_metrics["psce_policy"]
    if fam_metrics.get("chain_avg_psce") and not isinstance(payload.get("chain_avg_psce"), dict):
        payload["chain_avg_psce"] = fam_metrics["chain_avg_psce"]
    if fam_metrics.get("avg_psce") is not None and safe_float(payload.get("fampnn_avg_psce")) is None:
        payload["fampnn_avg_psce"] = fam_metrics["avg_psce"]
    if fam_metrics.get("max_residue_psce") is not None and safe_float(payload.get("fampnn_max_residue_psce")) is None:
        payload["fampnn_max_residue_psce"] = fam_metrics["max_residue_psce"]
    if fam_metrics.get("min_residue_psce") is not None and safe_float(payload.get("fampnn_min_residue_psce")) is None:
        payload["fampnn_min_residue_psce"] = fam_metrics["min_residue_psce"]
    return payload or None


def _extract_fampnn_metrics(
    fam_payload: Optional[Dict[str, Any]],
    structure_path: Optional[Path] = None,
    *, allow_structure_psce: bool = False,
) -> Dict[str, Any]:
    metrics = _default_fampnn_metrics()

    chain_avg_psce: Optional[Dict[str, float]] = None
    avg_psce: Optional[float] = None
    max_residue_psce: Optional[float] = None
    min_residue_psce: Optional[float] = None
    sequence: Optional[str] = None
    binder_sequence: Optional[str] = None
    binder_length: Optional[int] = None
    mpnn_score: Optional[float] = None
    seq_probs_available = False
    mean_sampled_prob: Optional[float] = None
    min_sampled_prob: Optional[float] = None
    mean_sampled_log_prob: Optional[float] = None
    total_sampled_log_prob: Optional[float] = None
    mean_entropy: Optional[float] = None
    max_entropy: Optional[float] = None
    low_confidence_positions: Optional[List[Dict[str, Any]]] = None
    mutation_scoring_available = False
    mutation_score_source: Optional[str] = None
    mutation_score_scope: Optional[str] = None
    mutation_opportunity_count: Optional[int] = None
    top_model_favored_mutations: Optional[List[Dict[str, Any]]] = None

    if isinstance(fam_payload, dict):
        chain_avg_raw = fam_payload.get("chain_avg_psce")
        if isinstance(chain_avg_raw, dict):
            normalized_chain_avg: Dict[str, float] = {}
            for chain_id, raw_value in chain_avg_raw.items():
                numeric = safe_float(raw_value)
                if numeric is None:
                    continue
                normalized_chain_avg[str(chain_id)] = numeric
            chain_avg_psce = normalized_chain_avg or None

        avg_psce = safe_float(fam_payload.get("fampnn_avg_psce"))
        # Chain means cannot reconstruct a residue-weighted overall mean.

        max_residue_psce = safe_float(fam_payload.get("fampnn_max_residue_psce"))
        min_residue_psce = safe_float(fam_payload.get("fampnn_min_residue_psce"))
        mpnn_score = safe_float(fam_payload.get("mpnn_score") or fam_payload.get("seq_mpnn_score"))
        seq_probs_available = bool(fam_payload.get("fampnn_seq_probs_available"))
        mean_sampled_prob = safe_float(fam_payload.get("fampnn_mean_sampled_prob"))
        min_sampled_prob = safe_float(fam_payload.get("fampnn_min_sampled_prob"))
        mean_sampled_log_prob = safe_float(fam_payload.get("fampnn_mean_sampled_log_prob"))
        total_sampled_log_prob = safe_float(fam_payload.get("fampnn_total_sampled_log_prob"))
        mean_entropy = safe_float(fam_payload.get("fampnn_mean_entropy"))
        max_entropy = safe_float(fam_payload.get("fampnn_max_entropy"))
        low_confidence_raw = fam_payload.get("fampnn_low_confidence_positions")
        if isinstance(low_confidence_raw, list):
            low_confidence_positions = [item for item in low_confidence_raw if isinstance(item, dict)] or None

        mutation_scoring_available = bool(fam_payload.get("fampnn_mutation_scoring_available"))
        mutation_source_raw = fam_payload.get("fampnn_mutation_score_source")
        if isinstance(mutation_source_raw, str) and mutation_source_raw.strip():
            mutation_score_source = mutation_source_raw.strip()
        mutation_scope_raw = fam_payload.get("fampnn_mutation_score_scope")
        if isinstance(mutation_scope_raw, str) and mutation_scope_raw.strip():
            mutation_score_scope = mutation_scope_raw.strip()
        try:
            raw_count = fam_payload.get("fampnn_mutation_opportunity_count")
            mutation_opportunity_count = int(raw_count) if raw_count is not None else None
        except (TypeError, ValueError):
            mutation_opportunity_count = None
        top_mutations_raw = fam_payload.get("fampnn_top_model_favored_mutations")
        if isinstance(top_mutations_raw, list):
            top_model_favored_mutations = [item for item in top_mutations_raw if isinstance(item, dict)] or None

        sequence_text = fam_payload.get("sequence")
        sequence = str(sequence_text).strip() if isinstance(sequence_text, str) and sequence_text.strip() else None
        if sequence:
            first_chain = sequence.split("|", 1)[0].strip()
            if ":" in first_chain:
                _, chain_sequence = first_chain.split(":", 1)
                first_chain = chain_sequence.strip()
            if first_chain:
                binder_sequence = first_chain
                binder_length = len(first_chain)

    policy = fam_payload.get("psce_policy") if isinstance(fam_payload, dict) else None
    if policy is not None:
        from services.structure_utils import fampnn_psce_authority
        policy = fampnn_psce_authority().validate_psce_policy(policy)
        metrics["psce_policy"] = policy
    # Never fill gaps in an unlabelled historical score using a guessed policy.
    # Complete producer sidecars need no second parse (including sequence).
    need_scores = any(v is None for v in (avg_psce, max_residue_psce, min_residue_psce))
    historical_scores = policy is None and any(v is not None for v in (avg_psce, max_residue_psce, min_residue_psce, chain_avg_psce))
    structure_metrics = _default_fampnn_metrics()
    if need_scores and not historical_scores and allow_structure_psce:
        # Only an explicit FAMPNN structure producer may interpret its B field
        # as PSCE. Prediction/validation structures carry different quantities.
        structure_metrics = _compute_fampnn_metrics_from_structure(structure_path, policy)
        if structure_metrics.get("psce_policy"):
            metrics["psce_policy"] = structure_metrics["psce_policy"]
    elif binder_sequence is None and structure_path:
        structure_metrics.update(_compute_binder_metrics_from_structure(structure_path))
    if avg_psce is None:
        avg_psce = structure_metrics["avg_psce"]
    if max_residue_psce is None:
        max_residue_psce = structure_metrics["max_residue_psce"]
    if min_residue_psce is None:
        min_residue_psce = structure_metrics["min_residue_psce"]
    if chain_avg_psce is None:
        chain_avg_psce = structure_metrics["chain_avg_psce"]
    if binder_sequence is None:
        binder_sequence = structure_metrics["binder_sequence"]
    if binder_length is None:
        binder_length = structure_metrics["binder_length"]

    metrics.update({
        "avg_psce": avg_psce,
        "max_residue_psce": max_residue_psce,
        "min_residue_psce": min_residue_psce,
        "chain_avg_psce": chain_avg_psce,
        "sequence": sequence,
        "binder_sequence": binder_sequence,
        "binder_length": binder_length,
        "mpnn_score": mpnn_score,
        "seq_probs_available": seq_probs_available,
        "mean_sampled_prob": mean_sampled_prob,
        "min_sampled_prob": min_sampled_prob,
        "mean_sampled_log_prob": mean_sampled_log_prob,
        "total_sampled_log_prob": total_sampled_log_prob,
        "mean_entropy": mean_entropy,
        "max_entropy": max_entropy,
        "low_confidence_positions": low_confidence_positions,
        "mutation_scoring_available": mutation_scoring_available,
        "mutation_score_source": mutation_score_source,
        "mutation_score_scope": mutation_score_scope,
        "mutation_opportunity_count": mutation_opportunity_count,
        "top_model_favored_mutations": top_model_favored_mutations,
    })
    return metrics


def _ordered_unique(values: List[str]) -> List[str]:
    seen: set[str] = set()
    ordered: List[str] = []
    for value in values:
        normalized = str(value or "").strip()
        if not normalized or normalized in seen:
            continue
        seen.add(normalized)
        ordered.append(normalized)
    return ordered


def _candidate_source_design_names(design_name: str) -> List[str]:
    stem = Path(str(design_name or "")).stem.strip()
    if not stem:
        return []

    candidates = [stem]

    if "_ppiflow_" in stem:
        upstream = stem.split("_ppiflow_", 1)[0].strip()
        if upstream:
            candidates.append(upstream)

    if "_seq_" in stem:
        prefix, suffix = stem.rsplit("_seq_", 1)
        candidates.append(prefix)
        if suffix.isdigit():
            candidates.append(f"{prefix}_seq_{suffix}")

    return _ordered_unique(candidates)


_UUID_TOKEN_RE = re.compile(
    r"[0-9a-fA-F]{8}-"
    r"[0-9a-fA-F]{4}-"
    r"[0-9a-fA-F]{4}-"
    r"[0-9a-fA-F]{4}-"
    r"[0-9a-fA-F]{12}"
)


def _candidate_source_design_ids(design_name: str) -> List[str]:
    stem = Path(str(design_name or "")).stem.strip()
    if not stem:
        return []

    candidates: List[str] = []
    search_values = [stem]
    if "_seq_" in stem:
        prefix, _suffix = stem.rsplit("_seq_", 1)
        search_values.append(prefix)

    for value in search_values:
        stripped = re.sub(r"^job\d+_", "", value)
        for token in stripped.split("_"):
            token = token.strip()
            if token and _UUID_TOKEN_RE.fullmatch(token):
                candidates.append(token)
        for match in _UUID_TOKEN_RE.findall(stripped):
            candidates.append(match)

    return _ordered_unique(candidates)


_SOURCE_LINEAGE_LOAD_ONLY_COLUMNS = (
    Design.id,
    Design.job_id,
    Design.name,
    Design.pdb_path,
    Design.origin_design_id,
    Design.origin_job_id,
    Design.origin_backbone_design_id,
    Design.stage_family,
    Design.stage_mode,
    Design.source_stage_job_id,
    Design.source_stage_family,
    Design.source_stage_mode,
    Design.artifact_class,
    Design.artifact_schema_version,
    Design.source_pdb_path,
    Design.source_design_name,
    Design.binder_length,
    Design.antibody_type,
    Design.humanness_score,
    Design.cdr_h1_length,
    Design.cdr_h2_length,
    Design.cdr_h3_length,
    Design.cdr_l1_length,
    Design.cdr_l2_length,
    Design.cdr_l3_length,
    Design.fr2_contacts,
    Design.de_loop,
    Design.fr3_contacts,
    Design.fr4_contacts,
    Design.rog,
    Design.rfd_rog,
    Design.epitope_contact_count,
    Design.epitope_min_distance,
    Design.epitope_min_atom_distance,
    Design.epitope_nearest_antibody_residue,
    Design.epitope_nearest_target_residue,
    Design.epitope_nearest_antibody_atom,
    Design.epitope_nearest_target_atom,
    Design.epitope_mapping_mode,
    Design.epitope_centroid_distance,
    Design.target_contact_count,
    Design.target_min_distance,
    Design.target_min_atom_distance,
    Design.target_nearest_antibody_residue,
    Design.target_nearest_target_residue,
    Design.target_nearest_antibody_atom,
    Design.target_nearest_target_atom,
    Design.target_centroid_distance,
    Design.detected_antibody_chains,
    Design.detected_target_chain,
    Design.antibody_residue_count,
    Design.target_residue_count,
    Design.epitope_residue_count,
    Design.passed_screen,
    Design.rfa_hotspot_covered_count,
)


def _parse_source_pdb_paths(raw_value: Any) -> List[Path]:
    if raw_value in (None, "", [], (), {}):
        return []
    if isinstance(raw_value, (list, tuple, set)):
        values = list(raw_value)
    else:
        values = [part.strip() for part in str(raw_value).split(",") if part.strip()]
    paths: List[Path] = []
    for value in values:
        try:
            paths.append(Path(str(value)).expanduser())
        except Exception:
            continue
    return paths


def _build_source_design_index(params: Dict[str, Any]) -> Dict[str, Optional[Dict[str, Any]]]:
    index: Dict[str, Optional[Dict[str, Any]]] = {}
    for pdb_path in _parse_source_pdb_paths(params.get("pdb_paths")):
        payload = {
            "source_pdb_path": str(pdb_path),
            "source_design_name": pdb_path.stem,
        }
        for key in _candidate_source_design_names(pdb_path.stem):
            if key not in index:
                index[key] = payload
            elif index[key] != payload:
                index[key] = None  # Ambiguous legacy alias, not a source identity.
    return index


def _extract_stage_settings(params: Dict[str, Any], stage_family: Optional[str], stage_mode: Optional[str]) -> Optional[Dict[str, Any]]:
    family = str(stage_family or "").strip().lower()
    if family == "maturation":
        family = "ppiflow"

    key_groups = {
        "caliby": (
            "caliby_model_name",
            "caliby_packer_model_name",
            "caliby_num_seqs_per_pdb",
            "caliby_batch_size",
            "caliby_num_workers",
            "caliby_clean_num_workers",
            "caliby_temperature",
            "caliby_omit_aas",
            "caliby_run_self_consistency_eval",
            "caliby_self_consistency_num_models",
            "caliby_self_consistency_num_recycles",
            "caliby_self_consistency_use_multimer",
            "caliby_fixed_pos_override_seq",
            "caliby_pos_restrict_aatype",
            "caliby_symmetry_pos",
            "enable_caliby_filter",
            "caliby_max_potts_energy",
            "caliby_min_sc_plddt",
            "caliby_max_sc_rmsd",
            "caliby_sampling_overrides_json",
            "seqs_per_design",
            "antibody_design_mode",
            "antibody_design_loops",
        ),
        "fampnn": (
            "fampnn_checkpoint",
            "fampnn_checkpoint_path",
            "fampnn_constraint_mode",
            "fampnn_temperature",
            "fampnn_num_steps",
            "fampnn_psce_threshold",
            "fampnn_exclude_cys",
            "fampnn_repack_last",
            "fampnn_seq_only",
            "fampnn_extra_config",
            "seqs_per_design",
        ),
        "ppiflow": (
            "ppiflow_mode",
            "ppiflow_stage_mode",
            "ppiflow_tuning_profile",
            "ppiflow_start_t",
            "ppiflow_samples_per_target",
            "ppiflow_retry_limit",
            "ppiflow_config",
            "ppiflow_checkpoint",
            "ppiflow_checkpoint_path",
            "ppiflow_weights_dir",
            "ppiflow_antigen_chain",
            "ppiflow_heavy_chain",
            "ppiflow_light_chain",
            "ppiflow_selected_loops",
            "ppiflow_objective_mode",
            "ppiflow_objective_threshold",
            "maturation_design_mode",
            "maturation_redesign_enabled",
            "maturation_redesign_temp",
            "maturation_redesign_steps",
            "maturation_redesign_top_n",
            "maturation_anchor_threshold",
            "maturation_anchor_distance_cutoff",
            "maturation_min_improvement",
            "maturation_filter_percentile",
        ),
    }

    settings: Dict[str, Any] = {}
    for key in key_groups.get(family, ()):
        value = params.get(key)
        if value in (None, "", [], {}, ()):
            continue
        settings[key] = value

    if stage_mode and "stage_mode" not in settings:
        settings["stage_mode"] = stage_mode
    return settings or None


def _find_first_existing_path(candidates: List[Path]) -> Optional[Path]:
    for candidate in candidates:
        try:
            if candidate.exists():
                return candidate
        except Exception:
            continue
    return None


def _find_fampnn_sidecar_path(structure_path: Path, output_path: Optional[Path] = None) -> Optional[Path]:
    candidates = [structure_path.with_suffix(".json")]
    if output_path is not None:
        candidates.extend([
            output_path / "run" / "ppiflow" / "redesign_debug" / f"{structure_path.stem}.json",
            output_path / "ppiflow" / "redesign_debug" / f"{structure_path.stem}.json",
            output_path / "run" / "fampnn" / "results" / f"{structure_path.stem}.json",
            output_path / "fampnn" / "results" / f"{structure_path.stem}.json",
        ])
    return _find_first_existing_path(candidates)


def _normalize_scope_value(raw_value: Any) -> Optional[Dict[str, Any]]:
    if raw_value is None:
        return None
    if isinstance(raw_value, dict):
        cleaned = {key: value for key, value in raw_value.items() if value not in (None, "", [], {}, ())}
        return cleaned or None
    if isinstance(raw_value, (list, tuple, set)):
        cleaned = [str(item).strip().upper() for item in raw_value if str(item).strip()]
        return {"selected_loops": sorted(set(cleaned))} if cleaned else None
    if isinstance(raw_value, str):
        text = raw_value.strip()
        if not text:
            return None
        tokens = [token.strip().upper() for token in text.replace(";", ",").replace("|", ",").split(",") if token.strip()]
        if len(tokens) > 1:
            return {"selected_loops": sorted(set(tokens))}
        return {"value": text}
    return {"value": raw_value}


def _job_stage_context(job: Optional[Job]) -> Dict[str, Any]:
    params = _parse_job_params(job.params if job else None)
    model_id = str(job.model_id or "").strip().lower() if job else ""
    mode = str(job.mode or "").strip().lower() if job else ""
    raw_round_step = (getattr(job, "provenance", None) or {}).get("binder_round_step")
    round_step = (dict(raw_round_step) if isinstance(raw_round_step, dict)
                  and raw_round_step.get("schema_version") == 1 else None)
    # Applicability selectors come only from persisted server-owned Job fields.
    # Request params may carry workflow inputs, but cannot mint review authority.
    stage_family = str(getattr(job, "stage_family", None) or "").strip().lower() or None
    stage_mode = str(getattr(job, "stage_mode", None) or "").strip().lower() or None
    if not stage_family:
        if mode == "maturation_child":
            stage_family = "ppiflow"
            stage_mode = stage_mode or "maturation"
        elif "confornets" in model_id or "confornets" in mode:
            stage_family = "confornets"
        elif "esmfold2" in model_id or "esmfold2" in mode:
            stage_family = "esmfold2"
            stage_mode = stage_mode or "predict"
        elif "caliby" in model_id:
            stage_family = "caliby"
        elif "fampnn" in model_id:
            stage_family = "fampnn"
        elif "antibody" in model_id or "antibody" in mode:
            stage_family = "antibody"
        elif model_id == "protein_modification_experimental" and mode == "region_redesign":
            stage_family = "protein_local_redesign_validation"
            stage_mode = "region_redesign"

    selected_loop_scope = _normalize_scope_value(params.get("selected_loop_scope"))
    if selected_loop_scope is None:
        for key in (
            "ppiflow_selected_loops",
            "selected_loops",
            "loop_ids",
            "selected_residues",
            "antibody_design_loops",
        ):
            selected_loop_scope = _normalize_scope_value(params.get(key))
            if selected_loop_scope:
                break

    lineage_root_job_id = (
        (round_step or {}).get("root_job_id")
        or params.get("lineage_root_job_id")
        or params.get("iteration_source_root_job_id")
        or params.get("resume_root_job_id")
        or getattr(job, "parent_job_id", None)
        or getattr(job, "id", None)
    )
    origin_job_id = (
        params.get("selection_source_job_id")
        or params.get("iteration_source_job_id")
        or getattr(job, "parent_job_id", None)
        or getattr(job, "id", None)
    )

    selection_manifest = None
    selection_manifest_path = None
    selection_dir = params.get("selected_input_dir") or params.get("iteration_selection_dir")
    manifest_candidate = params.get("selected_input_manifest") or params.get("source_selection_manifest_path")
    from services.storage_paths import resolve_storage_path, to_relative_storage_path
    if manifest_candidate:
        try:
            selection_manifest_path = resolve_storage_path(str(manifest_candidate))
        except Exception:
            selection_manifest_path = None
    elif selection_dir:
        try:
            selection_manifest_path = resolve_storage_path(str(selection_dir)) / "selection_manifest.json"
        except Exception:
            selection_manifest_path = None
    if selection_manifest_path:
        try:
            selection_manifest = _load_json_payload(selection_manifest_path)
        except Exception:
            selection_manifest = None

    selection_index: Dict[str, Optional[Dict[str, Any]]] = {}
    if selection_manifest and isinstance(selection_manifest.get("designs"), list):
        for item in selection_manifest["designs"]:
            if not isinstance(item, dict):
                continue
            for key in (
                str(item.get("selection_pdb_path") or "").strip(),
                Path(str(item.get("selection_pdb_path") or "")).stem if item.get("selection_pdb_path") else "",
                str(item.get("design_id") or "").strip(),
                str(item.get("design_name") or "").strip(),
            ):
                if key:
                    if key not in selection_index:
                        selection_index[key] = item
                    elif selection_index[key] != item:
                        selection_index[key] = None

    # Canonical checkpoint submission seals this already retained selection.
    # Its ancestry survives producer-row deletion without trusting an arbitrary
    # caller-authored manifest or replacing ordinary selected-parent checks.
    retained_checkpoint_selection = False
    binding = params.get("checkpoint_successor") or {}
    sealed = (getattr(job, "provenance", None) or {}).get("checkpoint_successor_selection_sha256")
    if sealed and selection_manifest_path and isinstance(selection_manifest, dict):
        try:
            retained_checkpoint_selection = (
                isinstance(binding, dict) and bool(binding.get("source_job_id"))
                and selection_manifest.get("source_job_id") == binding["source_job_id"]
                and hashlib.sha256(selection_manifest_path.read_bytes()).hexdigest() == sealed)
        except OSError:
            pass
    source_design_index = _build_source_design_index(params)
    stage_settings = _extract_stage_settings(params, stage_family, stage_mode)

    source_stage_job_id = (
        (round_step or {}).get("source_job_id")
        or params.get("source_stage_job_id")
        or params.get("selected_input_source_job_id")
        or getattr(job, "source_stage_job_id", None)
    )
    source_stage_family = str(
        params.get("source_stage_family")
        or params.get("selected_input_stage_family")
        or getattr(job, "source_stage_family", None)
        or ""
    ).strip().lower() or None
    source_stage_mode = str(
        params.get("source_stage_mode")
        or params.get("selected_input_stage_mode")
        or getattr(job, "source_stage_mode", None)
        or ""
    ).strip().lower() or None
    source_selection_count = params.get("source_selection_count") or getattr(job, "source_selection_count", None)
    selected_input_artifact_class = normalize_antibody_artifact_class(
        params.get("selected_input_artifact_class")
        or (selection_manifest.get("selected_input_artifact_class") if isinstance(selection_manifest, dict) else None)
        or getattr(job, "selected_input_artifact_class", None)
    )
    selected_input_schema_version = normalize_antibody_pipeline_contract_version(
        params.get("selected_input_schema_version")
        or (selection_manifest.get("selected_input_schema_version") if isinstance(selection_manifest, dict) else None)
        or getattr(job, "selected_input_schema_version", None)
    )
    if selected_input_artifact_class and selected_input_schema_version is None:
        selected_input_schema_version = ANTIBODY_PIPELINE_CONTRACT_VERSION
    artifact_class = normalize_antibody_artifact_class(
        infer_antibody_artifact_class_from_stage(stage_family, stage_mode)
    )
    artifact_schema_version = ANTIBODY_PIPELINE_CONTRACT_VERSION if artifact_class else None
    if stage_family == "protein_local_redesign_validation" and stage_mode == "region_redesign":
        artifact_class = "validated_local_redesign_structure"
        artifact_schema_version = REVIEW_CONTRACT_VERSION

    inferred_review_contract = resolve_result_contract(
        model_type=getattr(job, "model_id", None),
        stage_family=stage_family,
        stage_mode=stage_mode,
        artifact_class=artifact_class,
        provenance={"model_id": getattr(job, "model_id", None)},
    )
    review_profile_id = inferred_review_contract.analysis_contract_id
    review_role_map = None
    if review_profile_id in {"antibody_backbone_v1", "ppiflow_maturation_v1"}:
        target_chains = params.get("antigen_chains") or params.get("target_chains")
        if isinstance(target_chains, str):
            target_chains = [chain.strip() for chain in target_chains.split(",") if chain.strip()]
        review_role_map = {
            "result_role": "antibody_binder",
            "target_chains": target_chains if isinstance(target_chains, list) else [],
        }
    review_contract_source = "job_identity" if review_profile_id else None

    portable_manifest_path = (
        to_relative_storage_path(selection_manifest_path) if selection_manifest_path else None
    )
    portable_selection_dir = (
        to_relative_storage_path(selection_dir) if selection_dir else None
    )
    compact_selection_manifest = None
    if isinstance(selection_manifest, dict):
        compact_selection_manifest = {
            k: v for k, v in selection_manifest.items() if k != "designs"
        }
        if isinstance(selection_manifest.get("designs"), list):
            compact_selection_manifest["design_count"] = len(selection_manifest["designs"])
        if portable_manifest_path:
            compact_selection_manifest["manifest_path"] = portable_manifest_path

    provenance = {
        "job_id": getattr(job, "id", None),
        "job_name": getattr(job, "name", None),
        "model_id": getattr(job, "model_id", None),
        "mode": getattr(job, "mode", None),
        "stage_family": stage_family,
        "stage_mode": stage_mode,
        "lineage_root_job_id": lineage_root_job_id,
        "origin_job_id": origin_job_id,
        "selection_source_type": params.get("selection_source_type"),
        "selection_source_job_id": params.get("selection_source_job_id") or params.get("iteration_source_job_id"),
        "selection_dataset_name": params.get("selection_dataset_name"),
        "selected_loop_scope": selected_loop_scope,
        "source_stage_job_id": source_stage_job_id,
        "source_stage_family": source_stage_family,
        "source_stage_mode": source_stage_mode,
        "source_selection_manifest_path": portable_manifest_path,
        "source_selection_count": source_selection_count,
        "selected_input_dir": portable_selection_dir,
        "selected_input_manifest": portable_manifest_path,
        "selected_input_artifact_class": selected_input_artifact_class,
        "selected_input_schema_version": selected_input_schema_version,
        "artifact_class": artifact_class,
        "artifact_schema_version": artifact_schema_version,
        "review_profile_id": review_profile_id,
        "review_contract_source": review_contract_source,
        "review_role_map": review_role_map,
        "review_artifact_manifest": None,
        "iteration_action": params.get("iteration_action"),
        "ppiflow_stage_target": params.get("ppiflow_stage_target"),
        "ppiflow_stage_mode": params.get("ppiflow_stage_mode"),
        "stage_settings": stage_settings,
        "selection_manifest": compact_selection_manifest,
    }
    if round_step is not None:
        # The server-owned handoff is an identity link, not inherited numerical
        # evidence. Output chain roles remain with the native producer adapter.
        provenance["binder_round_step"] = round_step
    return {
        "params": params,
        "binder_round_step": round_step,
        "stage_family": stage_family,
        "stage_mode": stage_mode,
        "lineage_root_job_id": lineage_root_job_id,
        "origin_job_id": origin_job_id,
        "selected_loop_scope": selected_loop_scope,
        "source_stage_job_id": source_stage_job_id,
        "source_stage_family": source_stage_family,
        "source_stage_mode": source_stage_mode,
        "source_selection_manifest_path": str(selection_manifest_path) if selection_manifest_path else None,
        "source_selection_count": source_selection_count,
        "selected_input_artifact_class": selected_input_artifact_class,
        "selected_input_schema_version": selected_input_schema_version,
        "artifact_class": artifact_class,
        "artifact_schema_version": artifact_schema_version,
        "review_profile_id": review_profile_id,
        "review_contract_source": review_contract_source,
        "review_role_map": review_role_map,
        "review_artifact_manifest": None,
        "provenance": provenance,
        "selection_index": selection_index,
        "retained_checkpoint_selection": retained_checkpoint_selection,
        "source_design_index": source_design_index,
    }


async def _resolve_job_param_from_lineage(
    session: AsyncSession,
    job: Optional[Job],
    params: Dict[str, Any],
    *keys: str,
) -> Any:
    for key in keys:
        value = params.get(key)
        if value not in (None, "", [], {}):
            return value

    related_job_ids: List[str] = []
    if job:
        for candidate in (
            getattr(job, "parent_job_id", None),
            params.get("selection_source_job_id"),
            params.get("iteration_source_job_id"),
            params.get("iteration_source_root_job_id"),
            params.get("resume_root_job_id"),
            params.get("lineage_root_job_id"),
        ):
            candidate_id = str(candidate).strip() if candidate else ""
            if candidate_id and candidate_id not in related_job_ids and candidate_id != getattr(job, "id", None):
                related_job_ids.append(candidate_id)

    for job_id in related_job_ids:
        result = await session.execute(select(Job.params).where(Job.id == job_id))
        row = result.one_or_none()
        lineage_params = _parse_job_params(row[0] if row else None)
        for key in keys:
            value = lineage_params.get(key)
            if value not in (None, "", [], {}):
                return value
    return None


async def _resolve_parent_design_lineage(
    session: AsyncSession,
    context: Dict[str, Any],
    design_name: str,
    *,
    cache: Optional[Dict[str, Optional[Design]]] = None,
    structure_path: Optional[Path] = None,
    source_identity: Optional[Dict[str, Any]] = None,
) -> Dict[str, Optional[str]]:
    if cache is None:
        cache = {}
    selection_index = context.get("selection_index") or {}
    round_step = context.get("binder_round_step")
    candidate_source_ids = [] if round_step is not None else _candidate_source_design_ids(design_name)
    if structure_path is not None:
        sample_identity = _load_json_payload(structure_path.with_name(
            f"{structure_path.stem}_sample_identity.json"))
        source = (sample_identity or {}).get("source") or {}
        meta = (source.get("source_meta") or {}) if isinstance(source, dict) else {}
        if isinstance(meta, dict) and (meta.get("source_design_id") or meta.get("design_id")):
            source_identity = {
                **meta,
                "source_design_id": meta.get("source_design_id") or meta.get("design_id"),
                "source_job_id": meta.get("source_job_id") or meta.get("design_job_id"),
                "source_pdb_path": source.get("source_path"),
            }
    if round_step is not None:
        # One round step owns one exact input candidate, including every native
        # sample it emits. Never reconstruct that parent from an output name.
        step_source = round_step.get("source_design_id")
        if source_identity and source_identity.get("source_design_id") and step_source:
            if str(source_identity["source_design_id"]) != str(step_source):
                raise ValueError("native sample source differs from its binder round input")
        source_identity = ({"source_design_id": step_source,
                            "source_job_id": round_step.get("source_job_id")}
                           if step_source else None)
    manifest_item = None
    if source_identity and source_identity.get("source_design_id"):
        manifest_item = {
            **source_identity,
            "design_id": source_identity["source_design_id"],
            "design_job_id": source_identity.get("source_job_id") or context.get("source_stage_job_id"),
        }
    if round_step is None and manifest_item is None and structure_path is not None:
        manifest_item = selection_index.get(str(structure_path))
    if round_step is None and manifest_item is None:
        manifest_item = selection_index.get(design_name)
    if round_step is None and manifest_item is None:
        stem = Path(design_name).stem
        manifest_item = selection_index.get(stem)
    if round_step is None and manifest_item is None:
        for key in _candidate_source_design_names(design_name):
            match = selection_index.get(key)
            if key not in selection_index:
                match = (context.get("source_design_index") or {}).get(key)
            if match:
                manifest_item = match
                break

    parent_design_id = None
    if manifest_item:
        for key in ("design_id", "source_design_id"):
            value = manifest_item.get(key)
            if value:
                parent_design_id = str(value).strip()
                break
    source_pdb_path = None
    if manifest_item:
        for key in ("source_pdb_path", "pdb_path"):
            value = manifest_item.get(key)
            if value:
                source_pdb_path = str(value).strip()
                break
    source_design_name = None
    if manifest_item:
        for key in ("source_design_name", "design_name"):
            value = manifest_item.get(key)
            if value:
                source_design_name = str(value).strip()
                break
    if source_design_name:
        candidate_source_ids.extend(_candidate_source_design_ids(source_design_name))
    source_stage_job_id = str(manifest_item.get("design_job_id")).strip() if manifest_item and manifest_item.get("design_job_id") else context.get("source_stage_job_id")
    source_stage_family = str((manifest_item.get("design_stage_family") if manifest_item else None) or context.get("source_stage_family") or "").strip().lower() or None
    source_stage_mode = str((manifest_item.get("design_stage_mode") if manifest_item else None) or context.get("source_stage_mode") or "").strip().lower() or None
    parent_design = None
    retained_parent = (context.get("retained_checkpoint_selection")
                       and manifest_item is not None and manifest_item in selection_index.values())
    if parent_design_id:
        parent_design = cache.get(parent_design_id)
        if parent_design is None and parent_design_id not in cache:
            result = await session.execute(
                select(Design).options(
                    load_only(*_SOURCE_LINEAGE_LOAD_ONLY_COLUMNS)
                ).where(Design.id == parent_design_id)
            )
            parent_design = result.scalar_one_or_none()
            cache[parent_design_id] = parent_design
        if ((parent_design is None and not retained_parent)
                or (parent_design is not None and source_stage_job_id and parent_design.job_id != source_stage_job_id)):
            raise ValueError("selected parent Design is missing or belongs to a different source job")
    if parent_design is None and not parent_design_id and candidate_source_ids:
        for candidate_id in _ordered_unique(candidate_source_ids):
            parent_design = cache.get(candidate_id)
            if parent_design is None and candidate_id not in cache:
                result = await session.execute(
                    select(Design).options(
                        load_only(*_SOURCE_LINEAGE_LOAD_ONLY_COLUMNS)
                    ).where(Design.id == candidate_id)
                )
                parent_design = result.scalar_one_or_none()
                cache[candidate_id] = parent_design
            if parent_design is not None and source_stage_job_id and parent_design.job_id != source_stage_job_id:
                raise ValueError("inferred parent Design belongs to a different source job")
            if parent_design is not None:
                parent_design_id = parent_design.id
                break
    if parent_design is None and not parent_design_id and source_pdb_path and source_stage_job_id:
        cache_key = f"pdb::{source_stage_job_id}::{source_pdb_path}"
        parent_design = cache.get(cache_key)
        if parent_design is None and cache_key not in cache:
            result = await session.execute(
                select(Design).options(
                    load_only(*_SOURCE_LINEAGE_LOAD_ONLY_COLUMNS)
                ).where(Design.pdb_path.in_(list({source_pdb_path, _portable_design_path(source_pdb_path) or source_pdb_path})),
                        Design.job_id == source_stage_job_id)
            )
            matches = result.scalars().all()
            if len(matches) > 1:
                raise ValueError("selected source structure matches multiple Designs")
            parent_design = matches[0] if matches else None
            cache[cache_key] = parent_design
        if parent_design is not None:
            parent_design_id = parent_design.id

    origin_design_id = None
    origin_backbone_design_id = None
    origin_job_id = None
    if parent_design:
        source_design_name = getattr(parent_design, "name", None) or source_design_name
        source_pdb_path = getattr(parent_design, "pdb_path", None) or source_pdb_path
        source_stage_job_id = source_stage_job_id or getattr(parent_design, "job_id", None)
        source_stage_family = source_stage_family or getattr(parent_design, "stage_family", None)
        source_stage_mode = source_stage_mode or getattr(parent_design, "stage_mode", None)
        origin_design_id = parent_design.origin_design_id or parent_design.id
        origin_backbone_design_id = parent_design.origin_backbone_design_id or parent_design.id
        origin_job_id = parent_design.job_id
        if parent_design.origin_design_id:
            # Historical rows can carry the immediate parent's Job beside an
            # ancestral Design. Resolve the pair from that Design, not the round.
            origin_owner = await session.scalar(select(Design.job_id).where(
                Design.id == parent_design.origin_design_id))
            origin_job_id = origin_owner or parent_design.origin_job_id
    elif parent_design_id:
        retained_item = manifest_item or {}
        origin_design_id = retained_item.get("origin_design_id") or parent_design_id
        origin_backbone_design_id = retained_item.get("origin_backbone_design_id") or parent_design_id
        origin_job_id = retained_item.get("origin_job_id") or retained_item.get("design_job_id")

    return {
        "parent_design_id": parent_design_id,
        "origin_design_id": origin_design_id,
        "origin_backbone_design_id": origin_backbone_design_id,
        "origin_job_id": origin_job_id,
        "source_stage_job_id": source_stage_job_id,
        "source_stage_family": source_stage_family,
        "source_stage_mode": source_stage_mode,
        "source_cdr_lengths": _extract_design_cdr_lengths(parent_design),
        "selection_manifest_item": manifest_item,
        "source_pdb_path": source_pdb_path,
        "source_design_name": source_design_name,
        "source_design": parent_design,
    }


def _design_lineage_fields(
    context: Dict[str, Any],
    lineage: Dict[str, Any],
    *,
    artifact_class_override: Optional[str] = None,
    producer_job: Optional[Job] = None,
    producer_payload: Any = None,
) -> Dict[str, Any]:
    fields = {
        "lineage_root_job_id": context.get("lineage_root_job_id"),
        "parent_design_id": lineage.get("parent_design_id"),
        "origin_design_id": lineage.get("origin_design_id"),
        "origin_job_id": lineage.get("origin_job_id") or context.get("origin_job_id"),
        "origin_backbone_design_id": lineage.get("origin_backbone_design_id"),
        "source_stage_job_id": lineage.get("source_stage_job_id") or context.get("source_stage_job_id"),
        "source_stage_family": lineage.get("source_stage_family") or context.get("source_stage_family"),
        "source_stage_mode": lineage.get("source_stage_mode") or context.get("source_stage_mode"),
        "source_pdb_path": lineage.get("source_pdb_path"),
        "source_design_name": lineage.get("source_design_name"),
        "artifact_class": artifact_class_override or context.get("artifact_class"),
        "artifact_schema_version": context.get("artifact_schema_version"),
        "review_profile_id": context.get("review_profile_id"),
        "review_contract_source": context.get("review_contract_source"),
        "review_role_map": context.get("review_role_map"),
        "review_artifact_manifest": context.get("review_artifact_manifest"),
    }
    fields.update(_trusted_producer_review_fields(producer_job, producer_payload))
    return fields


def _parse_hlt_cdr_lengths(structure_path: Optional[Path]) -> Dict[str, int]:
    """
    Parse RFantibody-style HLT REMARK labels from a PDB and return actual
    per-structure loop lengths.

    These values are design-specific. They should not be substituted with the
    job-level configured loop spans, which only describe the intended search
    space and can differ across RFantibody outputs.
    """
    if not structure_path or not structure_path.exists() or structure_path.suffix.lower() != ".pdb":
        return {}

    counts: Dict[str, int] = {}
    try:
        with open(structure_path, "r") as handle:
            for line in handle:
                if not line.startswith("REMARK PDBinfo-LABEL:"):
                    continue
                parts = line.split()
                if len(parts) < 4:
                    continue
                loop_id = parts[3].upper()
                if loop_id in {"H1", "H2", "H3", "L1", "L2", "L3"}:
                    counts[loop_id] = counts.get(loop_id, 0) + 1
    except Exception as e:
        print(f"[Ingester] Failed to parse HLT CDR labels from {structure_path}: {e}")
        return {}

    return counts


def _extract_design_cdr_lengths(design: Optional[Design]) -> Dict[str, int]:
    if design is None:
        return {}
    return {
        "H1": getattr(design, "cdr_h1_length", None),
        "H2": getattr(design, "cdr_h2_length", None),
        "H3": getattr(design, "cdr_h3_length", None),
        "L1": getattr(design, "cdr_l1_length", None),
        "L2": getattr(design, "cdr_l2_length", None),
        "L3": getattr(design, "cdr_l3_length", None),
    }


def _coalesce_cdr_lengths(*sources: Optional[Dict[str, Any]]) -> Dict[str, int]:
    merged: Dict[str, int] = {}
    for loop_id in ("H1", "H2", "H3", "L1", "L2", "L3"):
        for source in sources:
            if not source:
                continue
            value = source.get(loop_id)
            if value in (None, "", 0):
                continue
            try:
                merged[loop_id] = int(value)
                break
            except (TypeError, ValueError):
                continue
    return merged


def _parse_source_cdr_lengths(source_pdb_path: Optional[str]) -> Dict[str, int]:
    raw_path = str(source_pdb_path or "").strip()
    if not raw_path:
        return {}
    try:
        return _parse_hlt_cdr_lengths(Path(raw_path).expanduser())
    except Exception:
        return {}


def _parse_ppiflow_sample_index(name: Optional[str]) -> Optional[int]:
    if not name:
        return None
    match = re.search(r"_ppiflow(?:_seq_\d+)?_sample(\d+)$", str(name), re.IGNORECASE)
    if not match:
        return None
    try:
        return int(match.group(1))
    except (TypeError, ValueError):
        return None


def _ppiflow_design_prefix(name: Optional[str]) -> str:
    raw_name = str(name or "").strip()
    if not raw_name:
        return raw_name
    match = re.match(r"^(.*)_ppiflow(?:_seq_\d+)?_sample\d+$", raw_name, re.IGNORECASE)
    return match.group(1) if match else raw_name


def _is_final_ppiflow_structure_path(path: Path) -> bool:
    name = path.name.lower()
    return (
        path.is_file()
        and path.suffix.lower() in {".pdb", ".cif", ".mmcif"}
        and "_ppiflow" in name
        and not name.endswith("_enriched_complex.pdb")
    )


def _is_esmfold2_job(job: Optional[Job]) -> bool:
    if not job:
        return False
    params = _parse_job_params(job.params)
    model_id = str(job.model_id or "").strip().lower()
    mode = str(job.mode or "").strip().lower()
    rfd_mode = str(params.get("rfd_mode") or "").strip().lower()
    launch_variant = str(params.get("structure_launch_variant") or "").strip().lower()
    template_model_id = str(params.get("template_model_id") or "").strip().lower()
    tokens = {model_id, mode, rfd_mode, launch_variant, template_model_id}
    return any("esmfold2" in token for token in tokens)


def _load_json_any(path: Optional[Path]) -> Any:
    if not path or not path.exists():
        return None
    try:
        return json.loads(path.read_text())
    except Exception:
        return None


def _normalize_confidence_percent(value: Any) -> Optional[float]:
    numeric = safe_float(value)
    if numeric is None:
        return None
    if 0 <= numeric <= 1:
        return numeric * 100.0
    return numeric


def _resolve_existing_child_path(root: Path, raw_path: Any) -> Optional[Path]:
    text = str(raw_path or "").strip()
    if not text:
        return None
    candidate = Path(text).expanduser()
    if not candidate.is_absolute():
        candidate = root / candidate
    return candidate if candidate.exists() else None


def _esmfold2_sample_entries(final_root: Path, manifest_payload: Any) -> List[Dict[str, Any]]:
    if isinstance(manifest_payload, dict) and isinstance(manifest_payload.get("samples"), list):
        return [entry for entry in manifest_payload["samples"] if isinstance(entry, dict)]

    entries: List[Dict[str, Any]] = []
    for metrics_path in sorted(final_root.glob("*.metrics.json")):
        metrics = _load_json_payload(metrics_path) or {}
        sample_id = str(metrics.get("sample_id") or metrics_path.name.removesuffix(".metrics.json")).strip()
        entry = {"sample_id": sample_id, "metrics": metrics_path.name}
        if metrics.get("cif"):
            entry["cif"] = metrics["cif"]
        elif (final_root / f"{sample_id}.cif").exists():
            entry["cif"] = f"{sample_id}.cif"
        elif (final_root / f"{sample_id}.mmcif").exists():
            entry["cif"] = f"{sample_id}.mmcif"
        elif (final_root / f"{sample_id}.pdb").exists():
            entry["cif"] = f"{sample_id}.pdb"
        entries.append(entry)
    return entries


def _filtered_esmfold2_record(payload: Dict[str, Any], *, manifest_path: Path, metrics_path: Optional[Path], structure_path: Path) -> Dict[str, Any]:
    record_keys = {
        "sample_id",
        "sequence_name",
        "sequence_length",
        "total_polymer_residues",
        "component_count",
        "components",
        "model_variant",
        "model_id_or_path",
        "local_files_only",
        "num_loops",
        "num_sampling_steps",
        "num_diffusion_samples",
        "seed",
        "device",
        "plddt_mean",
        "ptm",
        "iptm",
        "cif",
    }
    record = {key: payload[key] for key in record_keys if key in payload}
    record.update(
        {
            "schema": "esmfold2.result.v1",
            "workflow": "esmfold2",
            "manifest_json": str(manifest_path),
            "metrics_json": str(metrics_path) if metrics_path else None,
            "structure_path": str(structure_path),
        }
    )
    return record


async def ingest_esmfold2_results(
    job_id: str,
    output_path: Path,
    session: AsyncSession,
    current_job: Optional[Job] = None,
    *,
    commit: bool = True,
    remove_stage_reviews: bool = False,
) -> int:
    from services.core_protein_result_contract import (
        CandidateIntegrityError, prepare_esmfold2_publication, revalidate_prepared_publication,
    )
    from services.core_protein_scientific_contract import revision_for_job

    # Authority comes from the persisted job, not current_job or a file marker.
    with session.no_autoflush:
        persisted_job = await session.get(Job, job_id)
    strict = revision_for_job(persisted_job) == 1
    from services.esmfold2_scientific_consumer import _resolve_esmfold2_final_root
    final_root = _resolve_esmfold2_final_root(output_path, persisted_job if strict else None)
    if final_root is None:
        if strict:
            raise CandidateIntegrityError("missing_candidate_declaration", "ESMFold2 producer manifest is missing")
        return 0

    manifest_path = final_root / "manifest.json"
    manifest_payload = {} if strict else _load_json_any(manifest_path)
    if not isinstance(manifest_payload, dict):
        manifest_payload = {}

    with session.no_autoflush:
        existing_designs = (
            await session.execute(
                select(Design).where(
                    Design.job_id == job_id,
                    Design.source_stage.is_(None),
                )
            )
        ).scalars().all()
    existing_by_name = {design.name: design for design in existing_designs}
    prepared = {}
    receipt = None
    if strict:
        prepared, receipt = prepare_esmfold2_publication(persisted_job, final_root, existing_designs)
        revalidate_prepared_publication(final_root, receipt, prepared=prepared)
        if existing_designs:
            return 0

    # The dispatcher delegates review cleanup here so every strict candidate is
    # validated once, before any DELETE, autoflush, or publication mutation.
    if remove_stage_reviews:
        from metric_models import delete_design_metrics_for_design_ids
        _review_ids = [
            str(r) for r in (await session.execute(
                select(Design.id).where(Design.job_id == job_id, Design.source_stage.is_not(None))
            )).scalars().all() if r
        ]
        if _review_ids:
            await delete_design_metrics_for_design_ids(session, _review_ids)
        await session.execute(delete(Design).where(Design.job_id == job_id, Design.source_stage.is_not(None)))

    job_context = _job_stage_context(current_job)
    created = 0
    seen_names: set[str] = set()
    entries = ([{'sample_id': candidate} for candidate in prepared] if strict
               else _esmfold2_sample_entries(final_root, manifest_payload))
    for entry in entries:
        sample_id = str(entry.get("sample_id") or entry.get("id") or entry.get("name") or "").strip()
        if strict:
            sample_id = entry['sample_id']
            manifest_path = prepared[sample_id]["manifest_path"]
            combined_payload = prepared[sample_id]["payload"]
            metrics_path = Path(prepared[sample_id]["artifacts"]["metrics"]["path"])
            structure_path = Path(prepared[sample_id]["artifacts"]["structure"]["path"])
        else:
            metrics_path = _resolve_existing_child_path(final_root, entry.get("metrics"))
            metrics_payload = _load_json_payload(metrics_path) if metrics_path else None
            combined_payload: Dict[str, Any] = {**manifest_payload, **entry}
            if isinstance(metrics_payload, dict):
                combined_payload.update(metrics_payload)
            if not sample_id:
                sample_id = str(combined_payload.get("sample_id") or "").strip()
            structure_path = (
                _resolve_existing_child_path(final_root, combined_payload.get("cif"))
                or _resolve_existing_child_path(final_root, combined_payload.get("pdb"))
                or _resolve_existing_child_path(final_root, combined_payload.get("structure_path"))
                or (final_root / f"{sample_id}.cif" if sample_id and (final_root / f"{sample_id}.cif").exists() else None)
                or (final_root / f"{sample_id}.mmcif" if sample_id and (final_root / f"{sample_id}.mmcif").exists() else None)
                or (final_root / f"{sample_id}.pdb" if sample_id and (final_root / f"{sample_id}.pdb").exists() else None)
            )
        if structure_path is None:
            print(f"[Ingester] No ESMFold2 structure found for sample {sample_id or '<unknown>'}")
            continue

        design_name = sample_id or structure_path.stem
        if design_name in seen_names:
            continue
        seen_names.add(design_name)

        structure_plddt, residue_plddt = (prepared[sample_id]["structure_confidence"] if strict
                                          else await asyncio.to_thread(extract_plddt_from_pdb, structure_path))
        native_scalars = {}
        if strict:
            native_scalars = {m['metric_key']: m['value'] for m in prepared[sample_id]['block']['metrics']}
            plddt_overall = native_scalars['plddt'] * 100 if native_scalars['plddt'] is not None else None
        else:
            plddt_candidates = [
                _normalize_confidence_percent(combined_payload.get("plddt_mean")),
                _normalize_confidence_percent(combined_payload.get("mean_plddt")),
                _normalize_confidence_percent(combined_payload.get("plddt")),
                _normalize_confidence_percent(structure_plddt),
            ]
            plddt_overall = next((value for value in plddt_candidates if value is not None), None)
        esmfold2_record = _filtered_esmfold2_record(
            combined_payload,
            manifest_path=manifest_path,
            metrics_path=metrics_path,
            structure_path=structure_path,
        )
        # Historical artifacts may retain the retired standalone workflow ID.
        # Canonicalize capability provenance without mutating source files.
        esmfold2_record["workflow"] = "esmfold2"
        esmfold2_record["engine"] = "esmfold2"
        confidence_metrics = {
            "esmfold2": esmfold2_record,
            "esmfold2_components": combined_payload.get("components"),
        }
        if strict:
            confidence_metrics.update(core_protein_scientific_contract=1,
                                      core_protein_candidate_artifacts=prepared[sample_id]["artifacts"],
                                      core_protein_scientific=prepared[sample_id]["block"])
            if receipt.get("execution_settings"):
                confidence_metrics["core_protein_execution_settings"] = receipt["execution_settings"]
        model_variant = str(combined_payload.get("model_variant") or manifest_payload.get("model_variant") or "").strip() or None
        model_id_or_path = str(combined_payload.get("model_id_or_path") or manifest_payload.get("model_id_or_path") or "").strip() or None
        provenance = {
            **job_context.get("provenance", {}),
            "artifact_group": "esmfold2",
            "stage_family": "esmfold2",
            "stage_mode": job_context.get("stage_mode") or "predict",
            "model_variant": model_variant,
            "model_id_or_path": model_id_or_path,
            "local_files_only": combined_payload.get("local_files_only", manifest_payload.get("local_files_only")),
            "sample_id": design_name,
            "structure_path": str(structure_path),
            "manifest_json": str(manifest_path),
            "metrics_json": str(metrics_path) if metrics_path else None,
            "esmfold2": esmfold2_record,
        }

        design_fields = {
            "producer_model_id": "esmfold2",
            "pdb_path": str(structure_path) if strict else _portable_design_path(structure_path),
            "json_path": (
                (str(metrics_path) if metrics_path else (str(manifest_path) if manifest_path.exists() else None))
                if strict
                else (_portable_design_path(metrics_path) if metrics_path else (_portable_design_path(manifest_path) if manifest_path.exists() else None))
            ),
            "stage_family": "esmfold2",
            "stage_mode": job_context.get("stage_mode") or "predict",
            "artifact_group": "esmfold2",
            "artifact_class": "structure_prediction",
            "review_profile_id": job_context.get("review_profile_id"),
            "review_contract_source": job_context.get("review_contract_source"),
            "review_role_map": job_context.get("review_role_map"),
            "provenance": provenance,
            "confidence_metrics": confidence_metrics,
            "plddt_overall": plddt_overall,
            "residue_plddt": residue_plddt,
            "ptm": native_scalars["ptm"] if strict else safe_float(combined_payload.get("ptm")),
            "iptm": native_scalars["iptm"] if strict else safe_float(combined_payload.get("iptm")),
            "mpnn_score": None,
            "fampnn_psce": None,
        }
        existing_design = existing_by_name.get(design_name)
        if existing_design is not None:
            for field_name, field_value in design_fields.items():
                setattr(existing_design, field_name, field_value)
            flag_modified(existing_design, "provenance")
            flag_modified(existing_design, "confidence_metrics")
        else:
            design = Design(
                id=str(uuid.uuid4()),
                job_id=job_id,
                name=design_name,
                **design_fields,
                is_favorite=False,
                created_at=datetime.utcnow(),
            )
            session.add(design)
        created += 1

    if strict:
        persisted_job.provenance = {**(persisted_job.provenance or {}),
                                    "core_protein_candidate_publication": receipt}
        if receipt.get("execution_settings"):
            persisted_job.provenance = {**persisted_job.provenance,
                "core_protein_execution_settings": receipt["execution_settings"]}
    if created > 0 and commit:
        await _finalize_ingested_designs(session, job_id, job=persisted_job, output_path=output_path)
        await session.commit()
        print(f"[Ingester] Ingested {created} ESMFold2 designs for job {job_id}")
    return created


def _open_absolute_no_symlinks(path: Path, *, directory: bool | None) -> int:
    """Open an absolute path component-by-component without following symlinks."""

    absolute = Path(os.path.abspath(path))
    parts = absolute.parts[1:]
    descriptor = os.open("/", os.O_RDONLY | os.O_DIRECTORY)
    try:
        for index, part in enumerate(parts):
            is_leaf = index == len(parts) - 1
            flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0)
            if not is_leaf or directory is True:
                flags |= os.O_DIRECTORY
            next_descriptor = os.open(part, flags, dir_fd=descriptor)
            os.close(descriptor)
            descriptor = next_descriptor
        metadata = os.fstat(descriptor)
        expected = (
            stat.S_ISDIR(metadata.st_mode)
            if directory is True
            else stat.S_ISREG(metadata.st_mode)
            if directory is False
            else stat.S_ISDIR(metadata.st_mode) or stat.S_ISREG(metadata.st_mode)
        )
        if not expected:
            raise OSError("stage authority path has the wrong physical type")
        return descriptor
    except Exception:
        os.close(descriptor)
        raise


def _stage_path(path: str, output_path: Path) -> Path:
    job_root = output_path.absolute()
    candidate = Path(path)
    candidate = candidate.absolute() if candidate.is_absolute() else (job_root / candidate).absolute()
    try:
        candidate.relative_to(job_root)
    except ValueError as exc:
        raise CanonicalPublicationError(
            "canonical terminal stage output escapes the exact job root"
        ) from exc
    descriptor = -1
    try:
        descriptor = _open_absolute_no_symlinks(candidate, directory=None)
    except OSError as exc:
        raise CanonicalPublicationError(
            "canonical terminal stage output is missing, unsafe, or traverses a symlink"
        ) from exc
    finally:
        if descriptor >= 0:
            os.close(descriptor)
    return candidate


_PROTEIN_DESIGN_INTEGER_PROJECTIONS: tuple[tuple[str, tuple[str, ...]], ...] = (
    ("num_helices", ("pr_helices",)),
    ("num_strands", ("pr_strands",)),
)
_PROTEIN_DESIGN_FLOAT_PROJECTIONS: tuple[
    tuple[str, tuple[str, ...], bool], ...
] = (
    ("rog", ("pr_RoG",), False),
    ("rfd_rog", ("rfd_RoG",), False),
    ("mpnn_score", ("seq_mpnn_score",), True),
    ("fampnn_psce", ("seq_fampnn_psce",), False),
    ("plddt_overall", ("pr_plddt", "plddt"), False),
    ("plddt_binder", ("pr_plddt_binder",), False),
    ("plddt_target", ("pr_plddt_target",), False),
    ("pae_interaction", ("pr_pae_interaction",), False),
    ("pae_overall", ("pr_pae", "pae"), False),
    ("rmsd_overall", ("pr_rmsd",), False),
    ("rmsd_binder", ("pr_rmsd_binder",), False),
    ("conf_score", ("conf_score",), False),
    ("ptm", ("ptm",), False),
)
_CANONICAL_NONNEGATIVE_INTEGER = re.compile(r"(?:0|[1-9][0-9]*)\Z")
_CANONICAL_FINITE_NUMBER = re.compile(
    r"-?(?:0|[1-9][0-9]*)(?:\.[0-9]+)?(?:[eE][+-]?[0-9]+)?\Z"
)
_AUTHORITATIVE_CSV_HEADER = re.compile(r"[A-Za-z_][A-Za-z0-9_]*\Z")
_SQLITE_INTEGER_MAX = (1 << 63) - 1


def _protein_design_numeric_error(
    candidate_id: str,
    field: str,
    detail: str,
) -> CanonicalPublicationError:
    return CanonicalPublicationError(
        f"canonical protein_design metadata candidate {candidate_id!r} "
        f"field {field!r} {detail}"
    )


def _strict_optional_count(value: Any, *, candidate_id: str, field: str) -> int | None:
    if value in (None, ""):
        return None
    if (
        isinstance(value, bool)
        or not isinstance(value, str)
        or _CANONICAL_NONNEGATIVE_INTEGER.fullmatch(value) is None
    ):
        raise _protein_design_numeric_error(
            candidate_id,
            field,
            "must be a canonical nonnegative integer",
        )
    parsed = int(value)
    if parsed > _SQLITE_INTEGER_MAX:
        raise _protein_design_numeric_error(
            candidate_id,
            field,
            "overflows the persisted integer domain",
        )
    return parsed


def _strict_optional_float(
    value: Any,
    *,
    candidate_id: str,
    field: str,
    allow_negative: bool,
) -> float | None:
    if value in (None, ""):
        return None
    if (
        isinstance(value, bool)
        or not isinstance(value, str)
        or _CANONICAL_FINITE_NUMBER.fullmatch(value) is None
    ):
        raise _protein_design_numeric_error(
            candidate_id,
            field,
            "must be a canonical finite number",
        )
    parsed = float(value)
    if not math.isfinite(parsed):
        raise _protein_design_numeric_error(
            candidate_id,
            field,
            "must be finite and within the persisted float domain",
        )
    if not allow_negative and parsed < 0:
        raise _protein_design_numeric_error(
            candidate_id,
            field,
            "must be nonnegative",
        )
    return parsed


def _typed_protein_design_metadata_row(
    row: dict[str, Any],
    *,
    candidate_id: str,
) -> dict[str, Any]:
    typed = dict(row)
    for _design_field, csv_fields in _PROTEIN_DESIGN_INTEGER_PROJECTIONS:
        for field in csv_fields:
            if field in typed:
                typed[field] = _strict_optional_count(
                    typed[field], candidate_id=candidate_id, field=field
                )
    for _design_field, csv_fields, allow_negative in _PROTEIN_DESIGN_FLOAT_PROJECTIONS:
        for field in csv_fields:
            if field in typed:
                typed[field] = _strict_optional_float(
                    typed[field],
                    candidate_id=candidate_id,
                    field=field,
                    allow_negative=allow_negative,
                )
    if "producer_rank" in typed:
        typed["producer_rank"] = _strict_optional_count(
            typed["producer_rank"], candidate_id=candidate_id, field="producer_rank"
        )
    if typed.get("producer_sample") == "":
        typed["producer_sample"] = None
    try:
        canonical_json_bytes(typed)
    except (TypeError, ValueError) as exc:
        raise CanonicalPublicationError(
            f"canonical protein_design metadata candidate {candidate_id!r} "
            "is not strict JSON serializable"
        ) from exc
    return typed


def _read_strict_authoritative_csv_rows(
    csv_path: Path,
) -> tuple[tuple[str, ...], list[dict[str, str]]]:
    """Read CSV authority only after proving an exact, unambiguous ASCII header."""

    try:
        with csv_path.open("r", encoding="utf-8", newline="") as handle:
            records = list(csv.reader(handle, strict=True))
    except (OSError, UnicodeError, csv.Error) as exc:
        raise CanonicalPublicationError(
            "canonical protein_design metadata is unreadable or malformed"
        ) from exc
    if not records or not records[0]:
        raise CanonicalPublicationError(
            "canonical protein_design metadata has no header"
        )
    header = records[0]
    if any(not field for field in header):
        raise CanonicalPublicationError(
            "canonical protein_design metadata header contains an empty field"
        )
    normalized = [field.strip().casefold() for field in header]
    if len(set(normalized)) != len(normalized):
        raise CanonicalPublicationError(
            "canonical protein_design metadata header contains duplicate or whitespace-colliding fields"
        )
    if any(
        field != field.strip()
        or not field.isascii()
        or _AUTHORITATIVE_CSV_HEADER.fullmatch(field) is None
        for field in header
    ):
        raise CanonicalPublicationError(
            "canonical protein_design metadata header contains invalid, confusable, or noncanonical fields"
        )
    rows: list[dict[str, str]] = []
    for record in records[1:]:
        if len(record) != len(header):
            raise CanonicalPublicationError(
                "canonical protein_design metadata row does not match its authoritative header"
            )
        rows.append(dict(zip(header, record, strict=True)))
    return tuple(header), rows


def _prevalidate_protein_design_metadata(
    output_path: Path,
    candidate_ids: set[str],
) -> dict[str, dict[str, Any]]:
    """Read and type the complete parent metadata set before any ORM write."""

    csv_path = output_path / "results" / "all_designs.csv"
    if not csv_path.exists():
        raise CanonicalPublicationError(
            "canonical protein_design all_designs.csv is required"
        )
    fieldnames, raw_rows = _read_strict_authoritative_csv_rows(csv_path)
    if "candidate_id" not in fieldnames:
        raise CanonicalPublicationError(
            "canonical protein_design all_designs.csv header requires candidate_id authority"
        )
    rows: dict[str, dict[str, Any]] = {}
    for raw_row in raw_rows:
        row: dict[str, Any] = dict(raw_row)
        candidate_id = row["candidate_id"]
        if not candidate_id:
            raise CanonicalPublicationError(
                "canonical protein_design metadata has a missing candidate_id"
            )
        if candidate_id in rows:
            raise CanonicalPublicationError(
                f"canonical protein_design metadata candidate {candidate_id!r} "
                "has a duplicate candidate_id"
            )
        if candidate_id not in candidate_ids:
            raise CanonicalPublicationError(
                f"canonical protein_design metadata candidate {candidate_id!r} "
                "is an unmatched candidate_id"
            )
        rows[candidate_id] = _typed_protein_design_metadata_row(
            row,
            candidate_id=candidate_id,
        )
    if set(rows) != candidate_ids:
        raise CanonicalPublicationError(
            "canonical protein_design metadata candidate set is incomplete"
        )
    return rows


_PROTEIN_DESIGN_CANONICAL_IDENTITY_FIELDS = (
    "candidate_id",
    "parent_job_id",
    "parent_workflow_id",
    "producer_stage",
    "producer_candidate_key",
    "producer_method",
    "producer_output_key",
    "producer_identity_sha256",
    "producer_artifact_sha256",
    "source_format",
)
_PROTEIN_DESIGN_HASH = re.compile(r"[0-9a-f]{64}")
_PROTEIN_DESIGN_METHOD = re.compile(r"[a-z0-9][a-z0-9_-]*")


def _canonical_protein_design_claim(row: Mapping[str, Any]) -> bool:
    """Recognize workflow ownership without letting a partial row evade validation."""

    return (
        str(row.get("parent_workflow_id") or "").strip() == "protein_design"
        or str(row.get("producer_stage") or "").strip().startswith("protein_design:")
    )


def _validate_canonical_protein_design_identity(
    row: dict[str, Any], *, parent_job_id: str
) -> None:
    candidate_id = str(row.get("candidate_id") or "").strip()
    for field in _PROTEIN_DESIGN_CANONICAL_IDENTITY_FIELDS:
        value = row.get(field)
        if not isinstance(value, str) or not value.strip():
            raise CanonicalPublicationError(
                f"canonical protein_design metadata candidate {candidate_id!r} "
                f"has an incomplete {field} identity field"
            )
    if row["parent_workflow_id"] != "protein_design" or row["parent_job_id"] != parent_job_id:
        raise CanonicalPublicationError(
            f"canonical protein_design metadata candidate {candidate_id!r} "
            "does not belong to the persisted protein_design job"
        )
    if _PROTEIN_DESIGN_METHOD.fullmatch(row["producer_method"]) is None:
        raise CanonicalPublicationError(
            f"canonical protein_design metadata candidate {candidate_id!r} "
            "has an invalid producer_method"
        )
    for field in ("producer_identity_sha256", "producer_artifact_sha256"):
        if _PROTEIN_DESIGN_HASH.fullmatch(row[field]) is None:
            raise CanonicalPublicationError(
                f"canonical protein_design metadata candidate {candidate_id!r} "
                f"has an invalid {field}"
            )
    if (row["source_format"] not in {"pdb", "mmcif"}
            or Path(row["producer_output_key"]).suffix.lower() not in (
                {".pdb"} if row["source_format"] == "pdb" else {".cif", ".mmcif"}
            )):
        raise CanonicalPublicationError(
            f"canonical protein_design metadata candidate {candidate_id!r} "
            "has an invalid source_format"
        )
    for field in ("producer_candidate_key", "producer_output_key"):
        value = row[field]
        path = Path(value)
        if (
            "\\" in value
            or path.is_absolute()
            or any(part in {"", ".", ".."} for part in path.parts)
        ):
            raise CanonicalPublicationError(
                f"canonical protein_design metadata candidate {candidate_id!r} "
                f"has an unsafe {field}"
            )
    expected = deterministic_candidate_id(
        parent_job_id=parent_job_id,
        parent_workflow_id="protein_design",
        producer_stage=row["producer_stage"],
        producer_candidate_key=row["producer_candidate_key"],
    )
    if candidate_id != expected:
        raise CanonicalPublicationError(
            "canonical protein_design metadata candidate_id is not deterministic"
        )


def _prevalidate_published_protein_design_metadata(
    output_path: Path, *, parent_job_id: str
) -> tuple[dict[str, dict[str, Any]], dict[str, str]] | None:
    """Preflight canonical primary CSVs, without imposing that schema on legacy CSVs."""

    csv_path = output_path / "results" / "all_designs.csv"
    with csv_path.open("r", encoding="utf-8", newline="") as handle:
        reader = csv.reader(handle)
        header = next(reader, [])
        # Normalize only for detecting a claim. The strict reader below rejects
        # ambiguous/noncanonical headers before trusting any authority.
        normalized_header = [field.strip().casefold() for field in header]
        if not any(
            _canonical_protein_design_claim({field: value})
            for row in reader for field, value in zip(normalized_header, row)
        ):
            return None
    _fieldnames, raw_rows = _read_strict_authoritative_csv_rows(csv_path)
    claims = [_canonical_protein_design_claim(row) for row in raw_rows]
    if not raw_rows or not all(claims):
        raise CanonicalPublicationError(
            "canonical protein_design metadata cannot mix canonical and historical rows"
        )
    candidate_ids = {
        str(row.get("candidate_id") or "").strip() for row in raw_rows
    }
    if "" in candidate_ids or len(candidate_ids) != len(raw_rows):
        raise CanonicalPublicationError(
            "canonical protein_design metadata candidate set is incomplete or duplicated"
        )
    typed_rows = _prevalidate_protein_design_metadata(output_path, candidate_ids)
    physical_paths: dict[str, str] = {}
    for candidate_id, row in typed_rows.items():
        _validate_canonical_protein_design_identity(row, parent_job_id=parent_job_id)
        physical_paths[candidate_id] = find_pdb_path(
            output_path,
            str(row.get("description") or ""),
            producer_output_key=row["producer_output_key"],
            producer_artifact_sha256=row["producer_artifact_sha256"],
        )
    return typed_rows, physical_paths


def _first_present_metadata_value(
    row: Mapping[str, Any], fields: tuple[str, ...]
) -> Any:
    for field in fields:
        value = row.get(field)
        if value is not None:
            return value
    return None


def _protein_design_projection_values(
    design: Design,
    row: Mapping[str, Any],
) -> dict[str, Any]:
    description = row.get("description", "")
    values: dict[str, Any] = {
        "name": description if description != "" else design.name,
        "producer_model_id": row.get("producer_method"),
        "backbone_id": (
            parse_backbone_id(description)
            if isinstance(description, str) and description != ""
            else design.backbone_id
        ),
    }
    for design_field, csv_fields in _PROTEIN_DESIGN_INTEGER_PROJECTIONS:
        values[design_field] = _first_present_metadata_value(row, csv_fields)
    for design_field, csv_fields, _allow_negative in _PROTEIN_DESIGN_FLOAT_PROJECTIONS:
        values[design_field] = _first_present_metadata_value(row, csv_fields)
    return values


def _strict_canonical_json_equal(left: Any, right: Any) -> bool:
    """Compare JSON authority by canonical bytes, preserving signed-zero identity."""

    try:
        return canonical_json_bytes(left) == canonical_json_bytes(right)
    except (TypeError, ValueError):
        return False


def _enrich_protein_design_from_metadata(
    design: Design, row: dict[str, Any]
) -> None:
    """Apply prevalidated typed protein-design metrics to one Design."""

    values = _protein_design_projection_values(design, row)
    for field, value in values.items():
        setattr(design, field, value)
    provenance = dict(design.provenance or {})
    provenance["all_designs_metadata"] = dict(row)
    design.provenance = provenance


def _assert_protein_design_metadata_replay(
    design: Design,
    row: dict[str, Any],
) -> None:
    """Require the persisted ordinary projection to equal its immutable snapshot."""

    expected = _protein_design_projection_values(design, row)
    observed = {field: getattr(design, field) for field in expected}
    provenance = design.provenance if isinstance(design.provenance, dict) else {}
    if observed != expected or not _strict_canonical_json_equal(
        provenance.get("all_designs_metadata"), row
    ):
        raise CanonicalPublicationError(
            "canonical protein_design metadata replay contradicts persisted Design fields"
        )


async def _validate_protein_design_primary_rows(
    session: AsyncSession,
    job_id: str,
    metadata: Mapping[str, dict[str, Any]],
    physical_paths: Mapping[str, str],
) -> None:
    rows = list((await session.execute(select(Design).where(
        Design.job_id == job_id, Design.source_stage.is_(None),
    ))).scalars())
    if {str(row.id) for row in rows} != set(metadata):
        raise CanonicalPublicationError("canonical primary Design candidate set conflicts with publication")
    for row in rows:
        expected_pdb_path = physical_paths[str(row.id)]
        row_resolved = _resolve_design_path(row.pdb_path)
        expected_resolved = _resolve_design_path(expected_pdb_path)
        if (
            row.pdb_path != expected_pdb_path
            and (row_resolved is None or expected_resolved is None or row_resolved.resolve() != expected_resolved.resolve())
        ):
            raise CanonicalPublicationError("canonical primary Design source path conflicts with publication")
        _assert_protein_design_metadata_replay(row, metadata[str(row.id)])
    session.info.setdefault("protein_design_primary_prevalidated", set()).add(job_id)


def _canonical_protein_design_row_id(
    row: Mapping[str, Any], *, parent_job_id: str
) -> Optional[str]:
    """Return a validated workflow-owned Design ID, when the row declares one."""
    if str(row.get("parent_workflow_id") or "").strip() != "protein_design":
        return None

    fields = {
        "candidate_id": str(row.get("candidate_id") or "").strip(),
        "parent_job_id": str(row.get("parent_job_id") or "").strip(),
        "producer_stage": str(row.get("producer_stage") or "").strip(),
        "producer_candidate_key": str(row.get("producer_candidate_key") or "").strip(),
    }
    if any(not value for value in fields.values()):
        raise CanonicalPublicationError(
            "protein_design metadata declares canonical ownership without complete identity fields"
        )
    if fields["parent_job_id"] != parent_job_id:
        raise CanonicalPublicationError(
            "protein_design metadata parent_job_id does not match the persisted job"
        )
    expected = deterministic_candidate_id(
        parent_job_id=parent_job_id,
        parent_workflow_id="protein_design",
        producer_stage=fields["producer_stage"],
        producer_candidate_key=fields["producer_candidate_key"],
    )
    if fields["candidate_id"] != expected:
        raise CanonicalPublicationError(
            "protein_design metadata candidate_id is not deterministic"
        )
    return expected


async def _persist_cm_bundle_atomically(
    session: AsyncSession,
    cm_request: Any,
    *,
    bundle: Mapping[str, Any],
    result_root: Path,
    commit: bool,
) -> None:
    """Keep canonical CM records in one transaction."""
    from .conformational_mapping.persistence import ingest_result_bundle as ingest_cm_result_bundle

    try:
        await ingest_cm_result_bundle(
            session, cm_request, bundle=bundle, result_root=result_root
        )
        if commit:
            await session.commit()
    except Exception:
        await session.rollback()
        raise


async def _ingest_protenix_primary_publications(
    job: Job, output_root: Path, session: AsyncSession,
) -> None:
    """Bind existing native Designs to exact published producer keys and bytes."""
    from .core_protein_result_contract import _artifact, validate_candidate_accounting

    def artifact(raw: str) -> tuple[dict[str, Any], bytes]:
        return _artifact(output_root, os.fspath(_stage_path(raw, output_root)))

    publications = sorted((output_root / "run/protenix/producer").glob("*/publication.json"))
    if not publications:
        return  # Historical primary imports retain their existing compatibility gate.
    rows = list((await session.execute(select(Design).where(
        Design.job_id == str(job.id), Design.source_stage.is_(None),
    ))).scalars())
    rows_by_path: dict[Path, list[Design]] = {}
    for row in rows:
        if row.pdb_path:
            resolved_row_path = _resolve_design_path(row.pdb_path)
            if resolved_row_path is None or not resolved_row_path.exists():
                resolved_row_path = resolve_runtime_data_path(row.pdb_path)
                if not resolved_row_path.exists() and not os.path.isabs(str(row.pdb_path)):
                    resolved_row_path = output_root / str(row.pdb_path)
            rows_by_path.setdefault(resolved_row_path.resolve(), []).append(row)
    prepared: dict[str, tuple[Design, dict[str, Any], dict[str, Any]]] = {}
    inventory = []
    seen_keys: set[str] = set()
    for publication_path in publications:
        publication_artifact, raw = artifact(str(publication_path))
        publication = json.loads(raw)
        if (publication.get("schema_name") != "structure_producer_publication"
                or publication.get("schema_version") != 1):
            raise RuntimeError("Protenix native publication schema is invalid")
        descriptor = publication["producer_manifest"]
        manifest_artifact, manifest_raw = artifact(descriptor["relative_path"])
        if manifest_artifact["sha256"] != descriptor["sha256"]:
            raise RuntimeError("Protenix original producer manifest hash mismatch")
        manifest = json.loads(manifest_raw)
        if (manifest.get("schema_name") not in {"structure_producer_candidates", "sequence_structure_producer_candidates"}
                or manifest.get("schema_version") != 1 or not isinstance(manifest.get("candidates"), list)):
            raise RuntimeError("Protenix original producer candidate schema is invalid")
        candidates = {item["producer_output_key"]: item for item in manifest["candidates"]}
        bindings = publication.get("bindings")
        if (len(candidates) != len(manifest["candidates"]) or not candidates or not isinstance(bindings, list)
                or len(bindings) != len(candidates) or {item["producer_output_key"] for item in bindings} != set(candidates)):
            raise RuntimeError("Protenix native publication candidate set is incomplete or duplicated")
        inventory.append({"publication": publication_artifact, "producer_manifest": manifest_artifact})
        for binding in bindings:
            key = binding["producer_output_key"]
            candidate = candidates[key]
            if key in seen_keys or candidate.get("producer_method") != "protenix":
                raise RuntimeError("Protenix native producer identity is foreign or duplicated")
            seen_keys.add(key)
            structure, structure_bytes = artifact(binding["published_relative_path"])
            if (structure["sha256"] != binding["sha256"] or len(structure_bytes) != binding["size_bytes"]
                    or structure["sha256"] != candidate["producer_artifact_sha256"]
                    or binding["source_format"] != candidate["source_format"]):
                raise RuntimeError("Protenix native structure identity differs from original producer")
            matches = rows_by_path.get(Path(structure["path"]).resolve(), [])
            if len(matches) != 1:
                raise RuntimeError("Protenix publication must match exactly one primary Design path")
            design = matches[0]
            if design.name in prepared:
                raise RuntimeError("Protenix primary Design identity is duplicated")
            metrics_resolved = _resolve_design_path(design.json_path)
            metrics, _ = artifact(str(metrics_resolved) if metrics_resolved is not None else design.json_path)
            artifacts = {"structure": structure, "metrics": metrics}
            provenance = design.provenance if isinstance(design.provenance, dict) else {}
            prior = provenance.get("native_producer")
            if prior is not None and not _strict_canonical_json_equal(prior, candidate):
                raise RuntimeError("Protenix immutable native producer replay conflicts")
            confidence = design.confidence_metrics if isinstance(design.confidence_metrics, dict) else {}
            prior_artifacts = confidence.get("core_protein_candidate_artifacts")
            if prior_artifacts is not None and not _strict_canonical_json_equal(prior_artifacts, artifacts):
                raise RuntimeError("Protenix immutable native artifact replay conflicts")
            prepared[design.name] = (design, candidate, artifacts)
    summary = validate_candidate_accounting(
        stage_id="protenix", requested_count=None, generated_ids=list(prepared),
        dispositions=[{"candidate_id": name, "disposition": "selected"} for name in prepared],
        expected_publication_ids=list(prepared), persisted_ids=[row.name for row in rows],
    )
    prior_inventory = (job.provenance or {}).get("protenix_primary_publication")
    if prior_inventory is not None and not _strict_canonical_json_equal(prior_inventory, inventory):
        raise RuntimeError("Protenix native publication inventory replay conflicts")
    for design, candidate, artifacts in prepared.values():
        design.producer_model_id = candidate["producer_method"]
        design.provenance = {**(design.provenance or {}), "native_producer": candidate}
        design.confidence_metrics = {**(design.confidence_metrics or {}), "core_protein_candidate_artifacts": artifacts}
    job.provenance = {**(job.provenance or {}), "protenix_primary_publication": inventory,
                      "core_protein_candidate_publication": {
                          "summary": summary, "manifest": inventory[0]["publication"],
                          "candidates": {name: value[2] for name, value in prepared.items()},
                      }}


_OPENDDE_V2_CHECKPOINTS = frozenset({"opendde_v2", "opendde_v2_co"})
_OPENDDE_WEIGHTS_LICENSE = "OpenDDE-v2 Community License"


def _validate_opendde_run_manifest(manifest_path: Path) -> dict[str, Any]:
    raw = json.loads(manifest_path.read_text(encoding="utf-8"))
    if not isinstance(raw, dict):
        raise RuntimeError("OpenDDE run manifest is not a JSON object")
    if raw.get("schema_name") != "opendde_run_manifest" or raw.get("schema_version") != 1:
        raise RuntimeError("OpenDDE run manifest schema is invalid")
    if raw.get("v2_only") is not True or raw.get("model_version") != "opendde_v2":
        raise RuntimeError("OpenDDE v1 run manifest rejected; v2-only policy enforced")
    checkpoint = raw.get("checkpoint_name")
    if checkpoint not in _OPENDDE_V2_CHECKPOINTS:
        raise RuntimeError(f"OpenDDE v1 or invalid checkpoint rejected: {checkpoint!r}")
    if raw.get("weights_license") != _OPENDDE_WEIGHTS_LICENSE:
        raise RuntimeError("OpenDDE run manifest weights_license mismatch")
    if raw.get("use_template") is not False or raw.get("use_rna_msa") is not False:
        raise RuntimeError("OpenDDE run manifest violates --use_template false / --use_rna_msa false policy")
    return {
        "model_version": "opendde_v2",
        "v2_only": True,
        "checkpoint_name": checkpoint,
        "checkpoint_filename": raw.get("checkpoint_filename"),
        "weights_license": raw.get("weights_license"),
        "code_license": raw.get("code_license"),
        "cp_size": raw.get("cp_size"),
        "dtype": raw.get("dtype"),
        "use_msa": raw.get("use_msa"),
        "use_template": False,
        "use_rna_msa": False,
        "use_tfg_guidance": raw.get("use_tfg_guidance"),
        "kernel_mode": raw.get("kernel_mode"),
        "low_memory": raw.get("low_memory"),
        "numeric_mode": raw.get("numeric_mode"),
    }


def _discover_opendde_run_manifests(output_root: Path) -> dict[str, Any]:
    producer_paths = sorted(
        p for p in (output_root / "run" / "opendde" / "producer").glob("*/opendde_run_manifest.json")
        if p.is_file()
    )
    task_paths = sorted(
        p for p in (output_root / "run" / "opendde" / "tasks").glob("*/opendde_run_manifest.json")
        if p.is_file()
    ) + sorted(
        p for p in (output_root / "run" / "opendde_complex" / "tasks").glob("*/opendde_run_manifest.json")
        if p.is_file()
    )
    co_paths = [
        p for p in (
            output_root / "collected" / "protein_cad_native" / "opendde_run_manifest.json",
            output_root / "collected" / "protein_cad_native" / "original" / "opendde_run_manifest.json",
        )
        if p.is_file()
    ]
    legacy_paths = [
        p for p in (
            output_root / "run" / "opendde" / "opendde_run_manifest.json",
            output_root / "run" / "opendde_complex" / "opendde_run_manifest.json",
            output_root / "run" / "opendde" / "original" / "opendde_run_manifest.json",
            output_root / "run" / "opendde_complex" / "original" / "opendde_run_manifest.json",
        )
        if p.is_file()
    ]

    # Validate every discovered OpenDDE run manifest so no v1 or invalid manifest can slip through.
    validated: dict[Path, tuple[dict[str, Any], Path]] = {}
    for path in (*producer_paths, *task_paths, *co_paths, *legacy_paths):
        resolved = path.resolve()
        if resolved not in validated:
            validated[resolved] = (_validate_opendde_run_manifest(path), path)

    by_digest: dict[str, tuple[dict[str, Any], Path]] = {
        p.parent.name: validated[p.resolve()] for p in producer_paths
    }
    by_task: dict[str, tuple[dict[str, Any], Path]] = {}
    for p in task_paths:
        by_task.setdefault(p.parent.name, validated[p.resolve()])

    if producer_paths:
        primary_records = [validated[p.resolve()] for p in producer_paths]
    elif task_paths:
        primary_records = [validated[p.resolve()] for p in task_paths]
    elif co_paths:
        primary_records = [validated[co_paths[0].resolve()]]
    elif legacy_paths:
        primary_records = [validated[legacy_paths[0].resolve()]]
    else:
        primary_records = []

    return {
        "by_digest": by_digest,
        "by_task": by_task,
        "primary_records": primary_records,
    }


def _load_opendde_run_manifest(output_root: Path) -> tuple[Optional[dict[str, Any]], Optional[Path]]:
    discovered = _discover_opendde_run_manifests(output_root)
    records = discovered["primary_records"]
    if not records:
        return None, None
    return records[0]


def _match_opendde_task_manifest(
    publication_path: Path,
    candidate: dict[str, Any],
    design: Design,
    discovered: dict[str, Any],
) -> Optional[tuple[dict[str, Any], Path]]:
    import re

    by_digest: dict[str, tuple[dict[str, Any], Path]] = discovered["by_digest"]
    pub_digest = publication_path.parent.name
    if pub_digest in by_digest:
        return by_digest[pub_digest]

    by_task: dict[str, tuple[dict[str, Any], Path]] = discovered["by_task"]
    if by_task:
        raw_tokens: list[str] = []
        for field in ("producer_sample", "producer_artifact_key", "producer_submission_name"):
            val = candidate.get(field)
            if isinstance(val, str) and val.strip():
                raw_tokens.append(val.strip())
        out_key = candidate.get("producer_output_key")
        if isinstance(out_key, str) and "/" in out_key:
            first_seg = out_key.split("/", 1)[0].strip()
            if first_seg:
                raw_tokens.append(first_seg)
        if design.name:
            raw_tokens.append(design.name)
            if design.name.startswith("opendde_"):
                raw_tokens.append(design.name[len("opendde_"):])

        norm_tokens: list[str] = []
        for tok in raw_tokens:
            norm = re.sub(r"[^A-Za-z0-9._-]+", "_", tok)
            for variant in (tok, norm):
                if variant in by_task:
                    return by_task[variant]
            if norm not in norm_tokens:
                norm_tokens.append(norm)

        # Longest-prefix match avoids collisions between e.g. task_1 and task_10.
        for task_id in sorted(by_task, key=len, reverse=True):
            for tok in norm_tokens:
                if tok == task_id or tok.startswith(task_id + "_") or tok.startswith(task_id + "/"):
                    return by_task[task_id]

    primary_records: list[tuple[dict[str, Any], Path]] = discovered["primary_records"]
    if len(primary_records) == 1:
        return primary_records[0]
    return None


async def _ingest_opendde_primary_publications(
    job: Job, output_root: Path, session: AsyncSession,
) -> None:
    """Bind existing native OpenDDE v2 Designs to exact published producer keys and bytes."""
    from .core_protein_result_contract import _artifact, validate_candidate_accounting
    from .core_protein_execution_settings import KEY as EXEC_SETTINGS_KEY, prepare_receipt

    def artifact(raw: str) -> tuple[dict[str, Any], bytes]:
        return _artifact(output_root, os.fspath(_stage_path(raw, output_root)))

    discovered = _discover_opendde_run_manifests(output_root)
    primary_records: list[tuple[dict[str, Any], Path]] = list(discovered["primary_records"])
    receipt_cache: dict[Path, dict[str, Any]] = {}

    def receipt_for(manifest_path: Path) -> dict[str, Any]:
        resolved = manifest_path.resolve()
        if resolved not in receipt_cache:
            receipt_cache[resolved] = prepare_receipt(job, output_root, manifest_path)
        return receipt_cache[resolved]

    v2_provenance = primary_records[0][0] if primary_records else None
    exec_receipts = [receipt_for(p) for _, p in primary_records] if primary_records else None

    publications = sorted((output_root / "run/opendde/producer").glob("*/publication.json"))
    if not publications:
        if v2_provenance is not None:
            updated_prov = {**(job.provenance or {}), "opendde_v2_provenance": v2_provenance}
            if exec_receipts is not None:
                updated_prov[EXEC_SETTINGS_KEY] = exec_receipts
            job.provenance = updated_prov
        return
    rows = list((await session.execute(select(Design).where(
        Design.job_id == str(job.id), Design.source_stage.is_(None),
    ))).scalars())
    rows_by_path: dict[Path, list[Design]] = {}
    for row in rows:
        if row.pdb_path:
            resolved_row_path = _resolve_design_path(row.pdb_path)
            if resolved_row_path is None or not resolved_row_path.exists():
                resolved_row_path = resolve_runtime_data_path(row.pdb_path)
                if not resolved_row_path.exists() and not os.path.isabs(str(row.pdb_path)):
                    resolved_row_path = output_root / str(row.pdb_path)
            rows_by_path.setdefault(resolved_row_path.resolve(), []).append(row)
    prepared: dict[str, tuple[Design, dict[str, Any], dict[str, Any], Optional[tuple[dict[str, Any], Path]]]] = {}
    inventory = []
    seen_keys: set[str] = set()
    for publication_path in publications:
        publication_artifact, raw = artifact(str(publication_path))
        publication = json.loads(raw)
        if (publication.get("schema_name") != "structure_producer_publication"
                or publication.get("schema_version") != 1):
            raise RuntimeError("OpenDDE native publication schema is invalid")
        descriptor = publication["producer_manifest"]
        manifest_artifact, manifest_raw = artifact(descriptor["relative_path"])
        if manifest_artifact["sha256"] != descriptor["sha256"]:
            raise RuntimeError("OpenDDE original producer manifest hash mismatch")
        manifest = json.loads(manifest_raw)
        if (manifest.get("schema_name") not in {"structure_producer_candidates", "sequence_structure_producer_candidates"}
                or manifest.get("schema_version") != 1 or not isinstance(manifest.get("candidates"), list)):
            raise RuntimeError("OpenDDE original producer candidate schema is invalid")
        candidates = {item["producer_output_key"]: item for item in manifest["candidates"]}
        bindings = publication.get("bindings")
        if (len(candidates) != len(manifest["candidates"]) or not candidates or not isinstance(bindings, list)
                or len(bindings) != len(candidates) or {item["producer_output_key"] for item in bindings} != set(candidates)):
            raise RuntimeError("OpenDDE native publication candidate set is incomplete or duplicated")
        inventory.append({"publication": publication_artifact, "producer_manifest": manifest_artifact})
        for binding in bindings:
            key = binding["producer_output_key"]
            candidate = candidates[key]
            if key in seen_keys or candidate.get("producer_method") != "opendde":
                raise RuntimeError("OpenDDE native producer identity is foreign or duplicated")
            seen_keys.add(key)
            structure, structure_bytes = artifact(binding["published_relative_path"])
            if (structure["sha256"] != binding["sha256"] or len(structure_bytes) != binding["size_bytes"]
                    or structure["sha256"] != candidate["producer_artifact_sha256"]
                    or binding["source_format"] != candidate["source_format"]):
                raise RuntimeError("OpenDDE native structure identity differs from original producer")
            matches = rows_by_path.get(Path(structure["path"]).resolve(), [])
            if len(matches) != 1:
                raise RuntimeError("OpenDDE publication must match exactly one primary Design path")
            design = matches[0]
            if design.name in prepared:
                raise RuntimeError("OpenDDE primary Design identity is duplicated")
            metrics_resolved = _resolve_design_path(design.json_path)
            metrics, _ = artifact(str(metrics_resolved) if metrics_resolved is not None else design.json_path)
            artifacts = {"structure": structure, "metrics": metrics}
            provenance = design.provenance if isinstance(design.provenance, dict) else {}
            prior = provenance.get("native_producer")
            if prior is not None and not _strict_canonical_json_equal(prior, candidate):
                raise RuntimeError("OpenDDE immutable native producer replay conflicts")
            confidence = design.confidence_metrics if isinstance(design.confidence_metrics, dict) else {}
            prior_artifacts = confidence.get("core_protein_candidate_artifacts")
            if prior_artifacts is not None and not _strict_canonical_json_equal(prior_artifacts, artifacts):
                raise RuntimeError("OpenDDE immutable native artifact replay conflicts")
            task_record = _match_opendde_task_manifest(publication_path, candidate, design, discovered)
            prepared[design.name] = (design, candidate, artifacts, task_record)
    summary = validate_candidate_accounting(
        stage_id="opendde", requested_count=None, generated_ids=list(prepared),
        dispositions=[{"candidate_id": name, "disposition": "selected"} for name in prepared],
        expected_publication_ids=list(prepared), persisted_ids=[row.name for row in rows],
    )
    prior_inventory = (job.provenance or {}).get("opendde_primary_publication")
    if prior_inventory is not None and not _strict_canonical_json_equal(prior_inventory, inventory):
        raise RuntimeError("OpenDDE native publication inventory replay conflicts")
    job_manifest_paths: list[Path] = []
    seen_manifest_paths: set[Path] = set()
    for _, mpath in primary_records:
        resolved = mpath.resolve()
        if resolved not in seen_manifest_paths:
            seen_manifest_paths.add(resolved)
            job_manifest_paths.append(mpath)
    for design, candidate, artifacts, task_record in prepared.values():
        design.producer_model_id = candidate["producer_method"]
        design_prov = {**(design.provenance or {}), "native_producer": candidate}
        design_v2_prov = task_record[0] if task_record is not None else v2_provenance
        if design_v2_prov is not None:
            design_prov["opendde_v2_provenance"] = design_v2_prov
        design.provenance = design_prov
        design_conf = {**(design.confidence_metrics or {}), "core_protein_candidate_artifacts": artifacts}
        if task_record is not None:
            resolved_task_path = task_record[1].resolve()
            if resolved_task_path not in seen_manifest_paths:
                seen_manifest_paths.add(resolved_task_path)
                job_manifest_paths.append(task_record[1])
            design_conf[EXEC_SETTINGS_KEY] = [receipt_for(task_record[1])]
        elif exec_receipts is not None:
            design_conf[EXEC_SETTINGS_KEY] = exec_receipts
        design.confidence_metrics = design_conf
    all_job_receipts = [receipt_for(p) for p in job_manifest_paths] if job_manifest_paths else None
    job_prov = {
        **(job.provenance or {}),
        "opendde_primary_publication": inventory,
        "core_protein_candidate_publication": {
            "summary": summary,
            "manifest": inventory[0]["publication"],
            "candidates": {name: value[2] for name, value in prepared.items()},
        },
    }
    if v2_provenance is not None:
        job_prov["opendde_v2_provenance"] = v2_provenance
    if all_job_receipts is not None:
        job_prov[EXEC_SETTINGS_KEY] = all_job_receipts
    job.provenance = job_prov


async def ingest_component_projection(
    job: Job,
    output_dir: str,
    session: AsyncSession,
    *,
    expected_context: dict | None = None,
) -> list[Job]:
    """Project executed logical children, never schedule or certify their science.

    The caller owns the generation write fence, verified return manifest and DB
    transaction. Local callers bind the launch-owned context; remote callers must
    supply their verified context, not trust identities from the returned file.
    Native snapshots/requests/references are retained byte-semantically unchanged.
    Only derived storage bindings point at the received generation.
    """
    from pathlib import PurePosixPath
    from component_runtime import ComponentRequest, ResultReference, SourceIdentity

    session.info.setdefault('component_projection_verified', {}).pop(str(job.id), None)
    root = Path(output_dir)
    root = resolve_runtime_data_path(root) if root.is_absolute() else get_data_root() / root
    root = root.resolve()
    provenance = dict(job.provenance or {})
    context_path = provenance.get('component_context_path')
    if expected_context is None and not job.execution_target_id and context_path:
        from scripts.lib.component_adapter import current_generation_context
        context = json.loads(Path(context_path).read_bytes())
        state_path = Path(context.get('root_state_path', str(Path(context_path).with_suffix('.state.json'))))
        state = json.loads(state_path.read_bytes())
        current_context = current_generation_context(context, state)
        expected_context = {**current_context,
                            'current_plan_sha256': current_context['plan_sha256'],
                            'plan_sha256': context['plan_sha256'],
                            'generation': state.get('generation', 0)}
        # The current native generation owns its immutable sidecar, while all
        # reference/storage bindings remain relative to the original attempt root.
        root = Path(context['artifact_root']).resolve(strict=True)
        native_root = Path(expected_context['parent']['output_dir']).resolve(strict=True)
        locator = (native_root / '.bms-components.json').relative_to(root).as_posix()
        expected_context = {**expected_context, 'projection_relative_path': locator}
    locator = (expected_context or {}).get('projection_relative_path', '.bms-components.json')
    if type(locator) is not str or '\\' in locator or '\x00' in locator:
        raise ValueError('invalid component projection locator')
    locator_path = PurePosixPath(locator)
    if (locator_path.is_absolute() or '..' in locator_path.parts
            or locator_path.as_posix() != locator or locator_path.name != '.bms-components.json'):
        raise ValueError('component projection locator escapes attempt')
    path = root / locator
    if not path.resolve().is_relative_to(root):
        raise ValueError('component projection locator escapes attempt')
    if not path.exists() and not path.is_symlink():
        if expected_context is not None:
            raise ValueError('executed component workflow has no projection publication')
        return []
    if expected_context is None:
        raise ValueError('component projection requires launch/return identity authority')
    if path.is_symlink() or not path.is_file():
        raise ValueError('component projection must be a regular published file')
    raw = path.read_bytes()
    if expected_context.get('projection_sha256') and hashlib.sha256(raw).hexdigest() != expected_context['projection_sha256']:
        raise ValueError('component projection manifest digest conflicts')
    envelope = json.loads(raw)
    if not isinstance(envelope, dict) or envelope.get('schema_name') != 'bms.component-projection.v1':
        raise ValueError('unsupported component projection')
    keys = ('root_job_id', 'attempt_id', 'target_id', 'lease_id', 'source_identity',
            'plan_sha256', 'current_plan_sha256', 'generation')
    for key in keys:
        if key not in expected_context or envelope.get(key) != expected_context[key]:
            raise ValueError(f'component projection {key} binding conflicts')
    if (envelope['root_job_id'] != str(job.id)
            or envelope['target_id'] != (job.execution_target_id or 'local')
            or type(envelope['generation']) is not int or envelope['generation'] < 0
            or not envelope['attempt_id'] or not envelope['lease_id']):
        raise ValueError('component projection root/attempt/placement conflicts')
    SourceIdentity(**envelope['source_identity'])
    root_state = envelope.get('root_state')
    observing = (job.model_id == 'molecular_dynamics' and job.mode == 'simulate'
                 and isinstance(root_state, dict) and root_state.get('state') == 'running')
    if (not isinstance(root_state, dict)
            or (not observing and (root_state.get('quiescent') is not True
                or root_state.get('state') not in {'completed', 'failed', 'cancelled', 'paused'}))
            or root_state.get('generation', 0) != envelope['generation']):
        raise ValueError('component publication lacks quiescent generation evidence')
    for key in ('plan_sha256', 'current_plan_sha256'):
        if (type(envelope[key]) is not str or len(envelope[key]) != 64
                or any(char not in '0123456789abcdef' for char in envelope[key])):
            raise ValueError(f'invalid component {key} digest')
    edge = root_state.get('continuation_edge')
    if envelope['generation'] == 0:
        if edge is not None or envelope['current_plan_sha256'] != envelope['plan_sha256']:
            raise ValueError('initial component generation changed its original plan')
    elif not isinstance(edge, dict) or edge.get('plan_sha256') != envelope['current_plan_sha256']:
        raise ValueError('component current plan lacks its authenticated generation edge')
    if job.execution_target_id and (
        envelope['attempt_id'] != job.remote_attempt_id
        or envelope['source_identity'] != {'revision': job.execution_source_revision, 'tree': job.execution_source_tree}
    ):
        raise ValueError('component projection differs from current remote execution')

    def contained(relative: str, *, directory: bool = False) -> Path:
        if type(relative) is not str or '\\' in relative or '\x00' in relative:
            raise ValueError('invalid component publication path')
        pure = PurePosixPath(relative)
        if not relative or pure.is_absolute() or '..' in pure.parts or pure.as_posix() != relative:
            raise ValueError('component publication path escapes generation')
        candidate = root / relative
        resolved = candidate.resolve(strict=True)
        if not resolved.is_relative_to(root) or (not resolved.is_dir() if directory else not resolved.is_file()):
            raise ValueError('component publication binding is not contained')
        return resolved

    rows = envelope.get('components')
    if not isinstance(rows, list):
        raise ValueError('component projection requires an exact child set')
    prepared = {}
    for row in rows:
        if not isinstance(row, dict):
            raise ValueError('invalid component projection row')
        request = ComponentRequest.capture(**row['request'])
        identity = request.component_id
        if row.get('component_id') != identity or identity in prepared or identity == str(job.id):
            raise ValueError('duplicate or conflicting deterministic component identity')
        state = row.get('state')
        if state not in ({'running', 'execution_finished', 'completed', 'failed', 'cancelled', 'paused'}
                         if observing else {'execution_finished', 'completed', 'failed', 'cancelled', 'paused'}):
            raise ValueError('only quiescent executed children may be projected')
        failure_receipt = row.get('failure_receipt')
        if failure_receipt is not None and (state != 'failed' or not isinstance(failure_receipt, dict)):
            raise ValueError('component failure receipt requires its failed child')
        snapshot = row.get('native_parent')
        if not isinstance(snapshot, dict):
            raise ValueError('executed child has no compiler-bound native snapshot')
        if (snapshot.get('id') != identity or snapshot.get('parent_job_id') != request.parent_job_id
                or snapshot.get('child_stage') != request.stage
                or (snapshot.get('model_id'), snapshot.get('mode')) != (request.payload['model_id'], request.payload['mode'])
                or snapshot.get('execution_target_id') != job.execution_target_id
                or not isinstance(snapshot.get('params'), dict)
                or not isinstance(snapshot.get('provenance'), dict)):
            raise ValueError('component compiled snapshot identity conflicts')
        output = contained(row['output_relative_path'], directory=True)
        # Compiler output identity is stable independently of its host binding.
        native_output = PurePosixPath(snapshot['output_dir'])
        if (tuple(native_output.parts[-2:]) != ('components', identity.replace(':', '-'))
                or row['output_relative_path'] != '/'.join(native_output.parts[-2:])):
            raise ValueError('component compiler output identity conflicts')
        if expected_context.get('artifact_root') and native_output != (
            PurePosixPath(expected_context['artifact_root']) / row['output_relative_path']
        ):
            raise ValueError('component native output differs from original attempt root')
        result = row.get('result')
        if result is not None and not isinstance(result, dict):
            raise ValueError('invalid native component result')
        result = result or {}
        detail = result.get('result', {})
        if not isinstance(detail, dict) or detail.get('output_dir', snapshot['output_dir']) != snapshot['output_dir']:
            raise ValueError('component result output differs from compiled output')
        if state == 'paused':
            checkpoint = (root_state.get('md_checkpoints') or {}).get(identity)
            if (not isinstance(checkpoint, dict) or detail != checkpoint
                    or result.get('references') != []):
                raise ValueError('paused component lacks its native checkpoint custody')
        references = result.get('references', [])
        if not isinstance(references, list) or (state == 'completed' and not references):
            raise ValueError('native completion requires its sealed artifact references')
        for reference in references:
            native = ResultReference(**reference)
            if native.component_id != identity:
                raise ValueError('foreign component result reference')
            contained(native.relative_path)
            native.resolve(root)
        immutable = dict(request=request.to_dict(), native_parent=snapshot,
                         root_job_id=envelope['root_job_id'], attempt_id=envelope['attempt_id'],
                         target_id=envelope['target_id'], source_identity=envelope['source_identity'])
        prepared[identity] = (row, request, snapshot, output, immutable)
    # All parents must be in this export or be this attempt's previously imported
    # child. Topological insertion rejects foreign parents and cycles before flush.
    ordered = []
    pending = dict(prepared)
    known = {str(job.id)}
    while pending:
        ready = [identity for identity, item in pending.items() if item[1].parent_job_id in known]
        if not ready:
            raise ValueError('component export has missing parents or cyclic lineage')
        for identity in ready:
            ordered.append((identity, pending.pop(identity)))
            known.add(identity)

    children = []
    for identity, (row, request, snapshot, output, immutable) in ordered:
        child = await session.get(Job, identity)
        control = dict(immutable, state=row['state'], result=row.get('result'),
                       control_observation=observing,
                       generation=envelope['generation'], lease_id=envelope['lease_id'],
                       plan_sha256=envelope['plan_sha256'], current_plan_sha256=envelope['current_plan_sha256'],
                       failure_receipt=row.get('failure_receipt'), projection_sha256=hashlib.sha256(raw).hexdigest(),
                       md_resume_segment_id=(((edge or {}).get('md_resume') or {}).get(identity) or {}).get('md_resume_segment_id'),
                       output_relative_path=row['output_relative_path'],
                       projection_relative_path=locator, artifact_root=str(root), error=row.get('error'))
        if child is not None:
            prior = (child.provenance or {}).get('component_projection')
            if (not isinstance(prior, dict) or any(prior.get(key) != value for key, value in immutable.items())
                    or child.parent_job_id != request.parent_job_id or child.params != snapshot['params']
                    or child.model_id != snapshot['model_id'] or child.mode != snapshot['mode']
                    or child.execution_target_id != job.execution_target_id):
                raise ValueError('component projection would overwrite historical identity/settings')
            progressive = (prior.get('state') == 'running'
                and envelope['generation'] == prior.get('generation')
                and prior.get('lease_id') == envelope['lease_id']
                and prior.get('plan_sha256') == envelope['plan_sha256'])
            if (prior.get('state') == 'paused'
                    and envelope['generation'] > prior.get('generation', -1)):
                retained = (prior.get('result') or {}).get('result') or {}
                continuation = ((edge or {}).get('md_resume') or {}).get(identity) or {}
                progressive = (bool(continuation.get('md_resume_segment_id'))
                    and all(continuation.get(key) == retained.get(key) and retained.get(key)
                        for key in ('md_resume_checkpoint', 'md_resume_checkpoint_sha256',
                                    'md_resume_output_dir'))
                    and prior.get('lease_id') == envelope['lease_id']
                    and prior.get('plan_sha256') == envelope['plan_sha256'])
                if not progressive:
                    raise ValueError('component continuation changed paused checkpoint custody')
            if not progressive and (prior.get('state') != row['state'] or prior.get('result') != row.get('result')
                    or prior.get('lease_id') != envelope['lease_id']
                    or prior.get('plan_sha256') != envelope['plan_sha256']
                    or prior.get('error') != row.get('error')
                    or (prior.get('generation') == envelope['generation']
                        and not prior.get('control_observation')
                        and prior.get('projection_sha256') != control['projection_sha256'])
                    or ('failure_receipt' in prior and prior['failure_receipt'] != row.get('failure_receipt'))):
                raise ValueError('component projection would rewrite sealed execution history')
            if progressive:
                child.provenance = {**dict(child.provenance or {}), 'component_projection': control,
                    **({'failure_receipt': row['failure_receipt']} if row.get('failure_receipt') is not None else {})}
                child.paused = row['state'] in {'paused', 'execution_finished', 'completed'}
                child.status = row['state'] if row['state'] in {'running', 'paused', 'failed', 'cancelled'} else 'paused'
                child.queue_status = 'completed' if row['state'] in {'running', 'execution_finished'} else child.status
                child.current_stage = 'Production paused' if row['state'] == 'paused' else 'Native validation pending'
                if row['state'] in {'failed', 'cancelled'}:
                    child.completed_at = datetime.utcnow()
                    child.error_message = str(row.get('error') or '')
                children.append(child)
                continue
            if prior.get('control_observation') and not observing:
                child.provenance = {**dict(child.provenance or {}), 'component_projection': control}
                prior = control
            # Backfill only authenticated receipt evidence omitted by older
            # importers; never replace existing receipt or artifact custody.
            receipt = row.get('failure_receipt')
            prior_receipt = (child.provenance or {}).get('failure_receipt')
            if prior_receipt is not None and prior_receipt != receipt:
                raise ValueError('component native failure receipt conflicts on replay')
            if 'failure_receipt' not in prior:
                child.provenance = {**dict(child.provenance or {}),
                    'component_projection': {**prior, 'failure_receipt': receipt},
                    **({'failure_receipt': receipt} if receipt is not None else {})}
            if row['state'] in {'failed', 'cancelled'}:
                child.completed_at = child.completed_at or datetime.utcnow()
                if child.error_message is None:
                    child.error_message = str(row.get('error') or '')
            # Retained good rows keep their original artifact custody and native
            # completion state when a retry publication also includes history.
            children.append(child)
            continue
        failed = row['state'] in {'failed', 'cancelled'}
        native_provenance = dict(snapshot['provenance'])
        native_provenance.pop('failure_receipt', None)
        if row.get('failure_receipt') is not None:
            native_provenance['failure_receipt'] = row['failure_receipt']
        child = Job(id=identity, name=str(request.payload.get('name') or f'{job.name}: {request.stage}'),
                    model_id=snapshot['model_id'], mode=snapshot['mode'], params=snapshot['params'],
                    parent_job_id=request.parent_job_id, lineage_root_job_id=job.lineage_root_job_id or str(job.id),
                    child_stage=request.stage, output_dir=str(output), child_output_dir=str(output),
                    status=row['state'] if failed or row['state'] == 'running' else 'paused',
                    queue_status='completed' if row['state'] == 'running' else row['state'] if failed else 'paused',
                    paused=not failed and row['state'] != 'running', assigned_gpu=None, pinned_gpu=None, max_retries=0,
                    completed_at=datetime.utcnow() if failed else None,
                    error_message=str(row.get('error') or '') if failed else None,
                    current_stage='Component failed' if failed else 'Native validation pending',
                    execution_target_id=job.execution_target_id, remote_attempt_id=job.remote_attempt_id,
                    execution_source_revision=envelope['source_identity']['revision'],
                    execution_source_tree=envelope['source_identity']['tree'],
                    execution_bundle_sha256=job.execution_bundle_sha256,
                    provenance={**native_provenance, 'component_projection': control})
        session.add(child)
        children.append(child)
    await session.flush()
    if job.model_id == 'molecular_dynamics' and job.mode == 'simulate':
        from services.md.state import reconcile_component_projection
        await reconcile_component_projection(session, job, children)
    session.info.setdefault('component_projection_verified', {})[str(job.id)] = [str(child.id) for child in children]
    return children


async def _ingest_public_sequence_results(job: Job, output_path: Path, session: AsyncSession) -> int:
    """Project the native selected set, not a recursive scan of raw model files."""
    from scripts.sequence_design_results import load_result_index, SequenceDesignResultError

    index, candidates, index_sha = load_result_index(output_path, job.model_id, job.mode)
    from services.binder_retained_publication import publish_sequence_index
    await publish_sequence_index(session, job, output_path, (index, candidates, index_sha))
    selected = {row['name']: (row, metadata) for row, metadata in candidates if row['selected']}
    existing_rows = (await session.execute(select(Design).where(
        Design.job_id == job.id, Design.source_stage.is_(None)))).scalars().all()
    existing = {row.name: row for row in existing_rows}
    if len(existing) != len(existing_rows) or not set(existing) <= set(selected):
        raise SequenceDesignResultError('Existing sequence rows disagree with native selected membership')
    for name, row in existing.items():
        if (row.provenance or {}).get('sequence_design_native_index_sha256') != index_sha:
            raise SequenceDesignResultError('Sequence import replay has a different native source')

    context = _job_stage_context(job)
    lineage_cache = {}
    created = 0
    for name, (candidate, native_metrics) in selected.items():
        if name in existing:
            continue
        structure = output_path / candidate['filtered_structure_path']
        metrics = output_path / candidate['filtered_metrics_path']
        lineage = await _resolve_parent_design_lineage(session, context, name, cache=lineage_cache)
        fields = _design_lineage_fields(context, lineage,
            artifact_class_override='sequence_designed_complex')
        fields.update(artifact_schema_version=1, review_profile_id='sequence_design_v1',
                      review_contract_source='native_sequence_collection')
        # Never infer pLDDT/PAE or antibody roles from native sequence-model
        # B-factors. Keep native scores and their original payload unchanged.
        provenance = {
            **context.get('provenance', {}),
            'model_id': job.model_id, 'mode': job.mode,
            'artifact_class': 'sequence_designed_complex', 'result_set': 'sequence_designs',
            'stage_family': job.model_id, 'stage_mode': job.mode,
            'stage_settings': index['settings'],
            'sequence_design_source': index['source'],
            'sequence_design_native_index_sha256': index_sha,
            'sequence_design_candidate': candidate,
            'sequence_design_counts': {'unfiltered': index['unfiltered_count'],
                                       'selected': index['selected_count']},
            'structure_path': str(structure),
        }
        design = Design(
            id=str(uuid.uuid5(uuid.NAMESPACE_URL, f'bms:sequence-design:{job.id}:{name}')),
            job_id=job.id, name=name, pdb_path=_portable_design_path(structure), json_path=_portable_design_path(metrics),
            stage_family=job.model_id, stage_mode=job.mode, producer_model_id=job.model_id, **fields,
            provenance=provenance, confidence_metrics={job.model_id: native_metrics},
            mpnn_score=safe_float(native_metrics.get('score')) if job.model_id == 'proteinmpnn' else None,
            fampnn_psce=safe_float(native_metrics.get('fampnn_avg_psce')) if job.model_id == 'fampnn' else None,
            is_favorite=False, created_at=datetime.utcnow(),
        )
        session.add(design)
        created += 1
    return created


def _resolve_ingester_output_dir(output_dir: str) -> Path:
    from services.storage_paths import resolve_storage_path
    try:
        resolved = resolve_storage_path(output_dir)
        if resolved.exists():
            return resolved
    except ValueError:
        resolved = None
    output_path = Path(output_dir)
    if output_path.is_absolute():
        candidate = resolve_runtime_data_path(output_path)
        if candidate.exists() or resolved is None:
            return candidate
        return resolved
    return resolved if resolved is not None else (get_data_root() / output_dir)


def _portable_design_path(raw: Any) -> Optional[str]:
    if not raw:
        return None
    from services.storage_paths import to_relative_storage_path
    try:
        return to_relative_storage_path(raw)
    except ValueError:
        return str(raw)


def _resolve_design_path(raw: Any) -> Optional[Path]:
    if not raw:
        return None
    from services.storage_paths import resolve_storage_path
    try:
        return resolve_storage_path(raw)
    except ValueError:
        return Path(str(raw))


def _is_under_active_data_root(path: Optional[Path]) -> bool:
    if os.getenv("BMS_DATA_DIR", "").strip():
        return True
    if path is None:
        return False
    try:
        return path.resolve().is_relative_to(get_data_root().resolve())
    except (OSError, ValueError):
        return False


def _save_ingested_heavy_arrays(
    job_id: str,
    entries: Dict[str, Dict[str, Any]],
    *,
    output_path: Optional[Path] = None,
) -> Optional[Path]:
    if not entries:
        return None
    from services.metric_extractors import heavy_arrays

    if _is_under_active_data_root(output_path):
        return heavy_arrays.save_job_design_arrays(str(job_id), entries, merge=True)
    if output_path is not None and output_path.is_dir():
        target = output_path / heavy_arrays.SIDECAR_FILENAME
        existing_payload = heavy_arrays._read_gzip_json(target) or {}
        existing_designs = (
            dict(existing_payload.get("designs"))
            if isinstance(existing_payload.get("designs"), dict)
            else {}
        )
        for design_id, fields in entries.items():
            bucket = existing_designs.setdefault(str(design_id), {})
            for k, v in fields.items():
                if v is not None:
                    bucket[str(k)] = v
        payload = {
            "schema_version": heavy_arrays.SIDECAR_SCHEMA_VERSION,
            "job_id": str(job_id),
            "designs": existing_designs,
        }
        return heavy_arrays._atomic_write_gzip_json(target, payload)
    return None


async def _finalize_ingested_designs(
    session: AsyncSession,
    job_id: str,
    *,
    job: Optional[Job] = None,
    output_path: Optional[Path] = None,
    sync_metrics: bool = True,
) -> None:
    """Offload residue_plddt to heavy_arrays sidecar and sync unified metrics to DB."""
    from services.design_metrics import (
        extract_and_apply_design_metrics,
        sync_design_metrics_to_db,
        sync_job_metrics_to_db,
    )
    from services.metric_extractors import heavy_arrays

    await session.flush()
    if job is None:
        job = await session.get(Job, job_id)
    designs = list(
        (
            await session.execute(
                select(Design).where(
                    Design.job_id == job_id,
                    Design.source_stage.is_(None),
                )
            )
        ).scalars()
    )

    # 1. Offload per-residue residue_plddt (and heavy arrays) to per-job compressed sidecar
    sidecar_entries: Dict[str, Dict[str, Any]] = {}
    designs_to_clear_plddt: List[Design] = []
    for design in designs:
        entry: Dict[str, Any] = {}
        raw_plddt = getattr(design, "residue_plddt", None)
        if isinstance(raw_plddt, (list, tuple)) and len(raw_plddt) > 0:
            normalized = heavy_arrays._normalize_plddt_sequence(raw_plddt)
            if normalized:
                entry["residue_plddt"] = normalized
                designs_to_clear_plddt.append(design)
        cm = design.confidence_metrics if isinstance(design.confidence_metrics, dict) else None
        if cm is not None:
            if isinstance(cm.get("interface_residues"), dict) and cm["interface_residues"]:
                entry["interface_residues"] = dict(cm["interface_residues"])
            pb = cm.get("proteinbase")
            if isinstance(pb, dict) and isinstance(pb.get("raw_evaluations"), list) and pb["raw_evaluations"]:
                entry["proteinbase_raw_evaluations"] = list(pb["raw_evaluations"])
        if entry:
            sidecar_entries[str(design.id)] = entry

    if sidecar_entries:
        saved_path = _save_ingested_heavy_arrays(job_id, sidecar_entries, output_path=output_path)
        if saved_path is not None:
            for design in designs_to_clear_plddt:
                design.residue_plddt = None

    if not sync_metrics:
        return

    # 2. Extract and apply universal Design scalar columns + sync normalized design_metrics rows
    is_strict_contract_v1 = False
    if job is not None:
        try:
            from services.core_protein_scientific_contract import revision_for_job
            is_strict_contract_v1 = revision_for_job(job) == 1
        except Exception:
            is_strict_contract_v1 = False

    model_id = str(getattr(job, "model_id", None) or "").strip().lower()
    preserve_strict_null_scalars = is_strict_contract_v1 and model_id in {
        "esmfold2",
        "boltzgen",
        "boltzgen_child",
    }

    from sqlalchemy.exc import OperationalError
    from metric_models import upsert_design_metrics
    from services.metric_extractors.registry import apply_core_design_scalars, extract_design_metrics

    batch_rows: list[dict[str, Any]] = []
    batch_design_count = 0

    async def _flush_metric_batch() -> None:
        nonlocal batch_rows, batch_design_count
        if not batch_rows:
            batch_design_count = 0
            return
        try:
            await upsert_design_metrics(session, None, batch_rows, commit=False)
        except OperationalError as exc:
            msg = str(exc).lower()
            if "no such table" not in msg and "does not exist" not in msg:
                raise
        batch_rows = []
        batch_design_count = 0

    for design in designs:
        extracted = extract_design_metrics(design, job=job)
        if not preserve_strict_null_scalars:
            apply_core_design_scalars(design, extracted.core_scalars, overwrite=False)
        if extracted.design_metrics:
            did = str(design.id)
            prod_ver = extracted.producer_version
            for item in extracted.design_metrics:
                row = dict(item)
                row["design_id"] = did
                if prod_ver and not row.get("producer_version"):
                    row["producer_version"] = prod_ver
                batch_rows.append(row)
            batch_design_count += 1
            if batch_design_count >= 250:
                await _flush_metric_batch()
    await _flush_metric_batch()

    if job is not None:
        await sync_job_metrics_to_db(session, job, designs=designs, commit=False)



BOLTZ2_SAMPLE_ACCOUNTING_KEY = "boltz2_sample_accounting"
_BOLTZ2_MODEL_STEM_RE = re.compile(r"^(.+)_model_(\d+)\Z")


def _is_boltz2_accounting_job(job: Optional[Job]) -> bool:
    if job is None:
        return False
    model_id = str(getattr(job, "model_id", "") or "").strip().lower()
    if model_id in {"boltz2", "boltz"}:
        return True
    params = job.params if isinstance(getattr(job, "params", None), dict) else {}
    pred_method = str(params.get("pred_method") or "").strip().lower()
    return pred_method in {"boltz2", "boltz"}


def _extract_boltz2_request_expectation(job: Optional[Job]) -> dict[str, Any]:
    """Extract explicit Boltz2 sample count and seeds from Job params/authority.

    Never infers expectations from surviving files or persisted Design rows.
    """
    params = job.params if (job is not None and isinstance(getattr(job, "params", None), dict)) else {}
    prov = job.provenance if (job is not None and isinstance(getattr(job, "provenance", None), dict)) else {}

    expected_samples: Optional[int] = None
    for key in (
        "diffusion_samples",
        "boltz_diffusion_samples",
        "num_diffusion_samples",
        "boltz_num_samples",
        "num_samples",
    ):
        raw = params.get(key)
        if raw is not None and not isinstance(raw, bool):
            try:
                val = int(raw)
                if val >= 1:
                    expected_samples = val
                    break
            except (TypeError, ValueError):
                continue

    expected_seeds: Optional[list[int]] = None
    for key in ("boltz_seeds", "seeds", "model_seeds"):
        raw = params.get(key)
        if raw is None:
            continue
        if isinstance(raw, str) and raw.strip():
            try:
                parsed = [int(tok.strip()) for tok in raw.split(",") if tok.strip()]
                if parsed and all(s >= 0 for s in parsed):
                    expected_seeds = parsed
                    break
            except ValueError:
                continue
        elif isinstance(raw, (list, tuple)) and raw:
            try:
                if all(not isinstance(x, bool) and int(x) >= 0 for x in raw):
                    expected_seeds = [int(x) for x in raw]
                    break
            except (TypeError, ValueError):
                continue
    if expected_seeds is None:
        for key in ("boltz_seed", "seed"):
            raw = params.get(key)
            if raw is not None and not isinstance(raw, bool):
                try:
                    val = int(raw)
                    if val >= 0:
                        expected_seeds = [val]
                        break
                except (TypeError, ValueError):
                    continue

    expected_sources: list[str] = []
    authority = prov.get("boltz_launch_authority")
    if isinstance(authority, dict):
        for task in authority.get("tasks") or []:
            raw_tname = task.get("namespace") if isinstance(task, dict) else None
            if not isinstance(raw_tname, str) or not raw_tname.strip():
                raw_tname = task.get("task_name") if isinstance(task, dict) else None
            if isinstance(raw_tname, str) and raw_tname.strip():
                tname = raw_tname.strip()
                if tname not in expected_sources:
                    expected_sources.append(tname)
    return {
        "expected_samples_per_seed": expected_samples,
        "expected_seeds": expected_seeds,
        "expected_sources": expected_sources or None,
    }


def _read_contained_json_dict(path: Path, root: Path) -> Optional[dict[str, Any]]:
    if path.is_symlink() or not path.is_file():
        return None
    try:
        resolved_root = root.resolve(strict=True)
        if not path.resolve(strict=True).is_relative_to(resolved_root):
            return None
        raw = path.read_bytes()
        if not raw:
            return None
        data = json.loads(raw.decode("utf-8"))
        return data if isinstance(data, dict) else None
    except (OSError, UnicodeDecodeError, ValueError):
        return None


def _reconcile_staged_boltz2_source(
    source: str,
    entries: list[dict[str, Any]],
    *,
    expected_samples: Optional[int],
    expected_seeds: Optional[list[int]],
) -> dict[str, Any]:
    """Build pre-ranking sample accounting from staged Boltz2 files when no adapter sidecar exists."""
    from collections import Counter

    req_repeated_seeds: list[dict[str, Any]] = []
    if expected_seeds:
        sc = Counter(expected_seeds)
        for s in dict.fromkeys(expected_seeds):
            if sc[s] > 1:
                req_repeated_seeds.append({
                    "seed": s,
                    "reason": "repeated_in_request",
                    "requested_count": sc[s],
                    "observed_count": None,
                    "expected_count": None,
                })

    expectation_known = expected_samples is not None
    expected_count: Optional[int] = None
    expected_identities: Optional[list[str]] = None
    if expectation_known and expected_samples is not None:
        n_slots = (len(expected_seeds) if expected_seeds else 1) * expected_samples
        expected_count = n_slots
        expected_identities = [f"{source}_model_{k}" for k in range(expected_count)]

    by_id: dict[str, list[dict[str, Any]]] = {}
    for ent in entries:
        by_id.setdefault(ent["sample_id"], []).append(ent)

    incomplete_roles: list[dict[str, Any]] = []
    duplicate_occurrences: list[dict[str, Any]] = []
    rank_eligible_ids: list[str] = []
    rank_ineligible: list[dict[str, Any]] = []
    ranked_samples: list[dict[str, Any]] = []

    expected_set = set(expected_identities) if expected_identities is not None else set()
    missing_expected = (
        [eid for eid in expected_identities if eid not in by_id]
        if (expectation_known and expected_identities is not None)
        else []
    )
    extras = (
        sorted(sid for sid in by_id if sid not in expected_set)
        if expectation_known
        else []
    )

    for sid in sorted(by_id):
        occs = by_id[sid]
        if len(occs) > 1:
            duplicate_occurrences.append({
                "sample_id": sid,
                "file_occurrence_count": len(occs),
                "locations": [o["rel_dir"] for o in occs],
            })
        valid_occ = None
        for o in occs:
            if o["missing_roles"]:
                incomplete_roles.append({
                    "sample_id": sid,
                    "rel_dir": o["rel_dir"],
                    "present_roles": o["present_roles"],
                    "missing_roles": o["missing_roles"],
                })
            elif valid_occ is None:
                valid_occ = o
        reasons: list[str] = []
        if expectation_known and sid not in expected_set:
            reasons.append("unexpected_extra")
        if valid_occ is None:
            reasons.append("incomplete_roles")
        if len(occs) > 1 and len({o["coord_sha"] for o in occs if o.get("coord_sha")}) > 1:
            reasons.append("conflicting_duplicate_occurrence")
        if reasons:
            rank_ineligible.append({"sample_id": sid, "reasons": reasons})
        else:
            assert valid_occ is not None
            rank_eligible_ids.append(sid)
            ranked_samples.append({
                "rank": valid_occ["model_index"],
                "staged_model_name": sid,
                "original_sample_id": sid,
                "original_stem": sid,
                "original_seed": expected_seeds[0] if (expected_seeds and len(set(expected_seeds)) == 1) else None,
                "original_sample_index": valid_occ["model_index"],
            })

    observed_occurrence_count = len(entries)
    unique_observed_count = len(by_id)
    anomalies_detected = bool(
        missing_expected
        or incomplete_roles
        or extras
        or duplicate_occurrences
        or req_repeated_seeds
        or rank_ineligible
    )
    if not expectation_known:
        status = "unknown_expectation_with_anomalies" if anomalies_detected else "unknown_expectation"
        totals_match = None
        set_matches = None
    else:
        totals_match = observed_occurrence_count == expected_count
        set_matches = (
            not anomalies_detected
            and len(rank_eligible_ids) == expected_count
            and set(rank_eligible_ids) == expected_set
        )
        if set_matches:
            status = "complete"
        elif rank_eligible_ids:
            status = "partial"
        else:
            status = "incomplete"

    return {
        "schema_name": "boltz2_sample_accounting",
        "schema_version": 1,
        "source": source,
        "expectation_known": expectation_known,
        "expected_count": expected_count,
        "expected_samples_per_seed": expected_samples,
        "expected_seeds": expected_seeds,
        "expected_identities": expected_identities,
        "observed_identities": sorted(by_id),
        "observed_occurrence_count": observed_occurrence_count,
        "unique_observed_count": unique_observed_count,
        "totals_match_expected": totals_match,
        "set_matches_expected": set_matches,
        "anomalies_detected": anomalies_detected,
        "accounting_status": status,
        "missing_expected": missing_expected,
        "incomplete_roles": incomplete_roles,
        "extras": extras,
        "duplicate_occurrences": duplicate_occurrences,
        "repeated_seed_labels": req_repeated_seeds,
        "rank_eligible_ids": rank_eligible_ids,
        "rank_ineligible": rank_ineligible,
        "ranked_samples": ranked_samples,
    }


def reconcile_boltz2_sample_accounting(
    job: Optional[Job],
    output_root: Path,
    designs: List[Design] | tuple[Design, ...] = (),
) -> Optional[dict[str, Any]]:
    """Reconcile Boltz2 sample accounting from adapter sidecars, raw/staged files, and Job params.

    Preserves valid partial Design rows and original sample identities without ever
    reconstructing request expectations from surviving outputs.
    """
    if not _is_boltz2_accounting_job(job) or not output_root.exists():
        return None
    req = _extract_boltz2_request_expectation(job)
    req_samples: Optional[int] = req["expected_samples_per_seed"]
    req_seeds: Optional[list[int]] = req["expected_seeds"]
    req_sources: Optional[list[str]] = req["expected_sources"]

    # 1. Discover adapter-written *_sample_accounting.json sidecars (regular, contained files).
    sidecars_by_source: dict[str, list[dict[str, Any]]] = {}
    for sidecar_path in sorted(output_root.rglob("*_sample_accounting.json")):
        payload = _read_contained_json_dict(sidecar_path, output_root)
        if payload is None or payload.get("schema_name") != "boltz2_sample_accounting":
            continue
        src = str(payload.get("source") or "").strip()
        if not src:
            continue
        sidecars_by_source.setdefault(src, []).append(payload)

    sources_map: dict[str, dict[str, Any]] = {}
    conflicting_sidecars: list[str] = []
    if sidecars_by_source:
        from scripts.run_cf_boltz2_adapter import build_expected_boltz2_identities
        for src, payloads in sorted(sidecars_by_source.items()):
            canonical_first = json.dumps(payloads[0], sort_keys=True, separators=(",", ":"))
            if any(json.dumps(p, sort_keys=True, separators=(",", ":")) != canonical_first for p in payloads[1:]):
                conflicting_sidecars.append(src)
            entry = dict(payloads[0])
            # Cross-check against authoritative job.params when explicitly set.
            param_mismatch = (
                (req_samples is not None and entry.get("expected_samples_per_seed") != req_samples)
                or (req_seeds is not None and entry.get("expected_seeds") != req_seeds)
            )
            if param_mismatch:
                eff_samples = req_samples if req_samples is not None else entry.get("expected_samples_per_seed")
                eff_seeds = req_seeds if req_seeds is not None else entry.get("expected_seeds")
                exp_rebuilt = build_expected_boltz2_identities(
                    source=src,
                    diffusion_samples=eff_samples,
                    seeds=eff_seeds,
                )
                entry["request_expectation_mismatch"] = {
                    "adapter_expected_samples": entry.get("expected_samples_per_seed"),
                    "adapter_expected_seeds": entry.get("expected_seeds"),
                    "job_expected_samples": req_samples,
                    "job_expected_seeds": req_seeds,
                }
                if exp_rebuilt["expectation_known"]:
                    exp_ids = exp_rebuilt["expected_identities"] or []
                    exp_set = set(exp_ids)
                    obs_set = set(entry.get("observed_identities") or [])
                    entry["expectation_known"] = True
                    entry["expected_count"] = exp_rebuilt["expected_count"]
                    entry["expected_samples_per_seed"] = exp_rebuilt["expected_samples_per_seed"]
                    entry["expected_seeds"] = exp_rebuilt["expected_seeds"]
                    entry["expected_identities"] = exp_ids
                    entry["missing_expected"] = [eid for eid in exp_ids if eid not in obs_set]
                    entry["extras"] = sorted(sid for sid in obs_set if sid not in exp_set)
                    for rep in exp_rebuilt["request_repeated_seeds"]:
                        if rep not in entry.setdefault("repeated_seed_labels", []):
                            entry["repeated_seed_labels"].append(rep)
                    entry["anomalies_detected"] = True
                    entry["set_matches_expected"] = False
                    entry["totals_match_expected"] = (
                        entry.get("observed_occurrence_count") == entry["expected_count"]
                    )
                    entry["accounting_status"] = (
                        "partial" if entry.get("rank_eligible_ids") else "incomplete"
                    )
            sources_map[src] = entry
    else:
        # 2. Fallback: scan staged Boltz2 outputs (confidence_<src>_model_<k>.json or
        # <src>_model_<k>_summary_confidences.json + <src>_model_<k>.pdb/.cif).
        staged_groups: dict[tuple[str, str], dict[str, Any]] = {}
        for cand in sorted(output_root.rglob("*")):
            if cand.is_symlink() or not cand.is_file():
                continue
            rel = cand.relative_to(output_root)
            rel_dir = rel.parent.as_posix()
            name = cand.name
            role: Optional[str] = None
            stem: Optional[str] = None
            if name.endswith("_summary_confidences.json"):
                role = "summary"
                stem = name[: -len("_summary_confidences.json")]
            elif name.endswith("_confidences.json"):
                role = "full_detail"
                stem = name[: -len("_confidences.json")]
            elif name.startswith("confidence_") and name.endswith(".json"):
                role = "summary"
                stem = name[len("confidence_") : -len(".json")]
            elif cand.suffix.lower() in {".pdb", ".cif", ".mmcif"}:
                role = "coordinates"
                stem = cand.stem
            else:
                continue
            m = _BOLTZ2_MODEL_STEM_RE.fullmatch(stem)
            if m is None:
                continue
            src, idx_str = m.group(1), m.group(2)
            key = (rel_dir, stem)
            grp = staged_groups.setdefault(key, {
                "source": src,
                "sample_id": stem,
                "model_index": int(idx_str),
                "rel_dir": rel_dir,
                "roles": {},
            })
            grp["roles"][role] = cand
        by_source_entries: dict[str, list[dict[str, Any]]] = {}
        for grp in staged_groups.values():
            roles = grp["roles"]
            is_cf = "full_detail" in roles or any(
                p.name.endswith("_summary_confidences.json") for p in roles.values()
            )
            req_roles = ("coordinates", "full_detail", "summary") if is_cf else ("coordinates", "summary")
            present = [r for r in req_roles if r in roles]
            missing = [r for r in req_roles if r not in roles]
            coord_sha = None
            if "coordinates" in roles:
                try:
                    coord_sha = hashlib.sha256(roles["coordinates"].read_bytes()).hexdigest()
                except OSError:
                    coord_sha = None
            by_source_entries.setdefault(grp["source"], []).append({
                "sample_id": grp["sample_id"],
                "model_index": grp["model_index"],
                "rel_dir": grp["rel_dir"],
                "present_roles": present,
                "missing_roles": missing,
                "coord_sha": coord_sha,
            })
        for src, ents in sorted(by_source_entries.items()):
            sources_map[src] = _reconcile_staged_boltz2_source(
                src,
                ents,
                expected_samples=req_samples,
                expected_seeds=req_seeds,
            )
        if not sources_map:
            # Raw cf-af3 Boltz2 fallback (e.g. *_sample<K>.pdb/.cif without adapter sidecar).
            from scripts.run_cf_boltz2_adapter import account_cf_af3_samples
            raw_sources: dict[str, tuple[Path, str]] = {}
            raw_re = re.compile(r"^(.+?)(?:_seed\d+)?_sample\d+(?:_(?:summary_confidences|confidences)\.json|\.(pdb|cif))\Z")
            for cand in sorted(output_root.rglob("*")):
                if cand.is_symlink() or not cand.is_file():
                    continue
                rm = raw_re.fullmatch(cand.name)
                if rm is None:
                    continue
                src_name = rm.group(1)
                ext_found = rm.group(2) or "pdb"
                raw_dir = cand.parent.parent if re.fullmatch(r"seed_\d+", cand.parent.name) else cand.parent
                prev = raw_sources.get(src_name)
                if prev is None or (prev[1] == "pdb" and rm.group(2) is not None):
                    raw_sources[src_name] = (raw_dir, ext_found)
            for src_name, (raw_dir, ext_found) in sorted(raw_sources.items()):
                acc = account_cf_af3_samples(
                    raw_dir,
                    src_name,
                    ext_found,
                    expected_samples=req_samples,
                    expected_seeds=req_seeds,
                )
                sources_map[src_name] = {k: v for k, v in acc.items() if k != "rank_eligible"}

    # Include any expected sources declared by boltz_launch_authority that emitted zero files.
    if req_sources:
        from scripts.run_cf_boltz2_adapter import build_expected_boltz2_identities
        for src in req_sources:
            if src not in sources_map:
                exp_info = build_expected_boltz2_identities(
                    source=src,
                    diffusion_samples=req_samples,
                    seeds=req_seeds,
                )
                exp_known = bool(exp_info["expectation_known"])
                exp_ids = exp_info["expected_identities"]
                sources_map[src] = {
                    "schema_name": "boltz2_sample_accounting",
                    "schema_version": 1,
                    "source": src,
                    "expectation_known": exp_known,
                    "expected_count": exp_info["expected_count"],
                    "expected_samples_per_seed": exp_info["expected_samples_per_seed"],
                    "expected_seeds": exp_info["expected_seeds"],
                    "expected_identities": exp_ids,
                    "observed_identities": [],
                    "observed_occurrence_count": 0,
                    "unique_observed_count": 0,
                    "totals_match_expected": (0 == exp_info["expected_count"]) if exp_known else None,
                    "set_matches_expected": False if exp_known else None,
                    "anomalies_detected": True,
                    "accounting_status": "incomplete" if exp_known else "unknown_expectation_with_anomalies",
                    "missing_expected": list(exp_ids or []),
                    "incomplete_roles": [],
                    "extras": [],
                    "duplicate_occurrences": [],
                    "repeated_seed_labels": list(exp_info["request_repeated_seeds"]),
                    "rank_eligible_ids": [],
                    "rank_ineligible": [],
                    "ranked_samples": [],
                }

    if not sources_map:
        return None

    all_known = all(bool(v.get("expectation_known")) for v in sources_map.values())
    total_expected = (
        sum(int(v["expected_count"]) for v in sources_map.values())
        if all_known
        else None
    )
    total_observed_occ = sum(int(v.get("observed_occurrence_count", 0)) for v in sources_map.values())
    total_unique_obs = sum(int(v.get("unique_observed_count", 0)) for v in sources_map.values())
    missing_expected: list[str] = []
    incomplete_roles: list[dict[str, Any]] = []
    extras: list[str] = []
    duplicate_occurrences: list[dict[str, Any]] = []
    repeated_seed_labels: list[dict[str, Any]] = []
    rank_eligible_ids: list[str] = []
    rank_ineligible: list[dict[str, Any]] = []
    ranked_samples: list[dict[str, Any]] = []
    for src, rec in sorted(sources_map.items()):
        missing_expected.extend(rec.get("missing_expected") or [])
        incomplete_roles.extend(rec.get("incomplete_roles") or [])
        extras.extend(rec.get("extras") or [])
        duplicate_occurrences.extend(rec.get("duplicate_occurrences") or [])
        repeated_seed_labels.extend(rec.get("repeated_seed_labels") or [])
        rank_eligible_ids.extend(rec.get("rank_eligible_ids") or [])
        rank_ineligible.extend(rec.get("rank_ineligible") or [])
        for r in rec.get("ranked_samples") or []:
            ranked_samples.append({"source": src, **r})

    anomalies_detected = bool(
        conflicting_sidecars
        or any(bool(v.get("anomalies_detected")) for v in sources_map.values())
    )
    if not all_known:
        agg_status = "unknown_expectation_with_anomalies" if anomalies_detected else "unknown_expectation"
        totals_match = None
        set_matches = None
    else:
        totals_match = total_observed_occ == total_expected
        set_matches = (
            not anomalies_detected
            and all(bool(v.get("set_matches_expected")) for v in sources_map.values())
        )
        if set_matches:
            agg_status = "complete"
        elif rank_eligible_ids:
            agg_status = "partial"
        else:
            agg_status = "incomplete"

    return {
        "schema_name": "boltz2_sample_accounting",
        "schema_version": 1,
        "job_id": str(job.id) if job is not None else None,
        "expectation_known": all_known,
        "expected_samples_per_seed": req_samples,
        "expected_seeds": req_seeds,
        "expected_count": total_expected,
        "observed_occurrence_count": total_observed_occ,
        "unique_observed_count": total_unique_obs,
        "rank_eligible_count": len(rank_eligible_ids),
        "persisted_design_count": len(designs),
        "persisted_design_names": sorted(str(d.name) for d in designs),
        "totals_match_expected": totals_match,
        "set_matches_expected": set_matches,
        "anomalies_detected": anomalies_detected,
        "accounting_status": agg_status,
        "conflicting_sidecars": conflicting_sidecars,
        "missing_expected": missing_expected,
        "incomplete_roles": incomplete_roles,
        "extras": extras,
        "duplicate_occurrences": duplicate_occurrences,
        "repeated_seed_labels": repeated_seed_labels,
        "rank_eligible_ids": rank_eligible_ids,
        "rank_ineligible": rank_ineligible,
        "ranked_samples": ranked_samples,
        "sources": sources_map,
    }


async def _attach_boltz2_sample_accounting(
    job: Optional[Job],
    output_root: Path,
    session: AsyncSession,
    *,
    job_id: Optional[str] = None,
) -> Optional[dict[str, Any]]:
    if job is None and job_id:
        job = await session.get(Job, job_id)
    if not _is_boltz2_accounting_job(job) or job is None:
        return None
    await session.flush()
    designs = list((await session.execute(
        select(Design).where(Design.job_id == str(job.id), Design.source_stage.is_(None))
    )).scalars())
    accounting = reconcile_boltz2_sample_accounting(job, output_root, designs=designs)
    if accounting is None:
        return None
    job.provenance = {**(job.provenance or {}), BOLTZ2_SAMPLE_ACCOUNTING_KEY: accounting}
    flag_modified(job, "provenance")
    return accounting


async def _publish_primary_results(
    job_id: str,
    job: Optional[Job],
    output_dir: str,
    session: AsyncSession,
    epitope_residues: Optional[list],
    closeout: Optional[dict],
) -> int:
    """Primary import, Protenix binding, flush, then the antibody closeout stamp.

    The caller reads the closeout and owns commit, savepoint and rollback.
    """
    model_id = str(job.model_id or "").strip().lower() if job else ""
    # Native primary owners publish full scientific projections first.
    count = await _ingest_job_results(
        job_id, output_dir, session, epitope_residues,
    )
    if model_id == "protenix" and job is not None:
        output_path = _resolve_ingester_output_dir(output_dir)
        await _ingest_protenix_primary_publications(job, output_path, session)
    job_params = job.params if (job is not None and isinstance(job.params, dict)) else {}
    is_opendde_job = (
        model_id == "opendde"
        or str(job_params.get("generator") or "").strip().lower() == "opendde_co"
        or str(job_params.get("pcad_backend") or "").strip().lower() == "opendde_co"
    )
    if is_opendde_job and job is not None:
        output_path = _resolve_ingester_output_dir(output_dir)
        await _ingest_opendde_primary_publications(job, output_path, session)
    resolved_output_path = _resolve_ingester_output_dir(output_dir)
    await _finalize_ingested_designs(
        session,
        job_id,
        job=job,
        output_path=resolved_output_path,
    )
    await _attach_boltz2_sample_accounting(job, resolved_output_path, session)
    await session.flush()
    if closeout is not None and job is not None:
        job.provenance = {**(job.provenance or {}),
                          "antibody_pipeline_result": closeout}
    return count


async def ingest_job_results(
    job_id: str,
    output_dir: str,
    session: AsyncSession,
    epitope_residues: Optional[list] = None,
    *,
    commit: bool = True,
) -> int:
    """Import native results, or join a caller-owned transaction.

    With commit=False the caller owns both commit and rollback, including after
    partial writes.
    """
    session.info.setdefault("protein_design_primary_prevalidated", set()).discard(job_id)
    current_job = None
    try:
        with session.no_autoflush:
            current_job = await session.get(Job, job_id)
        model_id = str(current_job.model_id or "").strip().lower() if current_job else ""
        # Bind native full-root aggregate evidence before any candidate mutation.
        # Interactive stage publications legitimately have no closeout yet.
        closeout = None
        if current_job is not None:
            from services.result_contracts import antibody_pipeline_closeout
            native_root = _resolve_ingester_output_dir(output_dir)
            closeout = antibody_pipeline_closeout(current_job, native_root)
        count = await _publish_primary_results(
            job_id, current_job, output_dir, session, epitope_residues, closeout,
        )
        if commit:
            await session.commit()
        else:
            await session.flush()
        return count
    except Exception:
        session.info.setdefault("protein_design_primary_prevalidated", set()).discard(job_id)
        if commit:
            await session.rollback()
        raise


async def _ingest_job_results(
    job_id: str,
    output_dir: str,
    session: AsyncSession,
    epitope_residues: Optional[list] = None,
) -> int:
    """
    Parse pipeline outputs and populate Design table.
    
    Args:
        job_id: The job ID to associate designs with
        output_dir: Path to the job's output directory (e.g., legacy bms_results/job_xxx)
        session: Async database session
        epitope_residues: Optional list of epitope residues (e.g., ["A111", "A112"])
            for calculating contact metrics
        
    Returns:
        Number of designs ingested
    """
    # Resolve relative or legacy paths using active storage root
    output_path = _resolve_ingester_output_dir(output_dir)

    with session.no_autoflush:
        job_result = await session.execute(select(Job).where(Job.id == job_id))
        current_job = job_result.scalar_one_or_none()
    from services.rfd4_proteina_results import has_native_publication, publish_native_generation
    if current_job is not None and has_native_publication(current_job, output_path):
        await publish_native_generation(session, current_job, output_path)
        return 0  # Native documents/observations are not synthetic Designs.
    if current_job is not None and current_job.model_id == "nanopore":
        # NGS products are read by their native package/domain owners. A protein
        # CSV/PDB scan can manufacture Designs from unrelated native sidecars.
        return 0
    if current_job is not None:
        from services.result_state_integrity import _sequence_native_publication_owner
        native_owner = _sequence_native_publication_owner(current_job)
        if native_owner is not None:
            return await native_owner.publish_native_results(current_job, output_path, session)
    if current_job is not None and current_job.model_id in {"binder_refinement", "caliby_binder"}:
        # These leaves publish generator sidecars in their collected terminal root,
        # not an all_designs.csv. Never import their inputs or intermediate stages.
        return await ingest_loose_files(job_id, output_path, session, current_job, commit=False)
    if current_job is not None and current_job.model_id == "ppiflow":
        from services.ppiflow_generation import MODES, publish_generation_results
        if current_job.mode in MODES:
            return await publish_generation_results(current_job, output_path, session, commit=False)
    if current_job is not None and current_job.model_id == "bindcraft2":
        from services.bindcraft2_publication import publish_native_results
        return await publish_native_results(current_job, output_path, session, commit=False)
    if current_job is not None and current_job.model_id == "esmfold2" and current_job.mode == "blind_pose":
        from services.binder_blind_pose_selected import publish_selected
        await publish_selected(current_job, output_path, session)
        return 0
    if current_job is not None and current_job.model_id == 'ligandmpnn' and current_job.mode == 'interface_context':
        from services.ligandmpnn_interface_publication import publish_selected
        await publish_selected(current_job, output_path, session)
        return 0
    if _is_esmfold2_job(current_job):
        from services.core_protein_scientific_contract import revision_for_job
        if revision_for_job(current_job) == 1:
            return await ingest_esmfold2_results(
                job_id, output_path, session, current_job, commit=False, remove_stage_reviews=True,
            )

    if current_job and current_job.model_id in {'boltzgen', 'boltzgen_child'}:
        from services.core_protein_scientific_contract import revision_for_job
        if revision_for_job(current_job) == 1:
            from services.boltzgen_candidate_publication import ingest
            return await ingest(current_job, output_path, session, commit=False)

    # Preserve specialized terminal owners above; ordinary marked Boltz must
    # validate its entire declared publication before generic cleanup/autoflush.
    if current_job and current_job.model_id == 'boltz2' and current_job.mode in {'predict', 'complex'}:
        from services.core_protein_scientific_contract import revision_for_job
        if revision_for_job(current_job) == 1:
            from services.boltz_scientific_persistence import ingest_verified_boltz
            return await ingest_verified_boltz(current_job, output_path, session, commit=False)

    if not output_path.exists():
        print(f"[Ingester] Output dir not found: {output_path}")
        return 0

    job_result = await session.execute(select(Job).where(Job.id == job_id))
    current_job = job_result.scalar_one_or_none()
    if current_job and str(current_job.model_id or "") == "conformational_mapping":
        from .conformational_mapping.persistence import ConformationalPersistenceError
        cm_request = (await session.execute(select(ConformationalMappingRequest).where(
            ConformationalMappingRequest.job_id == str(current_job.id),
        ))).scalar_one_or_none()
        if cm_request is None:
            raise ConformationalPersistenceError("canonical job has no typed request record")
        if str(cm_request.job_id) != str(current_job.id):
            raise ConformationalPersistenceError(
                "canonical typed request is not bound to the current job attempt"
            )
        backend_directory = {
            "protenix_v2_ensemble": "canonical_protenix",
            "opendde_v2_ensemble": "canonical_opendde",
            "bioemu2_ensemble": "canonical_bioemu2",
            "confornets": "canonical_confornets",
            "external_import": "canonical_import",
        }.get(cm_request.backend)
        if backend_directory is None:
            raise ConformationalPersistenceError("canonical request backend is unknown")
        exact_roots = (
            output_path / "final" / "conformational_mapping" / backend_directory / "canonical_result",
            output_path / "final" / "conformational_mapping" / backend_directory,
            output_path / backend_directory / "canonical_result",
            output_path / backend_directory,
        )
        result_root = next((path for path in exact_roots if path.is_dir()), None)
        if result_root is None:
            raise ConformationalPersistenceError("canonical result root is absent")
        try:
            ensemble = json.loads((result_root / "cm_ensemble_v1.json").read_text(encoding="utf-8"))
            native = json.loads((result_root / "cm_native_artifacts_v1.json").read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as exc:
            raise ConformationalPersistenceError(f"canonical manifest is missing or malformed: {exc}") from exc
        bundle: Dict[str, Any] = {
            "cm_ensemble_v1": ensemble,
            "cm_native_artifacts_v1": native,
        }
        derived_path = result_root / "cm_derived_index_v1.json"
        if not derived_path.is_file() or derived_path.is_symlink():
            raise ConformationalPersistenceError("canonical derived index is absent or unsafe")
        if derived_path.is_file() and not derived_path.is_symlink():
            try:
                loaded_index = json.loads(derived_path.read_text(encoding="utf-8"))
                if not isinstance(loaded_index, dict):
                    raise ConformationalPersistenceError("canonical derived index must be an object")
                derived = dict(loaded_index)
                supplied = derived.pop("index_sha256")
                from .conformational_mapping.contracts import canonical_sha256

                if supplied != canonical_sha256(derived):
                    raise ConformationalPersistenceError("canonical derived index hash mismatch")
                if derived.get("request_id") != cm_request.request_id:
                    raise ConformationalPersistenceError("canonical derived index request mismatch")
                required_index_fields = {
                    "schema_name", "schema_version", "request_id", "source_ensemble_sha256",
                    "records", "analysis", "lineage", "support", "missingness", "resampling",
                    "structure_maps", "landscapes",
                }
                allowed_index_fields = required_index_fields | {"state_landscape_analyses", "frustratometer_summary"}
                if (
                    not required_index_fields.issubset(derived)
                    or set(derived) - allowed_index_fields
                ):
                    raise ConformationalPersistenceError("canonical derived index fields are incomplete or unknown")
                if derived["schema_name"] != "cm_derived_index" or derived["schema_version"] != 1:
                    raise ConformationalPersistenceError("canonical derived index schema is unsupported")
                if derived["source_ensemble_sha256"] != canonical_sha256(ensemble):
                    raise ConformationalPersistenceError("canonical derived index ensemble hash mismatch")
                records = derived["records"]
                if not isinstance(records, list):
                    raise ConformationalPersistenceError("canonical derived file records must be an array")
                seen_derived_paths: set[str] = set()
                for item in records:
                    if not isinstance(item, dict) or set(item) != {
                        "relative_path", "sha256", "bytes", "semantic_role", "candidate_id"
                    }:
                        raise ConformationalPersistenceError("canonical derived file record is malformed")
                    relative = Path(str(item["relative_path"]))
                    relative_text = relative.as_posix()
                    if (
                        relative.is_absolute() or relative_text != str(item["relative_path"])
                        or any(part in {"", ".", ".."} for part in relative.parts)
                        or "\\" in str(item["relative_path"])
                        or relative_text in seen_derived_paths
                    ):
                        raise ConformationalPersistenceError("canonical derived path is unsafe")
                    seen_derived_paths.add(relative_text)
                    artifact = (result_root / relative).resolve(strict=True)
                    artifact.relative_to(result_root.resolve())
                    if artifact.is_symlink() or not artifact.is_file():
                        raise ConformationalPersistenceError("canonical derived artifact is unsafe")
                    digest = hashlib.sha256(artifact.read_bytes()).hexdigest()
                    if digest != item["sha256"] or artifact.stat().st_size != item["bytes"]:
                        raise ConformationalPersistenceError("canonical derived artifact identity mismatch")
                bundle["cm_structure_maps"] = derived.get("structure_maps", [])
                bundle["cm_frustration_landscapes"] = derived.get("landscapes", [])
                bundle["cm_analysis_v1"] = derived.get("analysis")
                bundle["cm_state_landscape_analyses"] = derived.get("state_landscape_analyses")
                bundle["cm_lineage"] = derived.get("lineage")
                bundle["cm_support"] = derived.get("support")
                bundle["cm_missingness"] = derived.get("missingness")
                bundle["cm_resampling_v1"] = derived.get("resampling")
                if derived.get("frustratometer_summary") is not None:
                    bundle["cm_frustratometer_summary_v1"] = derived["frustratometer_summary"]
                if bundle.get("cm_analysis_v1") is None:
                    bundle.pop("cm_analysis_v1", None)
                if bundle.get("cm_support") is None:
                    bundle.pop("cm_support", None)
                if bundle.get("cm_missingness") is None:
                    bundle.pop("cm_missingness", None)
                bundle["cm_derived_files"] = records
            except (OSError, KeyError, TypeError, json.JSONDecodeError) as exc:
                raise ConformationalPersistenceError(
                    f"canonical derived index is malformed: {exc}"
                ) from exc
        existing_cm_analysis = bundle.get("cm_analysis_v1")
        if (
            isinstance(existing_cm_analysis, dict)
            and existing_cm_analysis.get("stats_status") == "unavailable"
            and not (existing_cm_analysis.get("pair_ledger") or [])
        ):
            try:
                from starlette.concurrency import run_in_threadpool
                from .conformational_mapping.analysis import refresh_cm_analysis_on_controller

                landscapes_list = bundle.get("cm_frustration_landscapes") or []
                landscapes_map = {
                    str(item["candidate_id"]): item
                    for item in landscapes_list
                    if isinstance(item, dict) and item.get("candidate_id")
                }
                cm_policy = (cm_request.request_json or {}).get("analysis_policy") or existing_cm_analysis.get("ranking_policy")
                frustra_summary = bundle.get("cm_frustratometer_summary_v1")
                scored_ids: list[str] | None = None
                if isinstance(frustra_summary, Mapping) and frustra_summary.get("status") == "partial":
                    raw_scored = frustra_summary.get("scored_candidate_ids")
                    if isinstance(raw_scored, list) and raw_scored:
                        scored_ids = [str(cid) for cid in raw_scored]
                if landscapes_map and isinstance(cm_policy, dict):
                    refreshed_analysis, refreshed_support, refreshed_missingness = await run_in_threadpool(
                        lambda: refresh_cm_analysis_on_controller(
                            request_id=str(cm_request.request_id),
                            ensemble=ensemble,
                            landscapes_by_candidate=landscapes_map,
                            policy=cm_policy,
                            existing_analysis=existing_cm_analysis,
                            scored_candidate_ids=scored_ids,
                        )
                    )
                    if refreshed_analysis.get("stats_status") == "available":
                        bundle["cm_analysis_v1"] = refreshed_analysis
                        bundle["cm_support"] = refreshed_support
                        bundle["cm_missingness"] = refreshed_missingness
            except Exception:
                pass
        await _persist_cm_bundle_atomically(
            session,
            cm_request,
            bundle=bundle,
            result_root=result_root,
            commit=False,
        )
        if cm_request.backend == "confornets":
            from .conformational_mapping.confornets_mds import ingest_confornets_mds_for_job

            await ingest_confornets_mds_for_job(
                session,
                current_job,
                result_root=result_root,
                output_path=output_path,
            )
        if cm_request.backend == "bioemu2_ensemble":
            from .conformational_mapping.bioemu2_mds import ingest_bioemu2_mds_for_job
            from .conformational_mapping.bioemu2_convergence import ingest_bioemu2_convergence_for_job

            try:
                async with session.begin_nested():
                    await ingest_bioemu2_mds_for_job(
                        session,
                        current_job,
                        request_id=str(cm_request.request_id),
                        result_root=result_root,
                    )
            except Exception as exc:
                print(
                    f"[Ingester] BioEmu2 optional MDS ingestion failed for job {current_job.id}: {exc}"
                )
            req_bioemu2 = (cm_request.request_json or {}).get("bioemu2")
            req_prop = req_bioemu2.get("propagation") if isinstance(req_bioemu2, Mapping) else None
            is_bioemu2_rollout = (
                isinstance(req_bioemu2, Mapping)
                and req_bioemu2.get("sampling_kind") == "propagation"
                and isinstance(req_prop, Mapping)
                and req_prop.get("propagation_mode") == "rollout"
            )
            if is_bioemu2_rollout:
                try:
                    async with session.begin_nested():
                        await ingest_bioemu2_convergence_for_job(
                            session,
                            current_job,
                            request_id=str(cm_request.request_id),
                            result_root=result_root,
                        )
                except Exception as exc:
                    print(
                        f"[Ingester] BioEmu2 optional rollout convergence ingestion failed for job {current_job.id}: {exc}"
                    )
        return len(ensemble["candidates"])
    # These newly connected public callers have one native, byte-bound
    # sequence-only collection. Do not treat preparation files, retained raw
    # samples, rejected candidates or unrelated confidence JSONs as results.
    from scripts.sequence_design_results import MODES as public_sequence_modes
    if current_job.mode in public_sequence_modes.get(current_job.model_id, set()):
        return await _ingest_public_sequence_results(current_job, output_path, session)

    job_context = _job_stage_context(current_job)
    lineage_cache: Dict[str, Optional[Design]] = {}
    
    csv_path = output_path / "results" / "all_designs.csv"
    
    if not csv_path.exists():
        print(f"[Ingester] No all_designs.csv found at {csv_path}")
        # Proceed to try other methods if CSV missing
    else:
        # Check if designs already ingested for this job (only if we have a CSV to potentially dupe against? 
        # Actually logic for dupe check is before extraction.
        pass
    
    # Extract PDB files from tar.gz archives
    extract_pdb_files(output_path)
    
    designs_created = 0

    canonical_metadata: dict[str, dict[str, Any]] = {}
    canonical_physical_paths: dict[str, str] = {}
    if csv_path.exists():
        try:
            canonical_preflight = _prevalidate_published_protein_design_metadata(
                output_path,
                parent_job_id=str(current_job.id),
            )
        except CanonicalPublicationError:
            await session.rollback()
            raise
        if canonical_preflight is not None:
            canonical_metadata, canonical_physical_paths = canonical_preflight

    # Stage-review rows are ephemeral parent-review artifacts. Remove them before
    # real final-stage ingestion so completed jobs don't double-count review rows.
    from metric_models import delete_design_metrics_for_design_ids
    _ephemeral_review_ids = [
        str(r) for r in (await session.execute(
            select(Design.id).where(
                Design.job_id == job_id,
                Design.source_stage.is_not(None),
            )
        )).scalars().all() if r
    ]
    if _ephemeral_review_ids:
        await delete_design_metrics_for_design_ids(session, _ephemeral_review_ids)
    await session.execute(
        delete(Design).where(
            Design.job_id == job_id,
            Design.source_stage.is_not(None),
        )
    )

    if _is_esmfold2_job(current_job):
        return await ingest_esmfold2_results(job_id, output_path, session, current_job, commit=False)

    # Only try to process CSV if it exists
    if csv_path.exists():
        # Check if designs already ingested for this job
        existing = await session.execute(
            select(Design).where(
                Design.job_id == job_id,
                Design.source_stage.is_(None),
            ).limit(1)
        )
        if existing.scalar_one_or_none():
            if canonical_metadata:
                await _validate_protein_design_primary_rows(
                    session, job_id, canonical_metadata, canonical_physical_paths,
                )
            print(f"[Ingester] Designs already ingested for job {job_id}")
            return 0
        
        try:
            with open(csv_path, 'r') as f:
                reader = csv.DictReader(f)
                rows_to_ingest = (
                    list(canonical_metadata.values())
                    if canonical_metadata
                    else reader
                )

                for row in rows_to_ingest:
                    # Map CSV columns to Design fields
                    design_name = row.get('description', f'design_{designs_created}')
                    canonical_design_id = (
                        str(row.get("candidate_id") or "") if canonical_metadata else ""
                    )
                    structure_path_str = canonical_physical_paths.get(canonical_design_id)
                    if structure_path_str is None:
                        structure_path_str = find_pdb_path(
                            output_path,
                            design_name,
                            producer_output_key=row.get("producer_output_key"),
                            producer_artifact_sha256=row.get("producer_artifact_sha256"),
                        )
                    structure_path = Path(structure_path_str) if structure_path_str else None
                    structure_cdr_lengths = _parse_hlt_cdr_lengths(structure_path)
                    fam_json_path = _find_fampnn_sidecar_path(structure_path, output_path) if structure_path else None
                    fam_payload = _load_json_payload(fam_json_path) if fam_json_path else None
                    fam_metrics = _extract_fampnn_metrics(fam_payload, structure_path,
                        allow_structure_psce=job_context.get("stage_family") == "fampnn")
                    fampnn_record = _build_fampnn_payload(fam_payload, fam_metrics)
                    canonical_row = canonical_metadata.get(canonical_design_id)
                    strict_projection: dict[str, Any] = {}
                    if canonical_row is not None:
                        for design_field, csv_fields in _PROTEIN_DESIGN_INTEGER_PROJECTIONS:
                            strict_projection[design_field] = _first_present_metadata_value(
                                canonical_row, csv_fields
                            )
                        for design_field, csv_fields, _allow_negative in _PROTEIN_DESIGN_FLOAT_PROJECTIONS:
                            strict_projection[design_field] = _first_present_metadata_value(
                                canonical_row, csv_fields
                            )
                    row_mpnn_score = (
                        strict_projection["mpnn_score"]
                        if canonical_row is not None
                        else safe_float(row.get('seq_mpnn_score'))
                    )
                    row_fampnn_psce = (
                        strict_projection["fampnn_psce"]
                        if canonical_row is not None
                        else safe_float(row.get('seq_fampnn_psce'))
                    )
                    lineage = await _resolve_parent_design_lineage(
                        session,
                        job_context,
                        design_name,
                        cache=lineage_cache,
                        structure_path=structure_path,
                        source_identity=row,
                    )
                    design_provenance = {
                        **job_context.get("provenance", {}),
                        "artifact_group": "rfantibody",
                        "structure_path": str(structure_path) if structure_path else None,
                    }
                    if lineage.get("source_design_name"):
                        design_provenance["source_design_name"] = lineage["source_design_name"]
                    if lineage.get("source_pdb_path"):
                        design_provenance["source_pdb_path"] = lineage["source_pdb_path"]
                    if fampnn_record:
                        design_provenance["fampnn"] = fampnn_record

                    design_id = _canonical_protein_design_row_id(
                        row,
                        parent_job_id=str(current_job.id),
                    ) or str(uuid.uuid4())
                    design = Design(
                        id=design_id,
                        producer_model_id=_fampnn_producer_identity(fam_payload, structure_path),
                        job_id=job_id,
                        name=design_name,
                        pdb_path=_portable_design_path(structure_path) if structure_path else None,
                        json_path=_portable_design_path(fam_json_path) if fam_json_path and fam_json_path.exists() else None,
                        
                        # Backbone grouping
                        backbone_id=parse_backbone_id(design_name),
                        
                        # Structural metrics (predicted structures)
                        num_helices=(strict_projection["num_helices"] if canonical_row is not None else safe_int(row.get('pr_helices'))),
                        num_strands=(strict_projection["num_strands"] if canonical_row is not None else safe_int(row.get('pr_strands'))),
                        rog=(strict_projection["rog"] if canonical_row is not None else safe_float(row.get('pr_RoG'))),
                        # Backbone metrics
                        rfd_rog=(strict_projection["rfd_rog"] if canonical_row is not None else safe_float(row.get('rfd_RoG'))),
                        
                        # Sequence design metrics
                        mpnn_score=(row_mpnn_score if canonical_row is not None or row_mpnn_score is not None else fam_metrics.get("mpnn_score")),
                        fampnn_psce=(row_fampnn_psce if canonical_row is not None or row_fampnn_psce is not None else fam_metrics.get("avg_psce")),
                        binder_length=fam_metrics.get("binder_length"),
                        
                        # Structure prediction metrics (AF2/Boltz)
                        plddt_overall=(strict_projection["plddt_overall"] if canonical_row is not None else safe_float(row.get('pr_plddt') or row.get('plddt'))),
                        plddt_binder=(strict_projection["plddt_binder"] if canonical_row is not None else safe_float(row.get('pr_plddt_binder'))),
                        plddt_target=(strict_projection["plddt_target"] if canonical_row is not None else safe_float(row.get('pr_plddt_target'))),
                        pae_interaction=(strict_projection["pae_interaction"] if canonical_row is not None else safe_float(row.get('pr_pae_interaction'))),
                        pae_overall=(strict_projection["pae_overall"] if canonical_row is not None else safe_float(row.get('pr_pae') or row.get('pae'))),
                        rmsd_overall=(strict_projection["rmsd_overall"] if canonical_row is not None else safe_float(row.get('pr_rmsd'))),
                        rmsd_binder=(strict_projection["rmsd_binder"] if canonical_row is not None else safe_float(row.get('pr_rmsd_binder'))),
                        cdr_h1_length=structure_cdr_lengths.get("H1"),
                        cdr_h2_length=structure_cdr_lengths.get("H2"),
                        cdr_h3_length=structure_cdr_lengths.get("H3"),
                        cdr_l1_length=structure_cdr_lengths.get("L1"),
                        cdr_l2_length=structure_cdr_lengths.get("L2"),
                        cdr_l3_length=structure_cdr_lengths.get("L3"),
                        
                        # Boltz-2 specific
                        conf_score=(strict_projection["conf_score"] if canonical_row is not None else safe_float(row.get('conf_score'))),
                        ptm=(strict_projection["ptm"] if canonical_row is not None else safe_float(row.get('ptm'))),
                        
                        # User annotations (defaults)
                        is_favorite=False,
                        notes=None,
                        
                        created_at=datetime.utcnow()
                    )

                    combined_confidence: Dict[str, Any] = {}
                    if fampnn_record:
                        combined_confidence["fampnn"] = fampnn_record
                    if combined_confidence:
                        design.confidence_metrics = combined_confidence
                    lineage = await _resolve_parent_design_lineage(
                        session,
                        job_context,
                        design.name,
                        cache=lineage_cache,
                    )
                    for field_name, field_value in _design_lineage_fields(
                        job_context,
                        lineage,
                        producer_job=current_job,
                        producer_payload=fam_payload,
                    ).items():
                        setattr(design, field_name, field_value)
                    design.stage_family = job_context.get("stage_family")
                    design.stage_mode = job_context.get("stage_mode")
                    design.selected_loop_scope = job_context.get("selected_loop_scope")
                    design.provenance = design_provenance
                    _inherit_source_design_metrics(
                        design,
                        lineage.get("source_design"),
                        structure_path=structure_path,
                    )
                    if canonical_row is not None:
                        _enrich_protein_design_from_metadata(design, canonical_row)
                        _assert_protein_design_metadata_replay(design, canonical_row)
                    
                    session.add(design)
                    designs_created += 1
            
            print(f"[Ingester] Ingested {designs_created} designs for job {job_id}")
            
        except CanonicalPublicationError:
            await session.rollback()
            raise
        except Exception as e:
            print(f"[Ingester] Error ingesting results: {e}")
            await session.rollback()
            raise
    
    if designs_created == 0 and str(current_job.mode or "").strip().lower() == "maturation_child":
        print(f"[Ingester] No CSV designs for maturation child {job_id}. Trying published PPIFlow results...")
        designs_created = await ingest_published_maturation_structures(job_id, output_path, session, current_job=current_job, commit=False)

    if designs_created == 0:
        print(f"[Ingester] No CSV designs for job {job_id}. Trying collected PPIFlow parent outputs...")
        designs_created = await ingest_collected_ppiflow_structures(job_id, output_path, session, current_job=current_job, commit=False)

    if designs_created == 0:
        print("[Ingester] No designs found in CSV or CSV missing. Trying loose files...")
        designs_created = await ingest_loose_files(job_id, output_path, session, current_job=current_job, commit=False)

    # Post-ingestion: Attach supplementary metrics from pipeline stages
    if designs_created > 0:
        await ingest_screening_data(job_id, output_path, session, commit=False)
        await ingest_maturation_data(job_id, output_path, session, commit=False)

    if canonical_metadata:
        await session.flush()
        await _validate_protein_design_primary_rows(
            session, job_id, canonical_metadata, canonical_physical_paths,
        )
    return designs_created


async def ingest_screening_data(
    job_id: str,
    output_path: Path,
    session: AsyncSession,
    *,
    commit: bool = True,
) -> int:
    """
    Backfill contact-distance metrics onto existing Design rows.

    Reads the ``rfantibody_screening_summary.csv`` produced by
    ``screen_rfantibody_backbones.py``.  Because the CSV design names
    correspond to the *original* RFA output filenames (e.g.
    ``001_<uuid>``) while the ingester stores designs under their
    *collected* names (e.g. ``job0_rfantibody_child_0``), exact name
    matching is tried first, then ordinal matching (sorted CSV rows →
    sorted designs that have no contact data yet).
    """
    from database import Job

    # ── Build lineage-aware job-ID set ───────────────────────────────────
    job_info = await session.execute(select(Job).where(Job.id == job_id))
    current_job = job_info.scalar_one_or_none()

    design_job_ids = [job_id]
    if current_job:
        if current_job.parent_job_id:
            design_job_ids.append(current_job.parent_job_id)
        if current_job.batch_id:
            batch_res = await session.execute(
                select(Job.id).where(Job.batch_id == current_job.batch_id)
            )
            design_job_ids.extend([row[0] for row in batch_res.all()])
        child_result = await session.execute(
            select(Job.id).where(Job.parent_job_id == job_id)
        )
        design_job_ids.extend([row[0] for row in child_result.all()])
        params_dict = _parse_job_params(current_job.params)
        if params_dict.get("iteration_source_job_id"):
            design_job_ids.append(params_dict["iteration_source_job_id"])
        if params_dict.get("iteration_source_root_job_id"):
            design_job_ids.append(params_dict["iteration_source_root_job_id"])
    design_job_ids = list(set(design_job_ids))

    # ── Locate screening CSV ─────────────────────────────────────────────
    search_dirs = [
        output_path / "collected" / "rfantibody_filtered",
        output_path / "run" / "rfantibody_screen",
        output_path,
    ]
    csv_path: Optional[Path] = None
    for d in search_dirs:
        candidate = d / "rfantibody_screening_summary.csv"
        if candidate.exists():
            csv_path = candidate
            break

    if csv_path is None:
        return 0

    print(f"[Ingester] Found RFA screening CSV at {csv_path}")

    # ── Load CSV rows ────────────────────────────────────────────────────
    csv_rows: list[dict] = []
    try:
        with open(csv_path, "r") as f:
            reader = csv.DictReader(f)
            for row in reader:
                ecc = safe_int(row.get("epitope_contact_count"))
                emd = safe_float(row.get("epitope_min_distance"))
                if ecc is not None or emd is not None:
                    csv_rows.append(row)
    except Exception as e:
        print(f"[Ingester] Error reading screening CSV {csv_path}: {e}")
        return 0

    if not csv_rows:
        return 0

    # ── Phase 1: exact name match ────────────────────────────────────────
    updated_count = 0
    unmatched_rows: list[dict] = []
    for row in csv_rows:
        design_name = row.get("design_name", "").strip()
        if not design_name:
            unmatched_rows.append(row)
            continue
        result = await session.execute(
            select(Design).where(
                Design.job_id.in_(design_job_ids),
                Design.name == design_name,
            )
        )
        design = result.scalars().first()
        if design:
            changed = _apply_screening_row(design, row)
            if changed:
                updated_count += 1
        else:
            unmatched_rows.append(row)

    # ── Phase 2: ordinal fallback for unmatched rows ─────────────────────
    if unmatched_rows:
        # Fetch ALL designs without contact data, sorted by name for
        # deterministic ordinal alignment with the CSV row order.
        result = await session.execute(
            select(Design).where(
                Design.job_id.in_(design_job_ids),
                Design.epitope_min_distance.is_(None),
            ).order_by(Design.name)
        )
        orphan_designs = result.scalars().all()

        if orphan_designs:
            print(f"[Ingester] Phase-2 ordinal match: {len(unmatched_rows)} CSV rows → {len(orphan_designs)} designs without contacts")
            for idx, row in enumerate(unmatched_rows):
                if idx >= len(orphan_designs):
                    break
                design = orphan_designs[idx]
                changed = _apply_screening_row(design, row)
                if changed:
                    updated_count += 1
                    print(f"[Ingester]   ordinal [{idx}] CSV '{row.get('design_name','')}' → DB '{design.name}': "
                          f"contacts={safe_int(row.get('epitope_contact_count'))}, "
                          f"min_dist={safe_float(row.get('epitope_min_distance'))}")

    if updated_count > 0 and commit:
        await session.commit()
        print(f"[Ingester] Updated {updated_count} designs with screening contact metrics")

    return updated_count


def _apply_screening_row(design: "Design", row: dict) -> bool:
    """Apply screening CSV fields to a Design. Returns True if anything changed."""
    changed = False
    ecc = safe_int(row.get("epitope_contact_count"))
    emd = safe_float(row.get("epitope_min_distance"))
    emad = safe_float(row.get("epitope_min_atom_distance"))
    tcc = safe_int(row.get("target_contact_count"))
    tmd = safe_float(row.get("target_min_distance"))
    tmad = safe_float(row.get("target_min_atom_distance"))
    screening_reason = row.get("screening_reason")
    if ecc is not None and design.epitope_contact_count is None:
        design.epitope_contact_count = ecc
        changed = True
    if emd is not None and design.epitope_min_distance is None:
        design.epitope_min_distance = emd
        changed = True
    if emad is not None and getattr(design, "epitope_min_atom_distance", None) is None:
        design.epitope_min_atom_distance = emad
        changed = True
    if row.get("epitope_nearest_antibody_residue") and getattr(design, "epitope_nearest_antibody_residue", None) is None:
        design.epitope_nearest_antibody_residue = str(row.get("epitope_nearest_antibody_residue"))
        changed = True
    if row.get("epitope_nearest_target_residue") and getattr(design, "epitope_nearest_target_residue", None) is None:
        design.epitope_nearest_target_residue = str(row.get("epitope_nearest_target_residue"))
        changed = True
    if row.get("epitope_nearest_antibody_atom") and getattr(design, "epitope_nearest_antibody_atom", None) is None:
        design.epitope_nearest_antibody_atom = str(row.get("epitope_nearest_antibody_atom"))
        changed = True
    if row.get("epitope_nearest_target_atom") and getattr(design, "epitope_nearest_target_atom", None) is None:
        design.epitope_nearest_target_atom = str(row.get("epitope_nearest_target_atom"))
        changed = True
    if row.get("epitope_mapping_mode") and getattr(design, "epitope_mapping_mode", None) is None:
        design.epitope_mapping_mode = str(row.get("epitope_mapping_mode"))
        changed = True
    ecd = safe_float(row.get("epitope_centroid_distance"))
    if ecd is not None and getattr(design, "epitope_centroid_distance", None) is None:
        design.epitope_centroid_distance = ecd
        changed = True
    if tcc is not None and design.target_contact_count is None:
        design.target_contact_count = tcc
        changed = True
    if tmd is not None and getattr(design, "target_min_distance", None) is None:
        design.target_min_distance = tmd
        changed = True
    if tmad is not None and getattr(design, "target_min_atom_distance", None) is None:
        design.target_min_atom_distance = tmad
        changed = True
    if row.get("target_nearest_antibody_residue") and getattr(design, "target_nearest_antibody_residue", None) is None:
        design.target_nearest_antibody_residue = str(row.get("target_nearest_antibody_residue"))
        changed = True
    if row.get("target_nearest_target_residue") and getattr(design, "target_nearest_target_residue", None) is None:
        design.target_nearest_target_residue = str(row.get("target_nearest_target_residue"))
        changed = True
    if row.get("target_nearest_antibody_atom") and getattr(design, "target_nearest_antibody_atom", None) is None:
        design.target_nearest_antibody_atom = str(row.get("target_nearest_antibody_atom"))
        changed = True
    if row.get("target_nearest_target_atom") and getattr(design, "target_nearest_target_atom", None) is None:
        design.target_nearest_target_atom = str(row.get("target_nearest_target_atom"))
        changed = True
    tcd = safe_float(row.get("target_centroid_distance"))
    if tcd is not None and getattr(design, "target_centroid_distance", None) is None:
        design.target_centroid_distance = tcd
        changed = True
    if row.get("detected_antibody_chains") and getattr(design, "detected_antibody_chains", None) is None:
        design.detected_antibody_chains = str(row.get("detected_antibody_chains"))
        changed = True
    if row.get("detected_target_chain") and getattr(design, "detected_target_chain", None) is None:
        design.detected_target_chain = str(row.get("detected_target_chain"))
        changed = True
    arc = safe_int(row.get("antibody_residue_count"))
    if arc is not None and getattr(design, "antibody_residue_count", None) is None:
        design.antibody_residue_count = arc
        changed = True
    trc = safe_int(row.get("target_residue_count"))
    if trc is not None and getattr(design, "target_residue_count", None) is None:
        design.target_residue_count = trc
        changed = True
    erc = safe_int(row.get("epitope_residue_count"))
    if erc is not None and getattr(design, "epitope_residue_count", None) is None:
        design.epitope_residue_count = erc
        changed = True
    passed_screen = row.get("passed_screen")
    if passed_screen not in (None, "") and getattr(design, "passed_screen", None) is None:
        design.passed_screen = str(passed_screen).strip().lower() == "true"
        changed = True
    hotspot_covered = safe_int(row.get("rfa_hotspot_covered_count"))
    if hotspot_covered is not None and getattr(design, "rfa_hotspot_covered_count", None) is None:
        design.rfa_hotspot_covered_count = hotspot_covered
        changed = True
    for json_key in ("rfa_loop_metrics", "rfa_hotspot_metrics"):
        value = row.get(json_key)
        if value and getattr(design, json_key, None) is None:
            if isinstance(value, str):
                try:
                    value = json.loads(value)
                except Exception:
                    pass
            setattr(design, json_key, value)
            changed = True
    if screening_reason and not design.screening_reason:
        design.screening_reason = str(screening_reason)
        changed = True
    return changed


def _apply_geometry_metrics(design: "Design", metrics: Dict[str, Any], *, overwrite: bool = True) -> bool:
    changed = False
    for field_name in _GEOMETRY_METRIC_FIELDS:
        if field_name not in metrics:
            continue
        new_value = metrics.get(field_name)
        if not overwrite and getattr(design, field_name, None) is not None:
            continue
        if getattr(design, field_name, None) != new_value:
            setattr(design, field_name, new_value)
            changed = True
    return changed


def _coerce_optional_float(value: Any) -> Optional[float]:
    if value in (None, "", [], {}, ()):
        return None
    try:
        numeric = float(value)
    except (TypeError, ValueError):
        return None
    return numeric if math.isfinite(numeric) else None


def _coerce_optional_int(value: Any) -> Optional[int]:
    if value in (None, "", [], {}, ()):
        return None
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def _coerce_optional_bool(value: Any) -> Optional[bool]:
    if value in (None, "", [], {}, ()):
        return None
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float)):
        return bool(value)
    if isinstance(value, str):
        lowered = value.strip().lower()
        if lowered in {"true", "1", "yes", "y", "passed"}:
            return True
        if lowered in {"false", "0", "no", "n", "failed"}:
            return False
    return None


def _verify_maturation_comparison_binding(design: "Design", job: "Job", score_data: Dict[str, Any]) -> None:
    """Verify existing producer sidecars against persisted candidate/source paths.

    Name matching locates a score, but is not comparison authority. Never use a
    score-supplied path or digest to select the reference or request to verify.
    """
    import hashlib

    if design.job_id != job.id:
        raise ValueError("comparison ingress requires the design's owning Job")
    if "comparisons" not in score_data:
        comparison_fields = (
            "rmsd_backbone", "selected_rmsd_backbone", "nonselected_rmsd_backbone",
            "primary_loop_rmsd", "comparison_request_sha256",
        )
        if any(score_data.get(key) is not None for key in comparison_fields):
            raise ValueError("maturation comparison evidence missing for full-domain metrics")
        return
    try:
        candidate_path = _resolve_design_path(design.pdb_path) or resolve_runtime_data_path(design.pdb_path)
        candidate = candidate_path.read_bytes()
        reference = (_resolve_design_path(design.source_pdb_path) or resolve_runtime_data_path(design.source_pdb_path)).read_bytes()
        request_bytes = Path(str(candidate_path) + ".comparison.json").read_bytes()
        request = canonical_json_loads(request_bytes)
    except (OSError, TypeError, ValueError) as exc:
        raise ValueError("missing or invalid maturation comparison binding artifacts") from exc
    if not isinstance(request, dict) or not isinstance(score_data["comparisons"], dict):
        raise ValueError("invalid maturation comparison binding")
    for role, snapshot in (("candidate", candidate), ("reference", reference)):
        digest = hashlib.sha256(snapshot).hexdigest()
        if score_data.get(role + "_sha256") != digest or request.get(role + "_sha256") != digest:
            raise ValueError(f"maturation comparison {role} identity mismatch")
    if score_data.get("comparison_request_sha256") != hashlib.sha256(request_bytes).hexdigest():
        raise ValueError("maturation comparison request identity mismatch")


def _apply_ppiflow_score_fields(design: "Design", score_data: Dict[str, Any]) -> bool:
    changed = False
    scalar_fields = {
        "maturation_delta_interface": _coerce_optional_float(score_data.get("delta_interface_score")),
        "maturation_interface_score": _coerce_optional_float(score_data.get("interface_score_matured") or score_data.get("interface_score_refined")),
        "maturation_rmsd": _coerce_optional_float(score_data.get("rmsd_backbone")),
        "maturation_selected_delta_interface": _coerce_optional_float(score_data.get("selected_delta_interface_score")),
        "maturation_selected_interface_score": _coerce_optional_float(score_data.get("selected_interface_score_matured")),
        "maturation_selected_rmsd": _coerce_optional_float(score_data.get("selected_rmsd_backbone")),
        "maturation_nonselected_rmsd": _coerce_optional_float(score_data.get("nonselected_rmsd_backbone")),
        "ppiflow_primary_loop": str(score_data.get("primary_loop")).strip() if score_data.get("primary_loop") not in (None, "") else None,
        "ppiflow_primary_loop_rmsd": _coerce_optional_float(score_data.get("primary_loop_rmsd")),
        "ppiflow_primary_loop_target_contact_delta": _coerce_optional_int(score_data.get("primary_loop_target_contact_delta")),
        "ppiflow_primary_loop_target_distance_delta": _coerce_optional_float(score_data.get("primary_loop_target_distance_delta")),
        "ppiflow_primary_loop_epitope_contact_delta": _coerce_optional_int(score_data.get("primary_loop_epitope_contact_delta")),
        "ppiflow_primary_loop_epitope_distance_delta": _coerce_optional_float(score_data.get("primary_loop_epitope_distance_delta")),
        "ppiflow_objective_mode": str(score_data.get("objective_mode")).strip().lower() if score_data.get("objective_mode") not in (None, "") else None,
        "ppiflow_objective_score": _coerce_optional_float(score_data.get("objective_score")),
    }
    # A comparison record owns its full-domain value. Never replace an
    # unavailable full-domain result with a bare RMSD or its matched subset.
    comparisons = score_data.get("comparisons")
    if isinstance(comparisons, dict):
        from services.scientific_artifacts import resolve_json_value

        confidence = copy.deepcopy(resolve_json_value(getattr(design, "confidence_metrics", None)) or {})
        confidence["maturation_comparisons"] = copy.deepcopy(comparisons)
        confidence["maturation_comparison_request_sha256"] = score_data.get("comparison_request_sha256")
        if confidence != getattr(design, "confidence_metrics", None):
            design.confidence_metrics = confidence
            changed = True
        for field_name, domain in (
            ("maturation_rmsd", "whole_binder"),
            ("maturation_selected_rmsd", "selected"),
            ("maturation_nonselected_rmsd", "nonselected"),
            ("ppiflow_primary_loop_rmsd", score_data.get("primary_loop")),
        ):
            record = comparisons.get(domain, {})
            complete = (
                isinstance(record, dict) and record.get("reason") is None
                and record.get("reference_coverage") == 1.0
                and record.get("candidate_coverage") == 1.0
                and type(record.get("matched_count")) is int and record["matched_count"] > 0
                and record.get("expected_reference_count") == record["matched_count"]
                and record.get("expected_candidate_count") == record["matched_count"]
                and record.get("unmatched_reference") == []
                and record.get("unmatched_candidate") == []
                and not record.get("subset")
                and type(record.get("value")) in (int, float)
            )
            scalar_fields[field_name] = _coerce_optional_float(record.get("value")) if complete else None
    for field_name, new_value in scalar_fields.items():
        if getattr(design, field_name, None) != new_value:
            setattr(design, field_name, new_value)
            changed = True

    loop_metrics = score_data.get("loop_metrics") if isinstance(score_data.get("loop_metrics"), dict) else None
    if getattr(design, "ppiflow_loop_metrics", None) != loop_metrics:
        design.ppiflow_loop_metrics = loop_metrics
        changed = True
    return changed


def _apply_ppiflow_filter_fields(design: "Design", filter_payload: Dict[str, Any]) -> bool:
    changed = False
    passed = _coerce_optional_bool(filter_payload.get("passed"))
    reason = filter_payload.get("filter_reason")
    normalized_reason = str(reason).strip() if reason not in (None, "") else None
    if getattr(design, "ppiflow_filter_passed", None) != passed:
        design.ppiflow_filter_passed = passed
        changed = True
    if getattr(design, "ppiflow_filter_reason", None) != normalized_reason:
        design.ppiflow_filter_reason = normalized_reason
        changed = True
    return changed


def _inherit_source_design_metrics(
    design: "Design",
    source_design: Optional[Design],
    *,
    structure_path: Optional[Path] = None,
) -> bool:
    changed = False

    same_structure = False
    if source_design is not None and structure_path and getattr(source_design, "pdb_path", None):
        try:
            same_structure = file_sha256(structure_path) == file_sha256(_resolve_design_path(source_design.pdb_path) or resolve_runtime_data_path(source_design.pdb_path))
        except OSError:
            pass
    # Lineage is not fresh evidence for modified coordinates or sequence. Keep
    # the parent's measurements on the parent; never turn missing evidence into
    # an admission condition for publishing the descendant.
    if source_design is not None and same_structure:
        scalar_fields = (
            "binder_length",
            "antibody_type",
            "humanness_score",
            "cdr_h1_length",
            "cdr_h2_length",
            "cdr_h3_length",
            "cdr_l1_length",
            "cdr_l2_length",
            "cdr_l3_length",
            "fr2_contacts",
            "de_loop",
            "fr3_contacts",
            "fr4_contacts",
            "rfd_rog",
            "passed_screen",
            "rfa_hotspot_covered_count",
        )
        for field_name in scalar_fields:
            if getattr(design, field_name, None) is not None:
                continue
            source_value = getattr(source_design, field_name, None)
            if source_value is None:
                continue
            setattr(design, field_name, source_value)
            changed = True

        geometry_fields = {
            field_name: getattr(source_design, field_name, None)
            for field_name in (
                "epitope_contact_count",
                "epitope_min_distance",
                "epitope_min_atom_distance",
                "epitope_nearest_antibody_residue",
                "epitope_nearest_target_residue",
                "epitope_nearest_antibody_atom",
                "epitope_nearest_target_atom",
                "epitope_mapping_mode",
                "epitope_centroid_distance",
                "target_contact_count",
                "target_min_distance",
                "target_min_atom_distance",
                "target_nearest_antibody_residue",
                "target_nearest_target_residue",
                "target_nearest_antibody_atom",
                "target_nearest_target_atom",
                "target_centroid_distance",
                "detected_antibody_chains",
                "detected_target_chain",
                "antibody_residue_count",
                "target_residue_count",
                "epitope_residue_count",
            )
        }
        changed = _apply_geometry_metrics(design, geometry_fields, overwrite=False) or changed

    if getattr(design, "rog", None) is None:
        computed_rog = compute_gyration_radius(structure_path) if structure_path else None
        fallback_rog = computed_rog if computed_rog is not None else (getattr(source_design, "rog", None) if same_structure else None)
        if fallback_rog is not None:
            design.rog = fallback_rog
            changed = True

    return changed


def _persist_ppiflow_rank_evidence(
    design: "Design", job: "Job", *, score_snapshot: bytes, score_path: Path,
) -> None:
    """Bind the existing maturation scorer's raw Rosetta result, never invent iPTM.

    score_maturation.py hashes the exact candidate snapshot consumed by PyRosetta
    and emits the configured InterfaceAnalyzerMover interface. The owning design
    supplies the primary-document mapping. Filename matching only locates the
    sidecar: its candidate SHA must also match the persisted structure bytes.

    The current maturation workflow does not run a scalar-iPTM producer. Neither
    validator labels, inherited scalars nor AF3 pairwise CSV fields establish the
    same-coordinate/same-interface join. Keep that input absent until an actual
    producer-bound source exists; do not create another scoring stage here.
    """
    import hashlib
    from services.core_protein_scientific_contract import revision_for_job
    from services.design_metrics import build_ppiflow_rank_envelope

    if revision_for_job(job) != 1:
        return
    if design.job_id != job.id:
        raise ValueError("rank ingress requires the design's owning Job")
    payload = canonical_json_loads(score_snapshot)
    if not isinstance(payload, dict):
        raise ValueError("invalid maturation score document")
    score = payload.get("score_data", payload)
    if not isinstance(score, dict):
        raise ValueError("invalid maturation score document")
    source_hash = hashlib.sha256(score_snapshot).hexdigest()
    try:
        structure_hash = hashlib.sha256((_resolve_design_path(design.pdb_path) or resolve_runtime_data_path(design.pdb_path)).read_bytes()).hexdigest()
    except (OSError, TypeError):
        structure_hash = None
    binding = {"candidate_id": design.name, "document_id": "primary",
               "structure_sha256": structure_hash}
    # before_flush externalizes confidence in-place; a non-expiring identity
    # map can still hold that reference even after a subsequent ORM query.
    # Merge verified artifact content, never add payload fields to a reference.
    from services.scientific_artifacts import resolve_json_value

    confidence = dict(resolve_json_value(design.confidence_metrics) or {})
    # Never retain prior/unverified rank inputs across an ingress generation.
    inputs: Dict[str, Any] = {}
    interface = score.get("rosetta_interface_id")
    if score.get("rosetta_interface_score") is not None:
        inputs["rosetta_interface_score"] = {
            **binding, "structure_sha256": score.get("candidate_sha256"),
            "value": score["rosetta_interface_score"], "interface_id": interface,
            "source_sha256": source_hash, "artifact_path": str(score_path),
            "source_field": "rosetta_interface_score",
            "producer_version": "biomodstack_ppiflow_maturation_v1",
            "unit": score.get("rosetta_interface_score_unit"),
            "metric_kind": ("raw_interface_score" if
                score.get("rosetta_interface_analyzer_used") is True
                and score.get("rosetta_interface_score_direction") == "more_negative_is_better"
                and score.get("objective_formula_version") == "biomodstack_ppiflow_maturation_v1"
                else "unverified_interface_score"),
        }
        # Preserve aliases before normalization so disagreements cannot disappear.
        for key in ("rosetta_interface_score", "rosetta_interface_dg"):
            confidence.pop(key, None)
            if key in score:
                confidence[key] = score[key]
    confidence["ppiflow_rank_binding"] = binding
    confidence["ppiflow_rank_inputs"] = inputs
    design.confidence_metrics = confidence
    descriptor = {
        "metric_key": "ppiflow_paper_rank_score", "unit": "composite_score",
        "direction": "higher_is_better",
        "scope": interface if isinstance(interface, str) and interface.strip() else "unresolved_interface",
        "producer_version": "ppiflow-result-v1", "derivation_version": "paper-rank-v1",
    }
    confidence["ppiflow_rank_metric"] = build_ppiflow_rank_envelope(
        design, descriptor=descriptor, expected_source={
            "artifact_sha256": source_hash, "candidate_id": design.name, "document_id": "primary",
        })
    design.confidence_metrics = dict(confidence)


async def ingest_maturation_data(
    job_id: str,
    output_path: Path,
    session: AsyncSession,
    *,
    commit: bool = True,
) -> int:
    """
    Parse PPIFlow maturation score JSONs and update matching designs.
    
    Parse PPIFlow score/filter JSONs and update matching designs.

    Preferred inputs are *_maturation_score.json or *_partial_flow_score.json.
    If only *_maturation_filter.json exists, the ingester can still hydrate
    provenance and any embedded score payload from the filter report.
    """
    # Check multiple possible locations (maturation_child publishes to run/ppiflow/results/)
    maturation_dirs = [
        output_path / "run" / "ppiflow" / "results",
        output_path / "ppiflow" / "results",
        output_path / "collected" / "backbone_refine",
        output_path / "collected" / "maturation",
        output_path / "collected" / "ppiflow_generator_raw",
        output_path / "collected" / "ppiflow_generator_filtered",
        output_path,
    ]
    
    score_files = []
    for d in maturation_dirs:
        if d.exists():
            score_files.extend(d.glob("*_maturation_score.json"))
            score_files.extend(d.glob("*_partial_flow_score.json"))
            score_files.extend(d.glob("*_maturation_filter.json"))
    
    if not score_files:
        return 0
    
    # Deduplicate by filename (same file may appear in multiple search paths)
    seen = set()
    unique_files = []
    for f in score_files:
        if f.name not in seen:
            seen.add(f.name)
            unique_files.append(f)
    score_files = unique_files
    
    print(f"[Ingester] Found {len(score_files)} maturation score JSONs to process")
    
    updated_count = 0
    job_result = await session.execute(select(Job).where(Job.id == job_id))
    current_job = job_result.scalar_one_or_none()
    from services.core_protein_scientific_contract import revision_for_job
    strict_maturation = revision_for_job(current_job) == 1
    job_context = _job_stage_context(current_job)
    lineage_cache: Dict[str, Optional[Design]] = {}
    geometry_applied_design_ids: set[str] = set()
    context_params = job_context.get("params") or {}
    epitope_residues = _parse_epitope_residues(
        context_params.get("epitope_residues") or context_params.get("selected_residues")
    )
    antibody_chain_hint = context_params.get("antibody_chains") or context_params.get("binder_chains")
    target_chain_hint = (
        context_params.get("antigen_chains")
        or context_params.get("target_chains")
        or context_params.get("target_chain")
    )
    reference_target_pdb = await _resolve_job_param_from_lineage(
        session,
        current_job,
        context_params,
        "target_pdb",
    )
    resolved_epitope_contact_threshold = await _resolve_job_param_from_lineage(
        session,
        current_job,
        context_params,
        "rfantibody_contact_distance_threshold",
        "contact_distance_threshold",
    )
    resolved_target_contact_threshold = await _resolve_job_param_from_lineage(
        session,
        current_job,
        context_params,
        "rfantibody_target_contact_distance_threshold",
        "target_contact_distance_threshold",
    )
    epitope_contact_distance_threshold = float(resolved_epitope_contact_threshold or 8.0)
    target_contact_distance_threshold = float(resolved_target_contact_threshold or 12.0)
    
    for json_path in score_files:
        stem = json_path.stem
        if stem.endswith("_maturation_score"):
            design_name = stem.replace("_maturation_score", "")
            record_kind = "maturation_score"
        elif stem.endswith("_partial_flow_score"):
            design_name = stem.replace("_partial_flow_score", "")
            record_kind = "partial_flow_score"
        elif stem.endswith("_maturation_filter"):
            design_name = stem.replace("_maturation_filter", "")
            record_kind = "maturation_filter"
        else:
            design_name = stem
            record_kind = "unknown"

        try:
            import json as json_mod
            score_snapshot = json_path.read_bytes()
            if strict_maturation:
                            data = canonical_json_loads(score_snapshot)
            else:
                data = json_mod.loads(score_snapshot)
        except Exception as e:
            if strict_maturation:
                raise ValueError(f"invalid marked maturation JSON: {json_path}") from e
            print(f"[Ingester] Error parsing maturation JSON {json_path}: {e}")
            continue
        score_data = data.get("score_data") if isinstance(data, dict) and isinstance(data.get("score_data"), dict) else data
        if not isinstance(score_data, dict):
            score_data = {}
        
        # Find matching design in DB (try both with and without job_id for child jobs)
        result = await session.execute(
            select(Design).where(
                Design.job_id == job_id,
                Design.name == design_name
            )
        )
        design = result.scalar_one_or_none()

        # New-contract evidence belongs only to this Job's candidate. Never
        # hydrate a historical parent/sibling through the legacy name fallback.
        if not design and strict_maturation:
            continue
        if not design:
            import sqlalchemy as sa
            # 1. Broaden search to include batch family and iteration source lineage
            job_info = await session.execute(
                select(Job).where(Job.id == job_id)
            )
            current_job = job_info.scalar_one_or_none()
            
            design_job_ids = [job_id]
            if current_job:
                if current_job.parent_job_id:
                    design_job_ids.append(current_job.parent_job_id)
                if current_job.batch_id:
                    batch_res = await session.execute(
                        select(Job.id).where(Job.batch_id == current_job.batch_id)
                    )
                    design_job_ids.extend([row[0] for row in batch_res.all()])
                
                # Check for iteration Source ID stored in params
                params_dict = _parse_job_params(current_job.params)
                if params_dict.get("iteration_source_job_id"):
                    design_job_ids.append(params_dict["iteration_source_job_id"])
                if params_dict.get("iteration_source_root_job_id"):
                    design_job_ids.append(params_dict["iteration_source_root_job_id"])

            if len(design_job_ids) > 1:
                # Deduplicate and query
                unique_ids = list(set(design_job_ids))
                result = await session.execute(
                    select(Design).where(
                        Design.job_id.in_(unique_ids),
                        Design.name == design_name
                    ).order_by(sa.desc(Design.created_at))  # Get newest if duplicates
                )
                design = result.scalars().first()
        
        if not design:
            continue
        
        if strict_maturation:
            _verify_maturation_comparison_binding(design, current_job, score_data)
        _apply_ppiflow_score_fields(design, score_data)
        if strict_maturation:
            _persist_ppiflow_rank_evidence(
                design, current_job, score_snapshot=score_snapshot, score_path=json_path,
            )

        if epitope_residues and design.id not in geometry_applied_design_ids:
            try:
                geometry_metrics = compute_contact_geometry_metrics(
                    pdb_path=_resolve_design_path(design.pdb_path) or resolve_runtime_data_path(design.pdb_path),
                    epitope_residues=epitope_residues,
                    antibody_chain=design.detected_antibody_chains or antibody_chain_hint,
                    target_chain=design.detected_target_chain or target_chain_hint,
                    epitope_contact_distance_threshold=epitope_contact_distance_threshold,
                    target_contact_distance_threshold=target_contact_distance_threshold,
                    reference_target_pdb=reference_target_pdb,
                )
                _apply_geometry_metrics(design, geometry_metrics, overwrite=True)
            except Exception as exc:
                print(f"[Ingester] Failed PPIFlow contact-geometry scoring for {design.name}: {exc}")
            geometry_applied_design_ids.add(design.id)

        resolved_mat_pdb = _resolve_design_path(design.pdb_path) or resolve_runtime_data_path(design.pdb_path)
        fam_json_path = _find_fampnn_sidecar_path(resolved_mat_pdb, output_path)
        fam_payload = _load_json_payload(fam_json_path)
        fam_metrics = _extract_fampnn_metrics(fam_payload, resolved_mat_pdb)
        fampnn_record = _build_fampnn_payload(fam_payload, fam_metrics)
        if fam_json_path and not design.json_path:
            design.json_path = _portable_design_path(fam_json_path)
        if fam_metrics.get("avg_psce") is not None:
            design.fampnn_psce = fam_metrics["avg_psce"]
        if fam_metrics.get("binder_length") is not None:
            design.binder_length = fam_metrics["binder_length"]
        if fam_metrics.get("mpnn_score") is not None:
            design.mpnn_score = fam_metrics["mpnn_score"]

        confidence_metrics = dict(design.confidence_metrics or {})
        if fampnn_record:
            confidence_metrics["fampnn"] = fampnn_record
        design.confidence_metrics = confidence_metrics or None
        if confidence_metrics:
            flag_modified(design, "confidence_metrics")

        lineage = await _resolve_parent_design_lineage(
            session,
            job_context,
            design.name,
            cache=lineage_cache,
        )
        provenance_ppiflow = (
            (design.provenance or {}).get("ppiflow")
            if isinstance(design.provenance, dict)
            else None
        )
        structure_cdr_lengths = _coalesce_cdr_lengths(
            _parse_hlt_cdr_lengths(_resolve_design_path(design.pdb_path) if design.pdb_path else None),
            _parse_source_cdr_lengths(
                provenance_ppiflow.get("source_pdb_path") if isinstance(provenance_ppiflow, dict) else None
            ),
            _extract_design_cdr_lengths(design),
            _parse_source_cdr_lengths(lineage.get("source_pdb_path")),
            lineage.get("source_cdr_lengths"),
        )
        design.cdr_h1_length = structure_cdr_lengths.get("H1")
        design.cdr_h2_length = structure_cdr_lengths.get("H2")
        design.cdr_h3_length = structure_cdr_lengths.get("H3")
        design.cdr_l1_length = structure_cdr_lengths.get("L1")
        design.cdr_l2_length = structure_cdr_lengths.get("L2")
        design.cdr_l3_length = structure_cdr_lengths.get("L3")
        design.plddt_overall = None
        design.residue_plddt = None
        provenance = copy.deepcopy(design.provenance or {})
        provenance.setdefault("job", job_context.get("provenance"))
        provenance["ppiflow"] = copy.deepcopy(provenance.get("ppiflow") or {})
        provenance["ppiflow"].update({
            "record_kind": record_kind,
            "selected_loop_scope": design.selected_loop_scope or job_context.get("selected_loop_scope"),
            "stage_settings": (job_context.get("provenance") or {}).get("stage_settings"),
        })
        if lineage.get("source_design_name"):
            provenance["ppiflow"]["source_design_name"] = lineage["source_design_name"]
        if lineage.get("source_pdb_path"):
            provenance["ppiflow"]["source_pdb_path"] = lineage["source_pdb_path"]
        if record_kind == "maturation_filter":
            provenance["ppiflow"]["maturation_filter"] = data
            provenance["ppiflow"]["maturation_filter_json"] = str(json_path)
            if score_data:
                provenance["ppiflow"]["maturation_score"] = score_data
        else:
            score_key = "partial_flow_score" if record_kind == "partial_flow_score" else "maturation_score"
            provenance["ppiflow"][score_key] = score_data
            provenance["ppiflow"][f"{score_key}_json"] = str(json_path)

        filter_json = json_path if record_kind == "maturation_filter" else json_path.with_name(
            json_path.name.replace("_maturation_score.json", "_maturation_filter.json").replace("_partial_flow_score.json", "_maturation_filter.json")
        )
        if filter_json.exists():
            filter_payload = _load_json_payload(filter_json)
            if filter_payload:
                _apply_ppiflow_filter_fields(design, filter_payload)
                provenance["ppiflow"]["maturation_filter"] = filter_payload
                provenance["ppiflow"]["maturation_filter_json"] = str(filter_json)
                filter_score_data = filter_payload.get("score_data") if isinstance(filter_payload, dict) else None
                if isinstance(filter_score_data, dict):
                    provenance["ppiflow"]["maturation_score"] = filter_score_data
                filter_score_json = filter_payload.get("score_json") if isinstance(filter_payload, dict) else None
                if filter_score_json:
                    provenance["ppiflow"]["maturation_score_json"] = str(filter_score_json)

        sidecar_candidates = _ordered_unique([design.name] + _candidate_source_design_names(design.name))
        for candidate_name in sidecar_candidates:
            anchors_json = json_path.with_name(f"{candidate_name}_anchors.json")
            anchors_payload = _load_json_payload(anchors_json)
            if anchors_payload:
                provenance["ppiflow"]["anchors"] = anchors_payload
                provenance["ppiflow"]["anchors_json"] = str(anchors_json)
                break
        for candidate_name in sidecar_candidates:
            interface_json = json_path.with_name(f"{candidate_name}_interface_score.json")
            interface_payload = _load_json_payload(interface_json)
            if interface_payload:
                provenance["ppiflow"]["interface_score"] = interface_payload
                provenance["ppiflow"]["interface_score_json"] = str(interface_json)
                break
        for candidate_name in sidecar_candidates:
            rotamer_json = json_path.with_name(f"{candidate_name}_rotamer_enrichment.json")
            rotamer_payload = _load_json_payload(rotamer_json)
            if rotamer_payload:
                provenance["ppiflow"]["rotamer_enrichment"] = rotamer_payload
                provenance["ppiflow"]["rotamer_enrichment_json"] = str(rotamer_json)
                break
        for candidate_name in sidecar_candidates:
            enriched_pdb = json_path.with_name(f"{candidate_name}_enriched_complex.pdb")
            if enriched_pdb.exists():
                provenance["ppiflow"]["enriched_complex_pdb"] = str(enriched_pdb)
                break
        for candidate_name in sidecar_candidates:
            ppiflow_positions_path = json_path.with_name(f"{candidate_name}_ppiflow_positions.txt")
            if ppiflow_positions_path.exists():
                provenance["ppiflow"]["ppiflow_positions"] = ppiflow_positions_path.read_text().strip()
                provenance["ppiflow"]["ppiflow_positions_txt"] = str(ppiflow_positions_path)
                break
        for candidate_name in sidecar_candidates:
            cdr_positions_path = json_path.with_name(f"{candidate_name}_cdr_positions.txt")
            if cdr_positions_path.exists():
                provenance["ppiflow"]["cdr_positions"] = cdr_positions_path.read_text().strip()
                provenance["ppiflow"]["cdr_positions_txt"] = str(cdr_positions_path)
                break
        if fam_json_path and fampnn_record:
            provenance["ppiflow"]["fampnn"] = fampnn_record
            provenance["ppiflow"]["fampnn_json"] = str(fam_json_path)

        for field_name, field_value in _design_lineage_fields(job_context, lineage).items():
            if getattr(design, field_name, None) in (None, "", [], {}, ()):
                setattr(design, field_name, field_value)
        design.stage_family = design.stage_family or job_context.get("stage_family") or "ppiflow"
        design.stage_mode = design.stage_mode or job_context.get("stage_mode") or "maturation"
        design.selected_loop_scope = design.selected_loop_scope or job_context.get("selected_loop_scope")
        design.provenance = provenance
        flag_modified(design, "provenance")
        
        updated_count += 1
    
    if updated_count > 0 and commit:
        await session.commit()
        print(f"[Ingester] Updated {updated_count} designs with maturation metrics")
    
    return updated_count


async def ingest_published_maturation_structures(
    job_id: str,
    output_path: Path,
    session: AsyncSession,
    current_job: Optional[Job] = None,
    *,
    commit: bool = True,
) -> int:
    """
    Backfill completed maturation-child outputs directly from published PDBs.

    This keeps valid PPIFlow child results viewable even when richer CSV-based
    ingestion does not run.
    """
    result_dirs = [
        output_path / "run" / "ppiflow" / "results",
        output_path / "ppiflow" / "results",
    ]
    published_results_dir = next((path for path in result_dirs if path.exists()), None)
    if published_results_dir is None:
        return 0

    existing_documents = {
        str(Path(path).resolve()) for path in (
            await session.execute(
                select(Design.pdb_path).where(Design.job_id == job_id, Design.source_stage.is_(None))
            )
        ).scalars().all() if path
    }

    approved_names = {
        report.stem.replace("_maturation_filter", "")
        for report in published_results_dir.glob("*_maturation_filter.json")
    }

    structure_paths = sorted(path for path in published_results_dir.rglob("*")
                             if path.is_file() and path.suffix.lower() in {".pdb", ".cif", ".mmcif"}
                             and (not approved_names or path.stem in approved_names))

    created = 0
    job_context = _job_stage_context(current_job)
    lineage_cache: Dict[str, Optional[Design]] = {}
    for structure_path in structure_paths:
        design_name = structure_path.stem
        if str(structure_path.resolve()) in existing_documents:
            continue

        fam_json_path = _find_fampnn_sidecar_path(structure_path, output_path)
        fam_payload = _load_json_payload(fam_json_path)
        fam_metrics = _extract_fampnn_metrics(fam_payload, structure_path)
        fampnn_record = _build_fampnn_payload(fam_payload, fam_metrics)
        lineage = await _resolve_parent_design_lineage(
            session,
            job_context,
            design_name,
            cache=lineage_cache,
            structure_path=structure_path,
            source_identity=fam_payload,
        )
        structure_cdr_lengths = _coalesce_cdr_lengths(
            _parse_hlt_cdr_lengths(structure_path),
            _parse_source_cdr_lengths(lineage.get("source_pdb_path")),
            lineage.get("source_cdr_lengths"),
        )
        sample_index = _parse_ppiflow_sample_index(design_name)
        ppiflow_provenance = {
            "source": "published_maturation_structures",
            "structure_path": str(structure_path),
        }
        if sample_index is not None:
            ppiflow_provenance["sample_index"] = sample_index
        if lineage.get("source_design_name"):
            ppiflow_provenance["source_design_name"] = lineage["source_design_name"]
        if lineage.get("source_pdb_path"):
            ppiflow_provenance["source_pdb_path"] = lineage["source_pdb_path"]
        filter_json = structure_path.with_name(f"{design_name}_maturation_filter.json")
        filter_payload = _load_json_payload(filter_json)
        if filter_payload:
            ppiflow_provenance["maturation_filter"] = filter_payload
            ppiflow_provenance["maturation_filter_json"] = str(filter_json)
        design_prefix = _ppiflow_design_prefix(design_name)
        rotamer_json = structure_path.with_name(f"{design_prefix}_rotamer_enrichment.json")
        rotamer_payload = _load_json_payload(rotamer_json)
        if rotamer_payload:
            ppiflow_provenance["rotamer_enrichment"] = rotamer_payload
            ppiflow_provenance["rotamer_enrichment_json"] = str(rotamer_json)
        enriched_pdb = structure_path.with_name(f"{design_prefix}_enriched_complex.pdb")
        if enriched_pdb.exists():
            ppiflow_provenance["enriched_complex_pdb"] = str(enriched_pdb)
        ppiflow_positions_path = structure_path.with_name(f"{design_prefix}_ppiflow_positions.txt")
        if ppiflow_positions_path.exists():
            ppiflow_provenance["ppiflow_positions"] = ppiflow_positions_path.read_text().strip()
            ppiflow_provenance["ppiflow_positions_txt"] = str(ppiflow_positions_path)
        cdr_positions_path = structure_path.with_name(f"{design_prefix}_cdr_positions.txt")
        if cdr_positions_path.exists():
            ppiflow_provenance["cdr_positions"] = cdr_positions_path.read_text().strip()
            ppiflow_provenance["cdr_positions_txt"] = str(cdr_positions_path)
        confidence_metrics: Dict[str, Any] = {}
        if fampnn_record:
            ppiflow_provenance["fampnn"] = fampnn_record
            confidence_metrics["fampnn"] = fampnn_record

        design = Design(
            id=str(uuid.uuid4()),
            job_id=job_id,
            name=design_name,
            pdb_path=_portable_design_path(structure_path),
            json_path=_portable_design_path(fam_json_path) if fam_json_path else None,
            backbone_id=parse_backbone_id(design_name),
            **_design_lineage_fields(job_context, lineage),
            producer_model_id="ppiflow",
            stage_family=job_context.get("stage_family") or "ppiflow",
            stage_mode=job_context.get("stage_mode") or "maturation",
            selected_loop_scope=job_context.get("selected_loop_scope"),
            provenance={
                **job_context.get("provenance", {}),
                "artifact_group": "ppiflow",
                "ppiflow": ppiflow_provenance,
            },
            plddt_overall=None,
            residue_plddt=None,
            mpnn_score=fam_metrics.get("mpnn_score"),
            fampnn_psce=fam_metrics.get("avg_psce"),
            binder_length=fam_metrics.get("binder_length"),
            confidence_metrics=confidence_metrics or None,
            cdr_h1_length=structure_cdr_lengths.get("H1"),
            cdr_h2_length=structure_cdr_lengths.get("H2"),
            cdr_h3_length=structure_cdr_lengths.get("H3"),
            cdr_l1_length=structure_cdr_lengths.get("L1"),
            cdr_l2_length=structure_cdr_lengths.get("L2"),
            cdr_l3_length=structure_cdr_lengths.get("L3"),
            is_favorite=False,
            created_at=datetime.utcnow(),
        )
        session.add(design)
        existing_documents.add(str(structure_path.resolve()))
        created += 1

    if created > 0 and commit:
        await _finalize_ingested_designs(session, job_id, job=current_job, output_path=output_path)
        await session.commit()
        print(f"[Ingester] Backfilled {created} published maturation structures for job {job_id}")

    return created


def _discover_collected_ppiflow_structures(output_path: Path) -> list[tuple[str, Path]]:
    discovered: list[tuple[str, Path]] = []
    seen_documents: set[tuple[str, str]] = set()
    for stage_name in ("backbone_refine", "maturation", "ppiflow_generator_filtered", "ppiflow_generator_raw"):
        stage_dir = output_path / "collected" / stage_name
        if not stage_dir.exists():
            continue
        for ext in (".pdb", ".cif", ".mmcif"):
            for structure_path in sorted(path for path in stage_dir.rglob("*")
                                         if path.is_file() and path.suffix.lower() == ext):
                if not _is_final_ppiflow_structure_path(structure_path):
                    continue
                document = (stage_name, str(structure_path.resolve()))
                if document in seen_documents:
                    continue
                seen_documents.add(document)
                discovered.append((stage_name, structure_path))
    return discovered


async def ingest_collected_ppiflow_structures(
    job_id: str,
    output_path: Path,
    session: AsyncSession,
    current_job: Optional[Job] = None,
    *,
    commit: bool = True,
) -> int:
    """
    Ingest stage-only parent jobs that publish collected PPIFlow outputs under
    ``collected/backbone_refine`` or ``collected/maturation``.

    These jobs do not emit ``all_designs.csv`` and should not fall back to the
    generic raw-PDB scanner because that will pick up intermediates and inputs.
    """
    structure_entries = _discover_collected_ppiflow_structures(output_path)
    if not structure_entries:
        return 0

    existing_documents = {
        str(Path(path).resolve()) for path in (
            await session.execute(
                select(Design.pdb_path).where(Design.job_id == job_id, Design.source_stage.is_(None))
            )
        ).scalars().all() if path
    }

    job_context = _job_stage_context(current_job)
    lineage_cache: Dict[str, Optional[Design]] = {}
    created = 0

    for stage_name, structure_path in structure_entries:
        design_name = structure_path.stem
        if str(structure_path.resolve()) in existing_documents:
            continue

        ingested_stage_mode = stage_name
        if stage_name in {"ppiflow_generator_raw", "ppiflow_generator_filtered"}:
            ingested_stage_mode = "generator_backbone_refine"

        fam_json_path = _find_fampnn_sidecar_path(structure_path, output_path)
        fam_payload = _load_json_payload(fam_json_path)
        fam_metrics = _extract_fampnn_metrics(fam_payload, structure_path)
        fampnn_record = _build_fampnn_payload(fam_payload, fam_metrics)
        lineage = await _resolve_parent_design_lineage(
            session,
            job_context,
            design_name,
            cache=lineage_cache,
            structure_path=structure_path,
            source_identity=fam_payload,
        )
        structure_cdr_lengths = _coalesce_cdr_lengths(
            _parse_hlt_cdr_lengths(structure_path),
            _parse_source_cdr_lengths(lineage.get("source_pdb_path")),
            lineage.get("source_cdr_lengths"),
        )
        sample_index = _parse_ppiflow_sample_index(design_name)
        ppiflow_provenance = {
            "source": "collected_ppiflow_structures",
            "structure_path": str(structure_path),
            "stage_name": stage_name,
        }
        if sample_index is not None:
            ppiflow_provenance["sample_index"] = sample_index
        if lineage.get("source_design_name"):
            ppiflow_provenance["source_design_name"] = lineage["source_design_name"]
        if lineage.get("source_pdb_path"):
            ppiflow_provenance["source_pdb_path"] = lineage["source_pdb_path"]
        filter_json = structure_path.with_name(f"{design_name}_maturation_filter.json")
        filter_payload = _load_json_payload(filter_json)
        if filter_payload:
            ppiflow_provenance["maturation_filter"] = filter_payload
            ppiflow_provenance["maturation_filter_json"] = str(filter_json)
        design_prefix = _ppiflow_design_prefix(design_name)
        rotamer_json = structure_path.with_name(f"{design_prefix}_rotamer_enrichment.json")
        rotamer_payload = _load_json_payload(rotamer_json)
        if rotamer_payload:
            ppiflow_provenance["rotamer_enrichment"] = rotamer_payload
            ppiflow_provenance["rotamer_enrichment_json"] = str(rotamer_json)
        enriched_pdb = structure_path.with_name(f"{design_prefix}_enriched_complex.pdb")
        if enriched_pdb.exists():
            ppiflow_provenance["enriched_complex_pdb"] = str(enriched_pdb)
        ppiflow_positions_path = structure_path.with_name(f"{design_prefix}_ppiflow_positions.txt")
        if ppiflow_positions_path.exists():
            ppiflow_provenance["ppiflow_positions"] = ppiflow_positions_path.read_text().strip()
            ppiflow_provenance["ppiflow_positions_txt"] = str(ppiflow_positions_path)
        cdr_positions_path = structure_path.with_name(f"{design_prefix}_cdr_positions.txt")
        if cdr_positions_path.exists():
            ppiflow_provenance["cdr_positions"] = cdr_positions_path.read_text().strip()
            ppiflow_provenance["cdr_positions_txt"] = str(cdr_positions_path)
        confidence_metrics: Dict[str, Any] = {}
        if fampnn_record:
            ppiflow_provenance["fampnn"] = fampnn_record
            confidence_metrics["fampnn"] = fampnn_record

        design = Design(
            id=str(uuid.uuid4()),
            job_id=job_id,
            name=design_name,
            pdb_path=_portable_design_path(structure_path),
            json_path=_portable_design_path(fam_json_path) if fam_json_path and fam_json_path.exists() else None,
            backbone_id=parse_backbone_id(design_name),
            **_design_lineage_fields(
                job_context,
                lineage,
                artifact_class_override=(
                    infer_antibody_artifact_class_from_stage("ppiflow", ingested_stage_mode)
                    or job_context.get("artifact_class")
                ),
            ),
            producer_model_id="ppiflow",
            stage_family="ppiflow",
            stage_mode=ingested_stage_mode,
            selected_loop_scope=job_context.get("selected_loop_scope"),
            provenance={
                **job_context.get("provenance", {}),
                "artifact_group": "ppiflow",
                "ppiflow": ppiflow_provenance,
            },
            plddt_overall=None,
            residue_plddt=None,
            mpnn_score=fam_metrics.get("mpnn_score"),
            fampnn_psce=fam_metrics.get("avg_psce"),
            binder_length=fam_metrics.get("binder_length"),
            confidence_metrics=confidence_metrics or None,
            cdr_h1_length=structure_cdr_lengths.get("H1"),
            cdr_h2_length=structure_cdr_lengths.get("H2"),
            cdr_h3_length=structure_cdr_lengths.get("H3"),
            cdr_l1_length=structure_cdr_lengths.get("L1"),
            cdr_l2_length=structure_cdr_lengths.get("L2"),
            cdr_l3_length=structure_cdr_lengths.get("L3"),
            is_favorite=False,
            created_at=datetime.utcnow(),
        )
        session.add(design)
        existing_documents.add(str(structure_path.resolve()))
        created += 1

    if created > 0 and commit:
        await _finalize_ingested_designs(session, job_id, job=current_job, output_path=output_path)
        await session.commit()
        print(f"[Ingester] Backfilled {created} collected PPIFlow structures for job {job_id}")

    return created


def _relocate_caliby_native_output(payload: Dict[str, Any], metadata_path: Path) -> Dict[str, Any]:
    """Reopen the producer-declared native document after return/publication.

    This is optional provenance, not a new condition for publishing the designed
    candidate. Missing or changed native bytes remain unavailable evidence.
    """
    identity = payload.get("native_output_structure")
    if not isinstance(identity, dict) or not identity.get("relative_path"):
        return payload
    native = {**identity, "path": None, "state": "unavailable"}
    root = metadata_path.parent.resolve()
    try:
        relative = Path(identity["relative_path"])
        path = (root / relative).resolve()
        if relative.is_absolute() or not path.is_relative_to(root):
            raise ValueError("native document is outside its publication")
        if not path.is_file():
            raise ValueError("native document is not present in this publication")
        if hashlib.sha256(path.read_bytes()).hexdigest() != identity.get("sha256"):
            raise ValueError("native document differs from the producer identity")
        native.update(path=str(path), state="ready")
    except (OSError, TypeError, ValueError) as exc:
        native["reason"] = str(exc)
    return {**payload, "native_output_structure": native}


async def ingest_loose_files(
    job_id: str,
    output_path: Path,
    session: AsyncSession,
    current_job: Optional[Job] = None,
    *,
    commit: bool = True,
) -> int:
    """Ingest designs from individual JSON/PDB files (fallback)."""
    
    job_params: Dict[str, Any] = {}
    job_result = await session.execute(select(Job.mode, Job.params).where(Job.id == job_id))
    job_row = job_result.one_or_none()
    job_mode = job_row[0] if job_row else None
    raw_job_params = job_row[1] if job_row else None
    job_params = _parse_job_params(raw_job_params)
    is_maturation_child = str(job_mode or "").strip().lower() == "maturation_child"
    job_context = _job_stage_context(current_job)
    lineage_cache: Dict[str, Optional[Design]] = {}
    allow_chain_ordered_metrics = _job_has_explicit_binder_target_roles(current_job)
    allow_validation_interface_metrics = _job_supports_inferred_validation_roles(current_job, job_params)
    validation_role_fields = _validation_role_fields(current_job, job_params)
    detected_antibody_chains = validation_role_fields.get("detected_antibody_chains")
    detected_target_chain = validation_role_fields.get("detected_target_chain")

    epitope_residues = _parse_epitope_residues(
        job_params.get("epitope_residues") or job_params.get("selected_residues")
    )

    plr_final_candidate_dir = job_params.get("plr_final_candidate_dir")
    plr_final_path = None
    current_model_id = str(getattr(current_job, "model_id", "") or "").strip().lower() if current_job is not None else ""
    current_mode = str(getattr(current_job, "mode", "") or "").strip().lower() if current_job is not None else ""
    if current_model_id in {"binder_refinement", "caliby_binder"}:
        terminal_root = output_path / "collected" / (
            "binder_refinement" if current_model_id == "binder_refinement" else "binder_generation/caliby"
        )
        existing_documents = {
            str(Path(path).resolve()) for path in (await session.scalars(
                select(Design.pdb_path).where(Design.job_id == job_id, Design.source_stage.is_(None))
            )).all() if path
        }
        created = 0
        for json_path in sorted(terminal_root.rglob("generator_*.json")):
            payload = _load_json_payload(json_path)
            if not payload:
                continue
            # Both publishers pair a generator_<stem>.json with a sibling PDB.
            # Native worker-absolute manifest paths are not controller paths.
            structure_path = json_path.with_name(json_path.stem.removeprefix("generator_") + ".pdb")
            if not structure_path.is_file() or str(structure_path.resolve()) in existing_documents:
                continue
            if current_model_id == "caliby_binder":
                payload = _relocate_caliby_native_output(payload, json_path)
            sample_identity = _load_json_payload(structure_path.with_name(
                f"{structure_path.stem}_sample_identity.json")) or {}
            source = payload.get("selected_source") or sample_identity.get("source") or {}
            source_meta = payload.get("source_meta") or source.get("source_meta") or {}
            source_id = (source_meta.get("design_id") or source_meta.get("source_design_id")
                         or payload.get("source_document_id") or source_meta.get("id"))
            # Resolve through C's lineage owner with explicit document identity,
            # never the generated name or its resemblance to a parent basename.
            manifest_item = (job_context.get("selection_index") or {}).get(str(source_id)) or {}
            source_identity = {
                **manifest_item, **source_meta,
                "source_design_id": source_id,
                "source_job_id": (source_meta.get("design_job_id") or source_meta.get("source_job_id")
                                  or manifest_item.get("design_job_id")),
            }
            lineage = await _resolve_parent_design_lineage(
                session, job_context, "", cache=lineage_cache, source_identity=source_identity,
            )
            producer = payload.get("terminal_producer") or payload.get("source")
            state = (payload.get("source_structure_state") or source_meta.get("structure_state")
                     or source_meta.get("target_state") or source_meta.get("primary_target_state"))
            fields = _design_lineage_fields(
                job_context, lineage, producer_job=current_job, producer_payload=payload,
            )
            # Generation is not validation. Keep confidence in the native record;
            # neither PDB B factors nor source metrics establish fresh evidence.
            fields["artifact_class"] = (
                normalize_antibody_artifact_class(payload.get("artifact_class"))
                or ("sequence_designed_complex" if current_model_id == "caliby_binder"
                    or producer in {"fampnn", "ligandmpnn", "proteinmpnn", "caliby"}
                    else "backbone_complex" if producer == "ppiflow" else None)
            )
            fields["artifact_schema_version"] = 1 if fields["artifact_class"] else None
            design = Design(
                id=str(uuid.uuid4()), job_id=job_id, name=structure_path.stem,
                pdb_path=_portable_design_path(structure_path), json_path=_portable_design_path(json_path),
                producer_model_id=producer,
                stage_family=producer or current_model_id,
                stage_mode=payload.get("stage_mode") or current_mode,
                **fields,
                provenance={
                    **job_context.get("provenance", {}),
                    "producer_model_id": producer,
                    "generator": payload,
                    "sample_identity": sample_identity or None,
                    "source_design_id": lineage.get("parent_design_id"),
                    "source_job_id": lineage.get("source_stage_job_id"),
                    "source_structure_state": state,
                    "structure_state": state,
                    "validation_status": payload.get("validation_status"),
                },
                confidence_metrics={str(producer or current_model_id): payload},
                plddt_overall=None, residue_plddt=None,
                is_favorite=False, created_at=datetime.utcnow(),
            )
            session.add(design)
            existing_documents.add(str(structure_path.resolve()))
            created += 1
        if created and commit:
            await _finalize_ingested_designs(session, job_id, job=current_job, output_path=output_path)
            await session.commit()
        return created

    is_fold_cp = (
        current_model_id == "boltz_cp_experimental"
        or str(job_params.get("pred_method") or "").lower() == "fold_cp"
        or str(job_params.get("structure_launch_variant") or "").lower() == "boltz_cp_experimental"
        or str(job_params.get("rfd_mode") or "").lower() == "boltz_cp_experimental"
    )
    if current_job is not None and (
        current_model_id == "protein_local_redesign"
        or (
            current_model_id == "protein_modification_experimental"
            and (
                current_mode == "region_redesign"
                or str(job_params.get("modification_mode") or "").strip().lower() == "region_redesign"
            )
        )
    ):
        # A completed-stage successor owns its published selected results. Prefer
        # those retained bytes over the predecessor/input staging directory.
        published_final = output_path / "final_candidates"
        raw_final_path = str(published_final if published_final.is_dir()
                             else plr_final_candidate_dir or "").strip()
        if raw_final_path:
            candidate = Path(raw_final_path).expanduser()
            if not candidate.is_absolute():
                candidate = (get_data_root() / candidate).resolve()
            if candidate.exists():
                plr_final_path = candidate

    boltzgen_filtered_path = None
    if current_job is not None and str(getattr(current_job, "model_id", "")).strip().lower() == "boltzgen":
        boltzgen_filtered_path = _boltzgen_filtered_output_dir(output_path)

    # Locations to search for confidence/metrics JSONs
    # Boltz outputs often in pdb_files/predictions/
    if is_fold_cp:
        search_paths = [output_path / "json_files" / "predictions"]
    elif plr_final_path is not None:
        search_paths = [plr_final_path]
    elif boltzgen_filtered_path is not None:
        search_paths = [boltzgen_filtered_path]
    else:
        search_paths = [
            # Fold-CP publishes confidence and structures into separate trees.
            # Scope this to Fold-CP so unrelated engines cannot cross-pair names.
            *([output_path / "json_files" / "predictions"] if is_fold_cp else []),
            output_path / "pdb_files" / "predictions",
            output_path / "pdb_files" / "validated_designs",
            output_path / "pdb_files",
            output_path / "collected",
            output_path,
        ]
    
    # Protenix outputs: predictions/{design_name}/ containing .cif + confidence.json
    if plr_final_path is None and boltzgen_filtered_path is None:
        protenix_base = output_path / "pdb_files" / "predictions"
        if not protenix_base.exists():
            protenix_base = output_path / "run" / "protenix" / "predictions"
        protenix_run_base = output_path / "run" / "protenix_complex" / "predictions"
        opendde_run_base = output_path / "run" / "opendde" / "predictions"
        opendde_complex_base = output_path / "run" / "opendde_complex" / "predictions"
        for pbase in [protenix_base, protenix_run_base, opendde_run_base, opendde_complex_base]:
            if pbase.exists():
                for subdir in pbase.iterdir():
                    if subdir.is_dir():
                        search_paths.append(subdir)
    
    designs_created = 0
    
    existing_designs = (await session.execute(
        select(Design).where(Design.job_id == job_id, Design.source_stage.is_(None))
    )).scalars().all()
    ingested_names = {row.name for row in existing_designs}
    fold_cp_by_path = {row.pdb_path: row for row in existing_designs if row.pdb_path} if is_fold_cp else {}
    fold_cp_by_name = {row.name: row for row in existing_designs} if is_fold_cp else {}
    designs_enriched = 0

    def fold_cp_name(structure: Path, root: Path) -> str:
        relative = structure.relative_to(root)
        if relative.parent == Path('.'):
            return structure.stem
        import hashlib
        import re
        sanitized = re.sub(r"[^A-Za-z0-9._-]", "_", relative.with_suffix('').as_posix())[:100]
        digest = hashlib.sha256(relative.as_posix().encode()).hexdigest()[:12]
        return f"foldcp_{sanitized}_{digest}"
    metric_results_found = False
    
    print(f"[Ingester DEBUG] Search paths: {[str(p) for p in search_paths]}")

    for search_dir in search_paths:
        if not search_dir.exists():
            continue
        
        recursive_scan = search_dir.name in {"pdb_files", "validated_designs", "collected"} or "collected" in search_dir.parts or (is_fold_cp and search_dir == output_path / "json_files" / "predictions")
        json_files = set(list(search_dir.rglob("confidence_*.json")) if recursive_scan else list(search_dir.glob("confidence_*.json")))
        boltz_aligned_jsons = list(search_dir.rglob("*_boltzpred.json")) if recursive_scan else list(search_dir.glob("*_boltzpred.json"))
        json_files.update(boltz_aligned_jsons)
        json_files = sorted(json_files)
        print(f"[Ingester DEBUG] {search_dir}: {len(json_files)} confidence JSONs found")
        
        # BOLTZ2: Look for confidence_*.json patterns
        for json_file in json_files:
            try:
                raw_name = json_file.stem
                if raw_name.endswith("_boltzpred"):
                    artifact_name = raw_name.replace("_boltzpred", "")
                else:
                    artifact_name = raw_name.replace("confidence_", "")

                design_name = (
                    _normalize_boltzgen_design_name(artifact_name)
                    if job_context.get("stage_family") == "boltzgen"
                    else artifact_name
                )
                
                # Skip input templates (no numeric suffix) - these are not actual designs
                # Actual designs are named like: boltzgen_input_0, boltzgen_input_1, etc.
                import re
                if not re.search(r'_\d+$', design_name):
                    print(f"[Ingester] Skipping input template: {design_name}")
                    continue

                # Fold-CP publishes confidence and structures into separate trees.
                # Restrict native nested matches to the corresponding DP shard.
                fold_cp_structure = None
                if is_fold_cp and search_dir == output_path / "json_files" / "predictions":
                    relative_parent = json_file.parent.relative_to(search_dir)
                    for structure_root in (output_path / "cif_files" / "predictions", output_path / "pdb_files" / "predictions"):
                        scope = structure_root / relative_parent
                        if not scope.is_dir():
                            continue
                        direct = [scope / f"{artifact_name}.cif", scope / f"{artifact_name}.pdb"]
                        matches = [candidate for candidate in direct if candidate.is_file()]
                        if not matches and relative_parent != Path('.'):
                            matches = sorted(scope.rglob(f"{artifact_name}.cif")) + sorted(scope.rglob(f"{artifact_name}.pdb"))
                        if len(matches) > 1:
                            raise ValueError(f"Ambiguous Fold-CP structures for {json_file}: {matches}")
                        if matches:
                            fold_cp_structure = matches[0]
                            design_name = fold_cp_name(fold_cp_structure, structure_root)
                            break
                    if fold_cp_structure is None:
                        continue

                existing_fold_cp = fold_cp_by_path.get(str(fold_cp_structure)) if fold_cp_structure else None
                if fold_cp_structure and not existing_fold_cp:
                    named_row = fold_cp_by_name.get(design_name)
                    from services.storage_paths import same_storage_path
                    if named_row and same_storage_path(named_row.pdb_path, fold_cp_structure):
                        existing_fold_cp = named_row
                if design_name in ingested_names and not existing_fold_cp:
                    metric_results_found = True
                    continue
                from services.storage_paths import same_storage_path
                if existing_fold_cp and same_storage_path(existing_fold_cp.json_path, json_file):
                    metric_results_found = True
                    continue

                # Look for corresponding Structure (CIF preferred for complexes, PDB fallback)
                structure_candidates = [
                    search_dir / f"{design_name}.cif",
                    search_dir / f"{artifact_name}.cif",
                    output_path / "pdb_files" / f"{design_name}.cif",
                    output_path / "pdb_files" / f"{artifact_name}.cif",
                    search_dir / f"{raw_name}.pdb",
                    search_dir / f"{artifact_name}.pdb",
                    search_dir / f"{design_name}_boltzpred.pdb",
                    search_dir / f"{design_name}.pdb",
                    output_path / "pdb_files" / f"{raw_name}.pdb",
                    output_path / "pdb_files" / f"{artifact_name}.pdb",
                    output_path / "pdb_files" / f"{design_name}_boltzpred.pdb",
                    output_path / "pdb_files" / f"{design_name}.pdb",
                    output_path / "pdb_files" / "predictions" / f"{raw_name}.pdb",
                    output_path / "pdb_files" / "predictions" / f"{design_name}_boltzpred.pdb",
                    output_path / "pdb_files" / "predictions" / f"{design_name}.pdb",
                ]
                structure_path = fold_cp_structure or next((candidate for candidate in structure_candidates if candidate.exists()), None)

                if structure_path is None:
                    continue
                    
                # Read Boltz2 metrics
                with open(json_file, 'r') as f:
                    metrics = json.load(f)

                aligned_pdb_name = str(metrics.get('aligned_pdb') or '').strip()
                if aligned_pdb_name and not is_fold_cp:
                    aligned_candidate = json_file.parent / aligned_pdb_name
                    if aligned_candidate.exists():
                        structure_path = aligned_candidate

                # Boltz2 format: complex_plddt, ptm, iptm, confidence_score, complex_pde
                plddt = metrics.get('complex_plddt') or metrics.get('plddt')
                if plddt is not None and plddt <= 1.0:
                    plddt = plddt * 100.0
                
                conf_score = metrics.get('confidence_score')
                ptm = metrics.get('ptm')
                ligand_iptm = metrics.get('ligand_iptm')
                
                # NEW: Extract interface metrics
                iptm = metrics.get('iptm')
                protein_iptm = metrics.get('protein_iptm')
                complex_iplddt = metrics.get('complex_iplddt')
                complex_ipde = metrics.get('complex_ipde')
                chains_ptm = metrics.get('chains_ptm')  # dict: {"0": 0.76, "1": 0.51}
                pair_chains_iptm = metrics.get('pair_chains_iptm')  # NxN matrix
                has_clash_raw = metrics.get('full_has_clash')
                if has_clash_raw is None:
                    has_clash_raw = metrics.get('has_clash')
                disorder = metrics.get('disorder') or metrics.get('full_disorder_prob_mean')
                num_recycles = metrics.get('num_recycles')
                rmsd_overall = metrics.get('rmsd_overall') or metrics.get('boltz_overall_rmsd')
                rmsd_binder = metrics.get('rmsd_binder') or metrics.get('boltz_binder_rmsd')
                rmsd_target = metrics.get('rmsd_target') or metrics.get('protenix_target_rmsd') or metrics.get('boltz_target_rmsd')

                # Only store true PAE values. PDE/IPDE-derived summaries are not interchangeable.
                pae = metrics.get('complex_pae') or metrics.get('pae')
                
                # Look for Affinity JSON
                affinity_score = None
                binder_probability = None
                
                # Try multiple locations for affinity file
                affinity_file = search_dir / f"affinity_{design_name}.json"
                if not affinity_file.exists():
                    affinity_file = output_path / "pdb_files" / "predictions" / f"affinity_{design_name}.json"
                    
                if affinity_file.exists():
                    try:
                        with open(affinity_file, 'r') as af:
                            aff_metrics = json.load(af)
                            affinity_score = aff_metrics.get('affinity_pred_value')
                            binder_probability = aff_metrics.get('affinity_probability_binary')
                    except Exception as e:
                        print(f"[Ingester] Error parsing affinity file {affinity_file}: {e}")

                # Extract per-residue pLDDT, roles, and geometry off the event loop
                _, residue_plddt = await asyncio.to_thread(extract_plddt_from_pdb, structure_path)
                structure_cdr_lengths = await asyncio.to_thread(_parse_hlt_cdr_lengths, Path(structure_path))
                
                structure_role_fields = await asyncio.to_thread(
                    _resolve_validation_structure_role_fields,
                    structure_path=Path(structure_path),
                    job_params=job_params,
                    detected_antibody_chains=detected_antibody_chains,
                    detected_target_chain=detected_target_chain,
                )
                geometry_fields = dict(structure_role_fields)
                if allow_validation_interface_metrics:
                    geometry_fields.update(
                        await asyncio.to_thread(
                            _compute_validation_geometry_fields,
                            structure_path=Path(structure_path),
                            job_params=job_params,
                            detected_antibody_chains=structure_role_fields.get("detected_antibody_chains"),
                            detected_target_chain=structure_role_fields.get("detected_target_chain"),
                            epitope_residues=epitope_residues,
                        )
                    )
                
                # Create design
                lineage = await _resolve_parent_design_lineage(
                    session,
                    job_context,
                    design_name,
                    cache=lineage_cache,
                )
                fam_json_path = _find_fampnn_sidecar_path(Path(structure_path), output_path)
                fam_payload = _load_json_payload(fam_json_path)
                fam_metrics = _extract_fampnn_metrics(fam_payload, Path(structure_path))
                fampnn_record = _build_fampnn_payload(fam_payload, fam_metrics)
                boltzgen_mode = str(job_params.get("boltzgen_mode") or "").strip().lower()
                fam_provenance: Dict[str, Any] = {
                    "source": (
                        "fampnn"
                        if fampnn_record and fampnn_record.get("fampnn_avg_psce") is not None
                        else ("boltzgen" if job_context.get("stage_family") == "boltzgen" else "loose_file")
                    ),
                    "structure_path": str(structure_path),
                }
                if job_context.get("stage_family") == "boltzgen":
                    fam_provenance["generator_family"] = "boltzgen"
                if boltzgen_mode:
                    fam_provenance["generator_mode"] = boltzgen_mode
                if lineage.get("source_design_name"):
                    fam_provenance["source_design_name"] = lineage["source_design_name"]
                if lineage.get("source_pdb_path"):
                    fam_provenance["source_pdb_path"] = lineage["source_pdb_path"]
                if fampnn_record:
                    fam_provenance["fampnn"] = fampnn_record
                combined_confidence = dict(metrics) if isinstance(metrics, dict) else {}
                if fampnn_record:
                    combined_confidence["fampnn"] = fampnn_record
                aligned_error_fields = await asyncio.to_thread(
                    _strict_aligned_error_fields,
                    structure_path=Path(structure_path),
                    summary_json_path=Path(json_file) if json_file else None,
                    detected_antibody_chains=structure_role_fields.get("detected_antibody_chains"),
                    detected_target_chain=structure_role_fields.get("detected_target_chain"),
                )

                design = Design(
                    id=str(uuid.uuid4()),
                    job_id=job_id,
                    name=design_name,
                    pdb_path=_portable_design_path(structure_path),
                    json_path=_portable_design_path(json_file) if json_file else (_portable_design_path(fam_json_path) if fam_json_path.exists() else None),
                    producer_model_id="boltz_cp_experimental" if is_fold_cp else "boltz2",
                    
                    # Backbone grouping
                    backbone_id=parse_backbone_id(design_name),
                    **_design_lineage_fields(
                        job_context,
                        lineage,
                        producer_job=current_job,
                        producer_payload=metrics,
                    ),
                    stage_family=(metrics.get("stage_family") or job_context.get("stage_family")),
                    stage_mode=(metrics.get("stage_mode") or job_context.get("stage_mode")),
                    selected_loop_scope=job_context.get("selected_loop_scope"),
                    provenance={
                        **job_context.get("provenance", {}),
                        **fam_provenance,
                    },
                    confidence_metrics=combined_confidence or None,
                    **_geometry_design_fields(geometry_fields),
                    **aligned_error_fields,

                    # Metrics
                    plddt_overall=safe_float(plddt),
                    pae_overall=safe_float(pae),
                    ptm=safe_float(ptm),
                    conf_score=safe_float(conf_score),
                    ligand_iptm=safe_float(ligand_iptm),
                    rmsd_overall=safe_float(rmsd_overall),
                    rmsd_binder=safe_float(rmsd_binder),
                    rmsd_target=safe_float(rmsd_target),
                    affinity_score=safe_float(affinity_score),
                    binder_probability=safe_float(binder_probability),
                    residue_plddt=residue_plddt,
                    
                    # NEW: Interface metrics
                    iptm=safe_float(iptm),
                    protein_iptm=safe_float(protein_iptm),
                    complex_iplddt=safe_float(complex_iplddt),
                    complex_ipde=safe_float(complex_ipde),
                    chains_ptm=chains_ptm,
                    pair_chains_iptm=pair_chains_iptm,
                    disorder=safe_float(disorder),
                    num_recycles=safe_int(num_recycles),
                    has_clash=(bool(has_clash_raw) if has_clash_raw is not None else None),
                    binder_length=fam_metrics.get("binder_length"),
                    antibody_type=_infer_antibody_type_from_job_params(job_params),
                    cdr_h1_length=structure_cdr_lengths.get("H1"),
                    cdr_h2_length=structure_cdr_lengths.get("H2"),
                    cdr_h3_length=structure_cdr_lengths.get("H3"),
                    cdr_l1_length=structure_cdr_lengths.get("L1"),
                    cdr_l2_length=structure_cdr_lengths.get("L2"),
                    cdr_l3_length=structure_cdr_lengths.get("L3"),
                    
                    # Defaults for others
                    is_favorite=False,
                    created_at=datetime.utcnow()
                )
                
                if existing_fold_cp:
                    # Project native metrics onto the retained structure without replacing
                    # its identity, annotations, or unrelated lineage.
                    for field in (
                        "json_path", "producer_model_id",
                        "plddt_overall", "pae_overall", "ptm", "conf_score", "ligand_iptm",
                        "rmsd_overall", "rmsd_binder", "rmsd_target", "affinity_score",
                        "binder_probability", "residue_plddt", "iptm", "protein_iptm",
                        "complex_iplddt", "complex_ipde", "chains_ptm", "pair_chains_iptm",
                        "disorder", "num_recycles", "has_clash", "binder_length",
                        "cdr_h1_length", "cdr_h2_length", "cdr_h3_length",
                        "cdr_l1_length", "cdr_l2_length", "cdr_l3_length",
                        *aligned_error_fields.keys(), *_geometry_design_fields(geometry_fields).keys(),
                    ):
                        value = getattr(design, field)
                        if value is not None:
                            setattr(existing_fold_cp, field, value)
                    existing_fold_cp.confidence_metrics = {
                        **(existing_fold_cp.confidence_metrics or {}), **(design.confidence_metrics or {})
                    }
                    existing_fold_cp.provenance = {**fam_provenance, **(existing_fold_cp.provenance or {})}
                    designs_enriched += 1
                else:
                    session.add(design)
                    designs_created += 1
                    if is_fold_cp:
                        fold_cp_by_path[str(structure_path)] = design
                        fold_cp_by_name[design_name] = design
                ingested_names.add(design_name)

            except Exception as e:
                print(f"[Ingester] Error parsing Boltz2 file {json_file}: {e}")
        
        # PROTENIX: Current CLI emits *_summary_confidence_sample_*.json alongside
        # *_sample_*.cif in predictions/. Keep legacy confidence.json parsing too.
        protenix_jsons = set()
        if search_dir.name in {"pdb_files", "predictions", "validated_designs", "collected"}:
            for json_path in search_dir.rglob("*_summary_confidence_sample_*.json"):
                protenix_jsons.add(json_path)
            for json_path in search_dir.rglob("*_summary_confidences.json"):
                protenix_jsons.add(json_path)
            for sub in search_dir.iterdir():
                if sub.is_dir():
                    conf_json = sub / "confidence.json"
                    if conf_json.exists():
                        protenix_jsons.add(conf_json)
        else:
            for json_path in search_dir.glob("*_summary_confidence_sample_*.json"):
                protenix_jsons.add(json_path)
            for json_path in search_dir.glob("*_summary_confidences.json"):
                protenix_jsons.add(json_path)
            conf_json = search_dir / "confidence.json"
            if conf_json.exists():
                protenix_jsons.add(conf_json)

        for json_file in sorted(protenix_jsons):
            try:
                structure_path = None
                design_name = json_file.parent.name
                stem = json_file.stem

                # New format:
                #   <name>_summary_confidence_sample_<rank>.json
                #   <name>_sample_<rank>.cif
                if "_summary_confidence_sample_" in stem or stem.endswith("_summary_confidences"):
                    if "_summary_confidence_sample_" in stem:
                        base_name, sample_rank = stem.rsplit("_summary_confidence_sample_", 1)
                        design_name = f"{base_name}_sample_{sample_rank}"
                    else:
                        design_name = stem[: -len("_summary_confidences")]
                    candidate = json_file.with_name(f"{design_name}.cif")
                    if not candidate.exists():
                        candidate = json_file.with_name(f"{design_name}.pdb")
                    if candidate.exists():
                        structure_path = candidate
                        # The publication transport retains the native task/seed
                        # hierarchy. Rank alone is not a candidate identity. Keep
                        # historical flat names unchanged; nested names retain the
                        # full relative identity in a filesystem-safe projection.
                        publication_root = output_path / "pdb_files" / "predictions"
                        if candidate.is_relative_to(publication_root):
                            relative = candidate.relative_to(publication_root)
                            if relative.parent != Path('.'):
                                import hashlib
                                import re
                                label = re.sub(r"[^A-Za-z0-9._-]", "_", relative.with_suffix('').as_posix())[:100]
                                digest = hashlib.sha256(relative.as_posix().encode()).hexdigest()[:12]
                                _producer = _resolve_protenix_dialect_producer_model_id(current_job, job_params)
                                design_name = f"{_producer}_{label}_{digest}"

                if design_name in ingested_names:
                    metric_results_found = True
                    continue

                # Legacy format: confidence.json in per-sample subdir
                if structure_path is None:
                    cif_files = list(json_file.parent.glob("*.cif"))
                    if cif_files:
                        structure_path = cif_files[0]
                    else:
                        pdb_files = list(json_file.parent.glob("*.pdb"))
                        if not pdb_files:
                            print(f"[Ingester] No CIF/PDB found for Protenix design {design_name}")
                            continue
                        structure_path = pdb_files[0]

                # Read Protenix confidence metrics
                with open(json_file, 'r') as f:
                    metrics = json.load(f)

                aligned_pdb_name = str(metrics.get('aligned_pdb') or '').strip()
                if aligned_pdb_name:
                    aligned_candidate = json_file.parent / aligned_pdb_name
                    if aligned_candidate.exists():
                        structure_path = aligned_candidate

                # Protenix confidence keys vary across releases:
                #   current: plddt/ptm/iptm/gpde/chain_*/*_iptm/ranking_score/has_clash
                #   legacy: complex_plddt/complex_pde/...
                plddt = (
                    metrics.get('full_plddt')
                    or metrics.get('complex_plddt')
                    or metrics.get('plddt')
                    if (
                        metrics.get('full_plddt') is not None
                        or metrics.get('complex_plddt') is not None
                        or metrics.get('plddt') is not None
                    )
                    else metrics.get('mean_plddt')
                )
                if plddt is not None and plddt <= 1.0:
                    plddt = plddt * 100.0

                conf_score = (
                    metrics.get('ranking_score') if metrics.get('ranking_score') is not None
                    else metrics.get('pb_ranking_score') if metrics.get('pb_ranking_score') is not None
                    else metrics.get('confidence_score')
                )
                ptm = metrics.get('full_ptm') or metrics.get('ptm')
                iptm = metrics.get('full_iptm') or metrics.get('iptm')
                protein_iptm = metrics.get('protein_iptm')
                ligand_iptm = metrics.get('ligand_iptm')
                complex_iplddt = metrics.get('complex_iplddt')
                complex_ipde = (
                    metrics.get('complex_ipde')
                    or metrics.get('gpde')
                    or metrics.get('complex_pde')
                )
                chains_ptm = metrics.get('chain_ptm') or metrics.get('chains_ptm')
                pair_chains_iptm = metrics.get('chain_pair_iptm') or metrics.get('pair_chains_iptm')
                chain_plddt = metrics.get('chain_plddt')
                has_clash = metrics.get('full_has_clash')
                if has_clash is None:
                    has_clash = metrics.get('has_clash')
                disorder = metrics.get('disorder')
                if disorder is None:
                    disorder = metrics.get('full_disorder_prob_mean')
                if disorder is None:
                    disorder = metrics.get('fraction_disordered')
                num_recycles = metrics.get('num_recycles')
                rmsd_overall = metrics.get('rmsd_overall') or metrics.get('protenix_overall_rmsd')
                rmsd_binder = metrics.get('rmsd_binder') or metrics.get('protenix_binder_rmsd')
                rmsd_target = metrics.get('rmsd_target') or metrics.get('protenix_target_rmsd') or metrics.get('boltz_target_rmsd')

                # Only store true PAE values. gpde/PDE are different metrics and must not be
                # backfilled into the PAE column if we want strict downstream interface scoring.
                pae = metrics.get('complex_pae') or metrics.get('pae')

                # Extract per-residue pLDDT, roles, geometry, and aligned-error off the event loop
                _, residue_plddt = await asyncio.to_thread(extract_plddt_from_pdb, structure_path)
                structure_cdr_lengths = await asyncio.to_thread(_parse_hlt_cdr_lengths, Path(structure_path))

                plddt_binder = None
                plddt_target = None
                if allow_chain_ordered_metrics and isinstance(chain_plddt, list) and len(chain_plddt) >= 2:
                    plddt_binder = chain_plddt[0]
                    plddt_target = chain_plddt[1]
                    if plddt_binder is not None and plddt_binder <= 1.0:
                        plddt_binder *= 100.0
                    if plddt_target is not None and plddt_target <= 1.0:
                        plddt_target *= 100.0

                structure_role_fields = await asyncio.to_thread(
                    _resolve_validation_structure_role_fields,
                    structure_path=Path(structure_path),
                    job_params=job_params,
                    detected_antibody_chains=detected_antibody_chains,
                    detected_target_chain=detected_target_chain,
                )
                geometry_fields = (
                    await asyncio.to_thread(
                        _compute_validation_geometry_fields,
                        structure_path=Path(structure_path),
                        job_params=job_params,
                        detected_antibody_chains=structure_role_fields.get("detected_antibody_chains"),
                        detected_target_chain=structure_role_fields.get("detected_target_chain"),
                        epitope_residues=epitope_residues,
                    )
                    if allow_validation_interface_metrics else {}
                )
                lineage = await _resolve_parent_design_lineage(
                    session,
                    job_context,
                    design_name,
                    cache=lineage_cache,
                )
                aligned_error_fields = await asyncio.to_thread(
                    _strict_aligned_error_fields,
                    structure_path=Path(structure_path),
                    summary_json_path=Path(json_file),
                    detected_antibody_chains=structure_role_fields.get("detected_antibody_chains"),
                    detected_target_chain=structure_role_fields.get("detected_target_chain"),
                )

                design = Design(
                    id=str(uuid.uuid4()),
                    job_id=job_id,
                    name=design_name,
                    pdb_path=_portable_design_path(structure_path),
                    json_path=_portable_design_path(json_file),

                    backbone_id=parse_backbone_id(design_name),
                    **_design_lineage_fields(
                        job_context,
                        lineage,
                        producer_job=current_job,
                        producer_payload=metrics,
                    ),
                    stage_family=(metrics.get("stage_family") or job_context.get("stage_family")),
                    stage_mode=(metrics.get("stage_mode") or job_context.get("stage_mode")),
                    selected_loop_scope=job_context.get("selected_loop_scope"),
                    provenance=job_context.get("provenance", {}),
                    producer_model_id=_resolve_protenix_dialect_producer_model_id(
                        current_job, job_params, metrics,
                    ),
                    **_geometry_design_fields(geometry_fields),

                    plddt_overall=safe_float(plddt),
                    plddt_binder=safe_float(plddt_binder),
                    plddt_target=safe_float(plddt_target),
                    pae_overall=safe_float(pae),
                    ptm=safe_float(ptm),
                    iptm=safe_float(iptm),
                    protein_iptm=safe_float(protein_iptm),
                    rmsd_overall=safe_float(rmsd_overall),
                    rmsd_binder=safe_float(rmsd_binder),
                    rmsd_target=safe_float(rmsd_target),
                    conf_score=safe_float(conf_score),
                    ligand_iptm=safe_float(ligand_iptm),
                    complex_iplddt=safe_float(complex_iplddt),
                    complex_ipde=safe_float(complex_ipde),
                    chains_ptm=chains_ptm,
                    pair_chains_iptm=pair_chains_iptm,
                    residue_plddt=residue_plddt,
                    cdr_h1_length=structure_cdr_lengths.get("H1"),
                    cdr_h2_length=structure_cdr_lengths.get("H2"),
                    cdr_h3_length=structure_cdr_lengths.get("H3"),
                    cdr_l1_length=structure_cdr_lengths.get("L1"),
                    cdr_l2_length=structure_cdr_lengths.get("L2"),
                    cdr_l3_length=structure_cdr_lengths.get("L3"),
                    disorder=safe_float(disorder),
                    num_recycles=safe_int(num_recycles),
                    has_clash=(bool(has_clash) if has_clash is not None else None),
                    confidence_metrics=metrics,
                    **aligned_error_fields,

                    is_favorite=False,
                    created_at=datetime.utcnow()
                )

                # Store clash info in notes if present
                if has_clash:
                    design.notes = 'steric_clash_detected'

                session.add(design)
                designs_created += 1
                ingested_names.add(design_name)

            except Exception as e:
                print(f"[Ingester] Error parsing Protenix file {json_file}: {e}")
                
    # If still no designs, try just finding raw structures (e.g. valid job but missing metadata)
    if is_fold_cp or (designs_created == 0 and not metric_results_found):
        print("[Ingester] No JSON metrics found. Scanning for raw structure files...")

        # Determine job type for model-specific ingestion logic
        job_model_id = None
        try:
            job_result = await session.execute(select(Job.model_id).where(Job.id == job_id))
            job_model_id = job_result.scalar_one_or_none()
        except Exception:
            pass
        # --- Standard (non-oligo) ingestion ---
        else:
            structure_paths = []
            existing_documents = {
                str((_resolve_design_path(path) or Path(path)).resolve()) for path in (await session.scalars(
                    select(Design.pdb_path).where(Design.job_id == job_id,
                                                  Design.source_stage.is_(None))
                )).all() if path
            }

            if is_maturation_child:
                published_results_dir = output_path / "run" / "ppiflow" / "results"
                if published_results_dir.exists():
                    # For maturation children, only ingest the published final outputs.
                    # Do not recurse into the whole directory tree because that can pull
                    # in intermediate PPIFlow/redesign artifacts and misrepresent them
                    # as final matured designs.
                    approved_names = {
                        report.stem.replace("_maturation_filter", "")
                        for report in published_results_dir.glob("*_maturation_filter.json")
                    }
                    if approved_names:
                        for name in sorted(approved_names):
                            for ext in ("pdb", "cif", "mmcif"):
                                candidate = published_results_dir / f"{name}.{ext}"
                                if candidate.exists():
                                    structure_paths.append(candidate)
                                    break
                    else:
                        structure_paths.extend(sorted(published_results_dir.glob("*.pdb")))
                        structure_paths.extend(sorted(published_results_dir.glob("*.cif")))
                        structure_paths.extend(sorted(published_results_dir.glob("*.mmcif")))
                if not structure_paths:
                    print(f"[Ingester] No published maturation result structures found under {output_path}")
                    return 0

            # For non-oligo jobs: prefer a caller-selected final directory when one
            # exists, otherwise fall back to the normal output tree scan.
            if not is_maturation_child and plr_final_path is not None:
                structure_paths.extend(sorted(plr_final_path.glob("*.pdb")))
                structure_paths.extend(sorted(plr_final_path.glob("*.cif")))
                structure_paths.extend(sorted(plr_final_path.glob("*.mmcif")))

            if is_fold_cp:
                for root in (output_path / "cif_files" / "predictions", output_path / "pdb_files" / "predictions"):
                    if root.is_dir():
                        structure_paths.extend(sorted(root.rglob("*.cif")))
                        structure_paths.extend(sorted(root.rglob("*.pdb")))

            # For non-oligo jobs: prefer run/rebuilt/ over raw structures
            if not is_fold_cp and not is_maturation_child and plr_final_path is None:
                rebuilt_dir = output_path / "run" / "rebuilt"
                if rebuilt_dir.exists():
                    structure_paths.extend(list(rebuilt_dir.glob("*.pdb")))
                    nested = rebuilt_dir / "rebuilt"
                    if nested.exists():
                        structure_paths.extend(list(nested.glob("*.pdb")))
                    print(f"[Ingester] Found {len(structure_paths)} rebuilt PDBs in {rebuilt_dir}")

                if not structure_paths:
                    def _is_ingestable_raw_structure(path: Path) -> bool:
                        try:
                            rel_parts = path.relative_to(output_path).parts
                        except Exception:
                            rel_parts = path.parts
                        if not rel_parts:
                            return True
                        if rel_parts[0] in {"input", "configs", "spawn", "gates", ".nextflow"}:
                            return False
                        if path.stem in {"normalized_target", "target_template"}:
                            return False
                        return True

                    structure_paths.extend(path for path in output_path.rglob("*")
                        if path.is_file() and path.suffix.lower() in {".pdb", ".cif", ".mmcif"}
                        and _is_ingestable_raw_structure(path))

            if not structure_paths:
                print(f"[Ingester] No raw structures found under {output_path}")

            for structure_path in structure_paths:
                structure_root = output_path / structure_path.relative_to(output_path).parts[0] / "predictions" if is_fold_cp else None
                design_name = fold_cp_name(structure_path, structure_root) if is_fold_cp else structure_path.stem
                if (is_fold_cp and (str(structure_path) in fold_cp_by_path or design_name in fold_cp_by_name)) or (not is_fold_cp and str(structure_path.resolve()) in existing_documents):
                    continue

                fam_json_path = _find_fampnn_sidecar_path(structure_path, output_path)
                fam_payload = _load_json_payload(fam_json_path)
                lineage = await _resolve_parent_design_lineage(
                    session,
                    job_context,
                    design_name,
                    cache=lineage_cache,
                    structure_path=structure_path,
                    source_identity=fam_payload,
                )
                fam_metrics = _extract_fampnn_metrics(fam_payload, structure_path,
                    allow_structure_psce=job_context.get("stage_family") == "fampnn" and not is_fold_cp)
                fampnn_record = _build_fampnn_payload(fam_payload, fam_metrics)
                    
                plddt, residue_plddt = await asyncio.to_thread(extract_plddt_from_pdb, structure_path)
                if fampnn_record and str(job_context.get("stage_family") or "").strip().lower() == "fampnn":
                    if plddt is not None and plddt <= 0:
                        plddt = None
                    if isinstance(residue_plddt, list) and not any(safe_float(value) and safe_float(value) > 0 for value in residue_plddt):
                        residue_plddt = None
                structure_cdr_lengths = await asyncio.to_thread(_parse_hlt_cdr_lengths, Path(structure_path))
                epitope_contact_count = None
                epitope_min_distance = None
                if epitope_residues and structure_path:
                    epitope_contact_count, epitope_min_distance = await asyncio.to_thread(
                        calculate_epitope_contacts,
                        structure_path,
                        epitope_residues,
                        antibody_chain="A",
                        target_chain="B",
                    )

                design_provenance = {
                    **job_context.get("provenance", {}),
                    "structure_path": str(structure_path),
                }
                if lineage.get("source_design_name"):
                    design_provenance["source_design_name"] = lineage["source_design_name"]
                if lineage.get("source_pdb_path"):
                    design_provenance["source_pdb_path"] = lineage["source_pdb_path"]
                combined_confidence: Dict[str, Any] = {}
                if fampnn_record:
                    design_provenance["fampnn"] = fampnn_record
                    combined_confidence["fampnn"] = fampnn_record
                    
                design = Design(
                    id=str(uuid.uuid4()),
                    job_id=job_id,
                    name=design_name,
                    pdb_path=_portable_design_path(structure_path),
                    json_path=_portable_design_path(fam_json_path) if fam_json_path and fam_json_path.exists() else None,
                    
                    backbone_id=parse_backbone_id(design_name),
                    **_design_lineage_fields(
                        job_context,
                        lineage,
                        producer_job=current_job,
                        producer_payload=fam_payload,
                    ),
                    stage_family=((fam_payload or {}).get("stage_family") or job_context.get("stage_family")),
                    stage_mode=((fam_payload or {}).get("stage_mode") or job_context.get("stage_mode")),
                    selected_loop_scope=job_context.get("selected_loop_scope"),
                    provenance=design_provenance or None,
                    producer_model_id="boltz_cp_experimental" if is_fold_cp else _fampnn_producer_identity(fam_payload, structure_path),
                    epitope_contact_count=epitope_contact_count,
                    epitope_min_distance=epitope_min_distance,
                    
                    plddt_overall=plddt,
                    residue_plddt=residue_plddt,
                    mpnn_score=fam_metrics.get("mpnn_score"),
                    fampnn_psce=fam_metrics.get("avg_psce"),
                    binder_length=fam_metrics.get("binder_length"),
                    confidence_metrics=combined_confidence or None,
                    cdr_h1_length=structure_cdr_lengths.get("H1"),
                    cdr_h2_length=structure_cdr_lengths.get("H2"),
                    cdr_h3_length=structure_cdr_lengths.get("H3"),
                    cdr_l1_length=structure_cdr_lengths.get("L1"),
                    cdr_l2_length=structure_cdr_lengths.get("L2"),
                    cdr_l3_length=structure_cdr_lengths.get("L3"),
                    
                    is_favorite=False,
                    created_at=datetime.utcnow()
                )
                _inherit_source_design_metrics(
                    design,
                    lineage.get("source_design"),
                    structure_path=Path(structure_path),
                )
                if plr_final_path is not None:
                    # A Resequence final's structure carries no confidence of its own; its validators wrote real
                    # scores beside the job. Read them into the existing columns (best effort, never a condition).
                    from services.plr_validator_scores import apply_validator_scores
                    # A remote continuation is ingested from its nested continuation folder, but the validators wrote
                    # under the job's own output directory, so look there first and then beside the ingest root.
                    score_roots = []
                    for candidate_root in (getattr(current_job, "output_dir", None), output_path):
                        if candidate_root and Path(candidate_root) not in score_roots:
                            score_roots.append(Path(candidate_root))
                    for score_root in score_roots:
                        if apply_validator_scores(design, score_root, design_name, job_params.get("structure_validators") or ()):
                            break
                session.add(design)
                designs_created += 1
                ingested_names.add(design_name)
                if is_fold_cp:
                    fold_cp_by_path[str(structure_path)] = design
                    fold_cp_by_name[design_name] = design
                existing_documents.add(str(structure_path.resolve()))

    boltz2_accounting = await _attach_boltz2_sample_accounting(current_job, output_path, session, job_id=job_id)
    if (designs_created > 0 or designs_enriched > 0 or boltz2_accounting is not None) and commit:
        try:
            if designs_created > 0 or designs_enriched > 0:
                await _finalize_ingested_designs(session, job_id, job=current_job, output_path=output_path)
            await session.commit()
            print(f"[Ingester] Ingested {designs_created} designs from loose files for job {job_id}")
        except Exception as e:
            print(f"[Ingester] Error committing loose files: {e}")
            await session.rollback()
            raise
            
    return designs_created


def extract_pdb_files(output_path: Path) -> Path:
    """
    Extract PDB files from tar.gz archives to a pdb_files directory.
    Returns the path to the directory containing extracted PDBs.
    """
    import tarfile
    
    pdb_dir = output_path / "pdb_files"

    if not output_path.exists():
        print(f"[Ingester] Output path missing, skipping extraction: {output_path}")
        return pdb_dir
    
    # Skip if already extracted
    if pdb_dir.exists() and any(pdb_dir.glob("*.pdb")):
        print(f"[Ingester] PDB files already extracted to {pdb_dir}")
        return pdb_dir
    
    pdb_dir.mkdir(exist_ok=True)
    
    # Look for result tar.gz files to extract
    tar_locations = [
        output_path / "run" / "af2" / "af2_results.tar.gz",
        output_path / "run" / "boltz" / "boltz_results.tar.gz",
        output_path / "results" / "best_designs.tar.gz",
    ]
    
    for tar_path in tar_locations:
        if tar_path.exists():
            try:
                with tarfile.open(tar_path, 'r:gz') as tar:
                    for member in tar.getmembers():
                        if member.name.endswith('.pdb'):
                            # Extract just the filename
                            member.name = Path(member.name).name
                            tar.extract(member, pdb_dir)
                            print(f"[Ingester] Extracted {member.name}")
            except Exception as e:
                print(f"[Ingester] Error extracting {tar_path}: {e}")
    
    pdb_count = len(list(pdb_dir.glob("*.pdb")))
    print(f"[Ingester] Extracted {pdb_count} PDB files to {pdb_dir}")
    return pdb_dir


def find_pdb_path(
    output_path: Path,
    design_name: str,
    *,
    producer_output_key: str | None = None,
    producer_artifact_sha256: str | None = None,
) -> str:
    """Resolve one exact, physical published PDB or fail closed.

    The production publication layout is authoritative, while the older layouts
    remain supported only when one exact regular file exists.  A producer output
    key and digest, when projected by the workflow, bind the selected file to
    the typed terminal producer rather than to an inferred basename.
    """

    root = Path(output_path).absolute()
    raw_key = (producer_output_key or "").strip()
    if raw_key:
        if "\\" in raw_key:
            raise CanonicalPublicationError(
                "protein_design producer output key is unsafe"
            )
        key_path = Path(raw_key)
        if key_path.is_absolute() or any(part in {"", ".", ".."} for part in key_path.parts):
            raise CanonicalPublicationError(
                "protein_design producer output key is unsafe"
            )
        filename = key_path.name
    else:
        filename = f"{design_name}.pdb"
    if (
        not filename
        or Path(filename).name != filename
        or Path(filename).suffix.lower() not in ({".pdb", ".cif", ".mmcif"} if raw_key else {".pdb"})
    ):
        raise CanonicalPublicationError(
            "protein_design published structure identity is unsafe"
        )

    supported = (
        root / "results" / "best_designs" / filename,
        root / "pdb_files" / filename,
        root / "pdb_files" / "validated_designs" / filename,
        root / "best_designs" / filename,
    )
    matches: list[tuple[Path, str]] = []
    for candidate in supported:
        try:
            present = candidate.exists() or candidate.is_symlink()
        except OSError as exc:
            raise CanonicalPublicationError(
                "protein_design published structure is unsafe"
            ) from exc
        if not present:
            continue
        try:
            fd = _open_absolute_no_symlinks(candidate, directory=False)
            try:
                digest = hashlib.sha256()
                while True:
                    chunk = os.read(fd, 1024 * 1024)
                    if not chunk:
                        break
                    digest.update(chunk)
            finally:
                os.close(fd)
        except (OSError, CanonicalPublicationError) as exc:
            raise CanonicalPublicationError(
                "protein_design published structure is an unsafe symlink or non-regular file"
            ) from exc
        matches.append((candidate, digest.hexdigest()))

    if not matches:
        raise CanonicalPublicationError(
            f"protein_design published structure is missing: {filename}"
        )
    if len(matches) != 1:
        raise CanonicalPublicationError(
            f"protein_design published structure is ambiguous: {filename}"
        )

    selected, observed_sha256 = matches[0]
    expected_sha256 = (producer_artifact_sha256 or "").strip().lower()
    if expected_sha256:
        if not re.fullmatch(r"[0-9a-f]{64}", expected_sha256):
            raise CanonicalPublicationError(
                "protein_design producer artifact SHA-256 is invalid"
            )
        if observed_sha256 != expected_sha256:
            raise CanonicalPublicationError(
                "protein_design published structure SHA-256 contradicts producer identity"
            )
    return os.fspath(selected)


def safe_float(value) -> Optional[float]:
    """Safely convert to float, returning None on failure."""
    if value is None or value == '' or value == 'NA' or value == 'nan':
        return None
    try:
        return float(value)
    except (ValueError, TypeError):
        return None


def safe_int(value) -> Optional[int]:
    """Safely convert to int, returning None on failure."""
    if value is None or value == '' or value == 'NA' or value == 'nan':
        return None
    try:
        return int(float(value))  # Handle "3.0" -> 3
    except (ValueError, TypeError):
        return None


def extract_plddt_from_pdb(pdb_path):
    """
    Extract pLDDT from structure B-factors.
    Supports both PDB and CIF files via Biotite, with fallback to manual parsing.
    Returns (avg_plddt, per_residue_array).
    """
    path = Path(pdb_path) if not isinstance(pdb_path, Path) else pdb_path
    
    # Try Biotite first (handles PDB and CIF)
    try:
        from .structure_utils import get_residue_plddt
        avg_plddt, per_residue = get_residue_plddt(path)
        if avg_plddt is not None:
            return avg_plddt, per_residue
    except ImportError:
        pass  # Biotite not available, fall through to manual
    except Exception as e:
        print(f"[Ingester] Biotite extraction failed for {path}, trying manual: {e}")
    
    # Fallback: Manual PDB parsing (only works for .pdb files)
    if not str(path).lower().endswith('.pdb'):
        print(f"[Ingester] Cannot manually parse non-PDB file: {path}")
        return None, None
        
    try:
        residue_scores = []  # One score per residue (CA atom)
        all_scores = []  # All atom scores for average
        
        with open(path, 'r') as f:
            for line in f:
                if line.startswith("ATOM  ") or line.startswith("HETATM"):
                    # B-factor is columns 61-66 (1-indexed) -> 60-66 (0-indexed)
                    try:
                        bfactor = float(line[60:66].strip())
                        all_scores.append(bfactor)
                        
                        # Extract CA atoms only for per-residue (one per residue)
                        atom_name = line[12:16].strip()
                        if atom_name == "CA":
                            residue_scores.append(round(bfactor, 2))
                    except ValueError:
                        pass
        
        avg_plddt = sum(all_scores) / len(all_scores) if all_scores else None
        per_residue = residue_scores if residue_scores else None
        
        return avg_plddt, per_residue
    except Exception:
        return None, None


async def get_job_summary_metrics(output_dir: str) -> dict:
    """
    Read success_metrics.json for job summary stats.
    """
    metrics_path = _resolve_ingester_output_dir(output_dir) / "results" / "success_metrics.json"
    
    if not metrics_path.exists():
        return {}
    
    try:
        with open(metrics_path, 'r') as f:
            return json.load(f)
    except Exception as e:
        print(f"[Ingester] Error reading metrics: {e}")
        return {}


# Public service-layer exports (R32) for helpers consumed by result_state_integrity and stage_review.
parse_job_params = _parse_job_params


async def publish_primary_results(*args, **kwargs):
    return await _publish_primary_results(*args, **kwargs)

apply_ppiflow_filter_fields = _apply_ppiflow_filter_fields
apply_ppiflow_score_fields = _apply_ppiflow_score_fields
design_lineage_fields = _design_lineage_fields
inherit_source_design_metrics = _inherit_source_design_metrics
parse_hlt_cdr_lengths = _parse_hlt_cdr_lengths
resolve_parent_design_lineage = _resolve_parent_design_lineage
job_stage_context = _job_stage_context
