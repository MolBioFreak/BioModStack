#!/usr/bin/env python3
"""
Score and optionally filter RFantibody backbone outputs before sequence design.

This is intentionally coarse. The goal is to remove obviously detached or badly
placed backbones before expensive downstream stages, not to rank final binders.
"""

from __future__ import annotations

import argparse
import csv
import json
import re
import shutil
import sys
from pathlib import Path
from typing import Any

import numpy as np

CODE_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(CODE_ROOT / "platform" / "api"))

try:
    from services.structure_utils import load_structure  # type: ignore
except Exception as exc:  # pragma: no cover - import failure should be explicit at runtime
    raise SystemExit(f"Failed to import structure_utils helpers: {exc}")


def parse_residue_list(raw: str) -> list[str]:
    return [item.strip() for item in (raw or "").split(",") if item.strip()]


def normalize_chain_hint(raw: str) -> str | None:
    if not raw:
        return None
    parts = [part.strip() for part in raw.split(",") if part.strip()]
    return parts[0] if parts else None


def parse_chain_hints(raw: str | list[str] | tuple[str, ...] | None) -> list[str]:
    if not raw:
        return []
    if isinstance(raw, (list, tuple)):
        tokens = [str(part).strip() for part in raw if str(part).strip()]
    else:
        tokens = [part.strip() for part in re.split(r"[,;|\s]+", str(raw)) if part.strip()]
    ordered: list[str] = []
    seen: set[str] = set()
    for token in tokens:
        if token in seen:
            continue
        seen.add(token)
        ordered.append(token)
    return ordered


def normalize_screen_reference_scope(raw: str | None) -> str:
    value = str(raw or "").strip().lower()
    if value in {"whole", "full", "framework", "framework_inclusive", "whole_antibody"}:
        return "whole_antibody"
    return "cdr_loops"


def normalize_ins_code(raw: Any) -> str:
    val = str(raw or '').strip()
    return '' if val in {'', '.', '?'} else val


def atom_residue_keys(atoms) -> list[tuple[str, int, str]]:
    if len(atoms) == 0:
        return []
    has_ins = (
        'ins_code' in atoms.get_annotation_categories()
        if hasattr(atoms, 'get_annotation_categories')
        else hasattr(atoms, 'ins_code')
    )
    ins_codes = atoms.ins_code.tolist() if has_ins else [''] * len(atoms)
    return [
        (str(cid), int(rid), normalize_ins_code(ic))
        for cid, rid, ic in zip(atoms.chain_id.tolist(), atoms.res_id.tolist(), ins_codes)
    ]


def mask_by_residue_keys(atoms, selected_keys: set[tuple[str, int, str]]) -> np.ndarray:
    if len(atoms) == 0 or not selected_keys:
        return np.zeros(len(atoms), dtype=bool)
    return np.array([key in selected_keys for key in atom_residue_keys(atoms)], dtype=bool)


def parse_residue_specs(epitope_residues: list[str]) -> list[tuple[str | None, int, str]]:
    specs: list[tuple[str | None, int, str]] = []
    for res_spec in epitope_residues:
        for raw_token in str(res_spec or '').split(','):
            raw = raw_token.strip()
            if not raw:
                continue
            colon_range = re.fullmatch(r'([^:\s]+)\s*:\s*(-?\d+)\s*(?:-|\.\.)\s*(-?\d+)', raw)
            if colon_range:
                chain_id = colon_range.group(1)
                start_num, end_num = int(colon_range.group(2)), int(colon_range.group(3))
                lo, hi = (start_num, end_num) if start_num <= end_num else (end_num, start_num)
                for num in range(lo, hi + 1):
                    specs.append((chain_id, num, ''))
                continue
            colon_single = re.fullmatch(r'([^:\s]+)\s*:\s*(-?\d+)([A-Za-z]?)', raw)
            if colon_single:
                specs.append((colon_single.group(1), int(colon_single.group(2)), colon_single.group(3)))
                continue
            compact_range = re.fullmatch(r'([A-Za-z]+)(-?\d+)(?:-|\.\.)(-?\d+)', raw)
            if compact_range:
                chain_id = compact_range.group(1)
                start_num, end_num = int(compact_range.group(2)), int(compact_range.group(3))
                lo, hi = (start_num, end_num) if start_num <= end_num else (end_num, start_num)
                for num in range(lo, hi + 1):
                    specs.append((chain_id, num, ''))
                continue
            compact_single = re.fullmatch(r'([A-Za-z]+)(-?\d+)([A-Za-z]?)', raw)
            if compact_single:
                specs.append((compact_single.group(1), int(compact_single.group(2)), compact_single.group(3)))
                continue
            bare_range = re.fullmatch(r'(-?\d+)(?:-|\.\.)(-?\d+)', raw)
            if bare_range:
                start_num, end_num = int(bare_range.group(1)), int(bare_range.group(2))
                lo, hi = (start_num, end_num) if start_num <= end_num else (end_num, start_num)
                for num in range(lo, hi + 1):
                    specs.append((None, num, ''))
                continue
            bare_single = re.fullmatch(r'(-?\d+)([A-Za-z]?)', raw)
            if bare_single:
                specs.append((None, int(bare_single.group(1)), bare_single.group(2)))
    return specs


def parse_residue_numbers(epitope_residues: list[str]) -> set[int]:
    return {res_id for _chain_id, res_id, _ins_code in parse_residue_specs(epitope_residues)}


def unique_residue_ids(ca_atoms) -> list[int]:
    seen: list[int] = []
    for res_id in ca_atoms.res_id.tolist():
        res_id = int(res_id)
        if not seen or seen[-1] != res_id:
            seen.append(res_id)
    return seen


def unique_residue_keys(ca_atoms) -> list[tuple[int, str]]:
    seen: list[tuple[int, str]] = []
    seen_set: set[tuple[int, str]] = set()
    for _cid, res_id, ins_code in atom_residue_keys(ca_atoms):
        key = (res_id, ins_code)
        if key not in seen_set:
            seen_set.add(key)
            seen.append(key)
    return seen


def format_residue_label(atom) -> str:
    chain_id = str(getattr(atom, 'chain_id', '') or '')
    res_id = int(getattr(atom, 'res_id', 0))
    ins_code = normalize_ins_code(getattr(atom, 'ins_code', ''))
    res_name = str(getattr(atom, 'res_name', '') or '').strip()
    if res_name:
        return f'{chain_id}{res_id}{ins_code}:{res_name}'
    return f'{chain_id}{res_id}{ins_code}'


def format_atom_label(atom) -> str:
    residue_label = format_residue_label(atom)
    atom_name = str(getattr(atom, 'atom_name', '') or '').strip()
    return f'{residue_label}:{atom_name}' if atom_name else residue_label

def parse_hlt_loop_residue_ids(pdb_path: Path) -> dict[str, set[int]]:
    loop_residues: dict[str, set[int]] = {}
    try:
        with open(pdb_path, "r") as handle:
            for line in handle:
                if not line.startswith("REMARK PDBinfo-LABEL:"):
                    continue
                parts = line.split()
                if len(parts) < 4:
                    continue
                try:
                    residue_id = int(parts[2])
                except ValueError:
                    continue
                loop_id = parts[3].strip().upper()
                if loop_id in {"H1", "H2", "H3", "L1", "L2", "L3"}:
                    loop_residues.setdefault(loop_id, set()).add(residue_id)
    except Exception:
        return {}
    return loop_residues


def nearest_pair_details(query_atoms, target_atoms) -> dict[str, Any]:
    if len(query_atoms) == 0 or len(target_atoms) == 0:
        return {
            "distance": None,
            "query_residue": None,
            "target_residue": None,
            "query_atom": None,
            "target_atom": None,
        }

    pairwise_distances = np.linalg.norm(
        query_atoms.coord[:, None, :] - target_atoms.coord[None, :, :],
        axis=2,
    )
    query_idx, target_idx = np.unravel_index(np.argmin(pairwise_distances), pairwise_distances.shape)
    query_atom = query_atoms[query_idx]
    target_atom = target_atoms[target_idx]
    return {
        "distance": float(pairwise_distances[query_idx, target_idx]),
        "query_residue": format_residue_label(query_atom),
        "target_residue": format_residue_label(target_atom),
        "query_atom": format_atom_label(query_atom),
        "target_atom": format_atom_label(target_atom),
    }


def calculate_radius_of_gyration(coords: np.ndarray) -> float | None:
    if coords.size == 0:
        return None
    centroid = np.mean(coords, axis=0)
    squared_distances = np.sum((coords - centroid) ** 2, axis=1)
    return float(np.sqrt(np.mean(squared_distances)))


def calculate_centroid_distance(query_ca, target_ca) -> float | None:
    if len(query_ca) == 0 or len(target_ca) == 0:
        return None
    return float(np.linalg.norm(np.mean(query_ca.coord, axis=0) - np.mean(target_ca.coord, axis=0)))


def summarize_query_geometry(
    query_ca,
    query_atoms,
    epitope_ca,
    epitope_atoms,
    target_ca,
    target_atoms,
    epitope_contact_distance_threshold: float,
    target_contact_distance_threshold: float,
) -> dict[str, Any]:
    if len(query_ca) == 0:
        return {
            "reference_residue_count": 0,
            "epitope_contact_count": 0,
            "epitope_min_distance": None,
            "epitope_min_atom_distance": None,
            "epitope_nearest_antibody_residue": None,
            "epitope_nearest_target_residue": None,
            "epitope_nearest_antibody_atom": None,
            "epitope_nearest_target_atom": None,
            "epitope_centroid_distance": None,
            "target_contact_count": 0,
            "target_min_distance": None,
            "target_min_atom_distance": None,
            "target_nearest_antibody_residue": None,
            "target_nearest_target_residue": None,
            "target_nearest_antibody_atom": None,
            "target_nearest_target_atom": None,
            "target_centroid_distance": None,
        }

    query_coords = query_ca.coord
    target_pairwise = np.linalg.norm(
        query_coords[:, None, :] - target_ca.coord[None, :, :],
        axis=2,
    )
    min_target_distances = np.min(target_pairwise, axis=1)
    target_ca_nearest = nearest_pair_details(query_ca, target_ca)
    target_atom_nearest = nearest_pair_details(query_atoms, target_atoms)

    epitope_contact_count = 0
    epitope_min_distance: float | None = None
    epitope_ca_nearest = {
        "distance": None,
        "query_residue": None,
        "target_residue": None,
        "query_atom": None,
        "target_atom": None,
    }
    epitope_atom_nearest = {
        "distance": None,
        "query_residue": None,
        "target_residue": None,
        "query_atom": None,
        "target_atom": None,
    }
    if len(epitope_ca) > 0:
        epitope_pairwise = np.linalg.norm(
            query_coords[:, None, :] - epitope_ca.coord[None, :, :],
            axis=2,
        )
        min_epitope_distances = np.min(epitope_pairwise, axis=1)
        epitope_contact_count = int(np.sum(min_epitope_distances < epitope_contact_distance_threshold))
        epitope_min_distance = float(np.min(min_epitope_distances))
        epitope_ca_nearest = nearest_pair_details(query_ca, epitope_ca)
        if len(epitope_atoms) > 0:
            epitope_atom_nearest = nearest_pair_details(query_atoms, epitope_atoms)

    return {
        "reference_residue_count": int(len(query_ca)),
        "epitope_contact_count": epitope_contact_count,
        "epitope_min_distance": epitope_min_distance,
        "epitope_min_atom_distance": epitope_atom_nearest["distance"],
        "epitope_nearest_antibody_residue": epitope_ca_nearest["query_residue"],
        "epitope_nearest_target_residue": epitope_ca_nearest["target_residue"],
        "epitope_nearest_antibody_atom": epitope_atom_nearest["query_atom"],
        "epitope_nearest_target_atom": epitope_atom_nearest["target_atom"],
        "epitope_centroid_distance": calculate_centroid_distance(query_ca, epitope_ca),
        "target_contact_count": int(np.sum(min_target_distances < target_contact_distance_threshold)),
        "target_min_distance": float(np.min(min_target_distances)),
        "target_min_atom_distance": target_atom_nearest["distance"],
        "target_nearest_antibody_residue": target_ca_nearest["query_residue"],
        "target_nearest_target_residue": target_ca_nearest["target_residue"],
        "target_nearest_antibody_atom": target_atom_nearest["query_atom"],
        "target_nearest_target_atom": target_atom_nearest["target_atom"],
        "target_centroid_distance": calculate_centroid_distance(query_ca, target_ca),
    }


def per_loop_geometry_metrics(
    antibody_ca,
    antibody_atoms,
    epitope_ca,
    epitope_atoms,
    target_ca,
    target_atoms,
    antibody_chain_ids: list[str],
    loop_residue_ids: dict[str, set[int]],
    epitope_contact_distance_threshold: float,
    target_contact_distance_threshold: float,
) -> dict[str, dict[str, Any]]:
    loop_metrics: dict[str, dict[str, Any]] = {}
    heavy_chain_id = antibody_chain_ids[0] if antibody_chain_ids else "H"
    light_chain_id = antibody_chain_ids[1] if len(antibody_chain_ids) > 1 else heavy_chain_id
    for loop_id, residue_ids in loop_residue_ids.items():
        if not residue_ids:
            continue
        loop_chain = light_chain_id if loop_id.startswith("L") else heavy_chain_id
        loop_ca = antibody_ca[(antibody_ca.chain_id == loop_chain) & np.isin(antibody_ca.res_id, list(residue_ids))]
        loop_atoms = antibody_atoms[(antibody_atoms.chain_id == loop_chain) & np.isin(antibody_atoms.res_id, list(residue_ids))]
        if len(loop_ca) == 0:
            continue

        loop_metrics[loop_id] = {
            "residue_count": int(len(loop_ca)),
            **summarize_query_geometry(
                query_ca=loop_ca,
                query_atoms=loop_atoms,
                epitope_ca=epitope_ca,
                epitope_atoms=epitope_atoms,
                target_ca=target_ca,
                target_atoms=target_atoms,
                epitope_contact_distance_threshold=epitope_contact_distance_threshold,
                target_contact_distance_threshold=target_contact_distance_threshold,
            ),
        }
    return loop_metrics


def choose_headline_scope(
    requested_scope: str,
    metrics_by_scope: dict[str, dict[str, Any]],
) -> tuple[str, dict[str, Any], str | None]:
    preferred = requested_scope if requested_scope in metrics_by_scope else "cdr_loops"
    candidate = metrics_by_scope.get(preferred)
    if candidate and int(candidate.get("reference_residue_count") or 0) > 0:
        return preferred, candidate, None

    fallback = metrics_by_scope.get("whole_antibody")
    if fallback and int(fallback.get("reference_residue_count") or 0) > 0:
        return "whole_antibody", fallback, (
            None if preferred == "whole_antibody" else "missing_loop_annotations"
        )

    return preferred, candidate or {}, "no_reference_residues"


def annotate_loop_metrics(
    loop_metrics: dict[str, dict[str, Any]],
    epitope_contact_distance_threshold: float,
    target_contact_distance_threshold: float,
) -> dict[str, dict[str, Any]]:
    annotated: dict[str, dict[str, Any]] = {}
    for loop_id, raw_metrics in loop_metrics.items():
        metrics = dict(raw_metrics)
        epitope_contacts = int(metrics.get("epitope_contact_count") or 0)
        target_contacts = int(metrics.get("target_contact_count") or 0)
        epitope_min_distance = metrics.get("epitope_min_distance")
        target_min_distance = metrics.get("target_min_distance")

        has_epitope_contacts = epitope_contacts > 0
        has_target_contacts = target_contacts > 0
        within_epitope_cutoff = (
            epitope_min_distance is not None
            and float(epitope_min_distance) <= float(epitope_contact_distance_threshold)
        )
        within_target_cutoff = (
            target_min_distance is not None
            and float(target_min_distance) <= float(target_contact_distance_threshold)
        )

        redesign_reasons: list[str] = []
        if not has_target_contacts:
            redesign_reasons.append("no_target_contacts")
        if not has_epitope_contacts:
            redesign_reasons.append("no_epitope_contacts")
        if epitope_min_distance is None or float(epitope_min_distance) > float(epitope_contact_distance_threshold):
            redesign_reasons.append("epitope_far")
        if target_min_distance is None or float(target_min_distance) > float(target_contact_distance_threshold):
            redesign_reasons.append("target_far")

        if has_epitope_contacts:
            engagement_label = "engaged"
        elif has_target_contacts and within_epitope_cutoff:
            engagement_label = "proximal"
        elif has_target_contacts:
            engagement_label = "off_epitope"
        else:
            engagement_label = "detached"

        redesign_candidate = engagement_label in {"off_epitope", "detached"}
        metrics.update({
            "has_epitope_contacts": has_epitope_contacts,
            "has_target_contacts": has_target_contacts,
            "within_epitope_cutoff": within_epitope_cutoff,
            "within_target_cutoff": within_target_cutoff,
            "engagement_label": engagement_label,
            "redesign_candidate": redesign_candidate,
            "redesign_reason": ",".join(dict.fromkeys(redesign_reasons)) if redesign_candidate else None,
        })
        annotated[loop_id] = metrics
    return annotated


def build_loop_screening_summary(
    loop_metrics: dict[str, dict[str, Any]],
    metrics_by_scope: dict[str, dict[str, Any]],
    requested_scope: str,
    effective_scope: str,
    scope_fallback_reason: str | None,
) -> dict[str, Any]:
    redesign_candidate_loops = sorted(
        loop_id for loop_id, metrics in loop_metrics.items() if metrics.get("redesign_candidate") is True
    )
    engaged_loops = sorted(
        loop_id for loop_id, metrics in loop_metrics.items() if metrics.get("engagement_label") == "engaged"
    )

    def best_loop(metric_key: str, higher_is_better: bool) -> str | None:
        candidates = [
            (loop_id, metrics.get(metric_key))
            for loop_id, metrics in loop_metrics.items()
            if metrics.get(metric_key) is not None
        ]
        if not candidates:
            return None
        sorted_candidates = sorted(
            candidates,
            key=lambda item: float(item[1]),
            reverse=higher_is_better,
        )
        return sorted_candidates[0][0]

    return {
        "requested_scope": requested_scope,
        "effective_scope": effective_scope,
        "scope_fallback_reason": scope_fallback_reason,
        "headline_metrics_by_scope": metrics_by_scope,
        "framework_only_target_contact_count": max(
            0,
            int(metrics_by_scope.get("whole_antibody", {}).get("target_contact_count") or 0)
            - int(metrics_by_scope.get("cdr_loops", {}).get("target_contact_count") or 0),
        ),
        "framework_only_epitope_contact_count": max(
            0,
            int(metrics_by_scope.get("whole_antibody", {}).get("epitope_contact_count") or 0)
            - int(metrics_by_scope.get("cdr_loops", {}).get("epitope_contact_count") or 0),
        ),
        "engaged_loops": engaged_loops,
        "redesign_candidate_loops": redesign_candidate_loops,
        "loop_ids": sorted(loop_metrics.keys()),
        "best_epitope_loop": best_loop("epitope_contact_count", higher_is_better=True),
        "closest_epitope_loop": best_loop("epitope_min_distance", higher_is_better=False),
        "best_target_loop": best_loop("target_contact_count", higher_is_better=True),
        "closest_target_loop": best_loop("target_min_distance", higher_is_better=False),
    }


def build_hotspot_screening_summary(
    hotspot_metrics_by_scope: dict[str, dict[str, dict[str, Any]]],
    hotspot_covered_count_by_scope: dict[str, int],
    effective_scope: str,
) -> dict[str, Any]:
    return {
        "effective_scope": effective_scope,
        "hotspot_covered_count_by_scope": hotspot_covered_count_by_scope,
        "hotspot_metrics_by_scope": hotspot_metrics_by_scope,
    }


def per_hotspot_metrics(
    antibody_ca,
    antibody_atoms,
    target_ca,
    target_atoms,
    epitope_residue_keys: set[tuple[str, int, str]],
    epitope_contact_distance_threshold: float,
) -> tuple[dict[str, dict[str, Any]], int]:
    hotspot_metrics: dict[str, dict[str, Any]] = {}
    covered_count = 0
    if not epitope_residue_keys:
        return hotspot_metrics, covered_count

    for residue_key in sorted(epitope_residue_keys):
        hotspot_ca = target_ca[mask_by_residue_keys(target_ca, {residue_key})]
        hotspot_atoms = target_atoms[mask_by_residue_keys(target_atoms, {residue_key})]
        if len(hotspot_ca) == 0:
            continue
        label = format_residue_label(hotspot_ca[0])
        ca_nearest = nearest_pair_details(antibody_ca, hotspot_ca)
        atom_nearest = nearest_pair_details(antibody_atoms, hotspot_atoms) if len(hotspot_atoms) > 0 else {
            'distance': None,
            'query_residue': None,
            'target_residue': None,
            'query_atom': None,
            'target_atom': None,
        }
        ca_min = ca_nearest['distance']
        if ca_min is not None and float(ca_min) < float(epitope_contact_distance_threshold):
            covered_count += 1
        hotspot_metrics[label] = {
            'ca_min_distance': ca_min,
            'atom_min_distance': atom_nearest['distance'],
            'nearest_antibody_residue': ca_nearest['query_residue'],
            'nearest_antibody_atom': atom_nearest['query_atom'],
        }
    return hotspot_metrics, covered_count


def infer_antibody_chains(
    all_chains: list[str],
    antibody_chain_hint: str | list[str] | tuple[str, ...] | None,
    target_chain_hint: str | list[str] | tuple[str, ...] | None = None,
) -> list[str]:
    explicit_antibody_chains: list[str] = []
    for chain_id in parse_chain_hints(antibody_chain_hint):
        if chain_id in all_chains and chain_id not in explicit_antibody_chains:
            explicit_antibody_chains.append(chain_id)
    if explicit_antibody_chains:
        return explicit_antibody_chains

    excluded_targets = set(parse_chain_hints(target_chain_hint))
    antibody_chains: list[str] = []
    for chain_id in ['H', 'L']:
        if chain_id in all_chains and chain_id not in excluded_targets and chain_id not in antibody_chains:
            antibody_chains.append(chain_id)
    if antibody_chains:
        return antibody_chains

    if 'A' in all_chains and 'A' not in excluded_targets:
        return ['A']

    if excluded_targets & set(all_chains):
        remaining = [chain_id for chain_id in all_chains if chain_id not in excluded_targets]
        if remaining:
            return [remaining[0]]

    for chain_id in ['H', 'L', 'A']:
        if chain_id in all_chains and chain_id not in antibody_chains:
            antibody_chains.append(chain_id)
    return antibody_chains


def infer_target_chains(
    all_chains: list[str],
    antibody_chain_ids: list[str],
    target_chain_hint: str | list[str] | tuple[str, ...] | None,
    epitope_residues: list[str],
) -> list[str]:
    explicit_targets: list[str] = []
    for hinted_chain in parse_chain_hints(target_chain_hint):
        if hinted_chain in all_chains and hinted_chain not in antibody_chain_ids and hinted_chain not in explicit_targets:
            explicit_targets.append(hinted_chain)
    if explicit_targets:
        return explicit_targets

    epitope_chains: list[str] = []
    for chain_id, _resnum, _ins_code in parse_residue_specs(epitope_residues):
        if chain_id and chain_id in all_chains and chain_id not in antibody_chain_ids and chain_id not in epitope_chains:
            epitope_chains.append(chain_id)
    if epitope_chains:
        return epitope_chains

    non_antibody_chains = [chain_id for chain_id in all_chains if chain_id not in antibody_chain_ids]
    for preferred_chain in ['B', 'T']:
        if preferred_chain in non_antibody_chains:
            return [preferred_chain]

    return [non_antibody_chains[0]] if non_antibody_chains else []


def infer_target_chain(
    all_chains: list[str],
    antibody_chain_ids: list[str],
    target_chain_hint: str | list[str] | tuple[str, ...] | None,
    epitope_residues: list[str],
) -> str | None:
    resolved = infer_target_chains(all_chains, antibody_chain_ids, target_chain_hint, epitope_residues)
    return resolved[0] if resolved else None


def map_epitope_residue_numbers(
    epitope_residues: list[str],
    design_target_ca,
    target_chain_id: str | list[str] | tuple[str, ...],
    reference_target_pdb: Path | None,
    reference_target_chain: str | list[str] | tuple[str, ...] | None,
) -> tuple[set[tuple[str, int, str]], str]:
    target_chain_ids = parse_chain_hints(target_chain_id)
    if not target_chain_ids and len(design_target_ca) > 0:
        target_chain_ids = list(dict.fromkeys(str(cid) for cid in design_target_ca.chain_id.tolist()))

    parsed_specs = parse_residue_specs(epitope_residues)
    if not parsed_specs:
        return set(), 'missing_reference' if reference_target_pdb is None else 'none'

    design_target_keys = set(atom_residue_keys(design_target_ca))
    direct_hits_per_spec: list[list[tuple[str, int, str]]] = []
    direct_matched_keys: set[tuple[str, int, str]] = set()
    has_direct_miss = False

    for spec_chain, resnum, ins_code in parsed_specs:
        if spec_chain is not None:
            hits = (
                [(spec_chain, resnum, ins_code)]
                if (spec_chain in target_chain_ids and (spec_chain, resnum, ins_code) in design_target_keys)
                else []
            )
        else:
            hits = [
                (tc, resnum, ins_code)
                for tc in target_chain_ids
                if (tc, resnum, ins_code) in design_target_keys
            ]
        direct_hits_per_spec.append(hits)
        if hits:
            direct_matched_keys.update(hits)
        else:
            has_direct_miss = True

    if not has_direct_miss and direct_matched_keys:
        return direct_matched_keys, 'direct'

    if reference_target_pdb is None or not Path(reference_target_pdb).exists():
        return direct_matched_keys, ('direct' if direct_matched_keys else 'missing_reference')

    reference_structure = load_structure(Path(reference_target_pdb))
    reference_chains = list(dict.fromkeys(str(chain_id) for chain_id in reference_structure.chain_id.tolist()))
    ref_hints = parse_chain_hints(reference_target_chain)

    chain_pairs: list[tuple[str, str]] = []
    paired_ref: set[str] = set()
    paired_design: set[str] = set()
    for d_chain in target_chain_ids:
        if d_chain in reference_chains:
            chain_pairs.append((d_chain, d_chain))
            paired_ref.add(d_chain)
            paired_design.add(d_chain)

    unpaired_design = [dc for dc in target_chain_ids if dc not in paired_design]
    if unpaired_design:
        candidate_refs = [rc for rc in ref_hints if rc in reference_chains and rc not in paired_ref]
        if len(candidate_refs) < len(unpaired_design):
            spec_refs = list(
                dict.fromkeys(
                    sc for sc, _r, _i in parsed_specs
                    if sc and sc in reference_chains and sc not in paired_ref and sc not in candidate_refs
                )
            )
            candidate_refs.extend(spec_refs)
        if not candidate_refs and len(unpaired_design) == 1:
            remaining_refs = [rc for rc in reference_chains if rc not in paired_ref]
            if len(remaining_refs) == 1:
                candidate_refs = remaining_refs
        for rc, dc in zip(candidate_refs, unpaired_design):
            chain_pairs.append((rc, dc))
            paired_ref.add(rc)
            paired_design.add(dc)

    if not chain_pairs:
        return direct_matched_keys, ('direct' if direct_matched_keys else 'reference_chain_unresolved')

    ordinal_by_pair: dict[tuple[str, str], tuple[dict[tuple[int, str], int], list[tuple[int, str]]]] = {}
    for ref_chain, design_chain in chain_pairs:
        ref_ca = reference_structure[
            (reference_structure.chain_id == ref_chain) & (reference_structure.atom_name == 'CA')
        ]
        des_ca = design_target_ca[design_target_ca.chain_id == design_chain]
        ref_order = unique_residue_keys(ref_ca)
        des_order = unique_residue_keys(des_ca)
        if ref_order and des_order:
            ordinal_by_pair[(ref_chain, design_chain)] = (
                {key: idx for idx, key in enumerate(ref_order)},
                des_order,
            )

    if not ordinal_by_pair:
        return direct_matched_keys, ('direct' if direct_matched_keys else 'reference_target_missing')

    mapped_keys: set[tuple[str, int, str]] = set()
    used_reference = False
    for spec_idx, (spec_chain, resnum, ins_code) in enumerate(parsed_specs):
        if spec_chain is None:
            matching_pairs = list(ordinal_by_pair.keys())
        else:
            matching_pairs = [pair for pair in ordinal_by_pair if pair[0] == spec_chain]
            if not matching_pairs:
                matching_pairs = [pair for pair in ordinal_by_pair if pair[1] == spec_chain]

        spec_ref_hits: list[tuple[str, int, str]] = []
        for pair in matching_pairs:
            ref_ord_map, des_order = ordinal_by_pair[pair]
            idx = ref_ord_map.get((resnum, ins_code))
            if idx is not None and idx < len(des_order):
                des_res_id, des_ins = des_order[idx]
                spec_ref_hits.append((pair[1], des_res_id, des_ins))

        if spec_ref_hits:
            for hit in spec_ref_hits:
                mapped_keys.add(hit)
                if hit not in direct_hits_per_spec[spec_idx]:
                    used_reference = True
        elif direct_hits_per_spec[spec_idx]:
            mapped_keys.update(direct_hits_per_spec[spec_idx])

    if mapped_keys:
        return mapped_keys, ('reference_order' if used_reference else 'direct')

    return direct_matched_keys, ('direct' if direct_matched_keys else 'reference_mapping_failed')


def compute_geometry_metrics(
    pdb_path: Path,
    epitope_residues: list[str],
    antibody_chain: str | list[str] | tuple[str, ...] | None,
    target_chain: str | list[str] | tuple[str, ...] | None,
    target_contact_distance_threshold: float,
    epitope_contact_distance_threshold: float,
    reference_target_pdb: Path | None,
) -> dict[str, Any]:
    structure = load_structure(pdb_path)
    all_chains = list(dict.fromkeys(str(chain_id) for chain_id in structure.chain_id.tolist()))

    antibody_chain_ids = infer_antibody_chains(all_chains, antibody_chain, target_chain_hint=target_chain)
    target_chain_ids = infer_target_chains(all_chains, antibody_chain_ids, target_chain, epitope_residues)
    antibody_chain_ids = [chain_id for chain_id in antibody_chain_ids if chain_id not in target_chain_ids]

    if not antibody_chain_ids:
        raise ValueError(f'No antibody chains found in structure. Chains: {all_chains}')
    if not target_chain_ids:
        raise ValueError(f'No target chain found in structure. Chains: {all_chains}')

    antibody_ca = structure[np.isin(structure.chain_id, antibody_chain_ids) & (structure.atom_name == 'CA')]
    target_ca = structure[np.isin(structure.chain_id, target_chain_ids) & (structure.atom_name == 'CA')]
    antibody_atoms = structure[np.isin(structure.chain_id, antibody_chain_ids)]
    target_atoms = structure[np.isin(structure.chain_id, target_chain_ids)]
    if len(antibody_ca) == 0:
        raise ValueError(f'No antibody CA atoms found in chains {antibody_chain_ids}')
    if len(target_ca) == 0:
        raise ValueError(f'No target CA atoms found in chains {target_chain_ids}')

    loop_residue_ids = parse_hlt_loop_residue_ids(pdb_path)

    antibody_coords = antibody_ca.coord
    antibody_ca_rog = calculate_radius_of_gyration(antibody_coords)

    epitope_residue_keys, epitope_mapping_mode = map_epitope_residue_numbers(
        epitope_residues,
        design_target_ca=target_ca,
        target_chain_id=target_chain_ids,
        reference_target_pdb=reference_target_pdb,
        reference_target_chain=target_chain,
    )
    epitope_residue_count = 0
    epitope_ca = target_ca[:0]
    epitope_atoms = target_atoms[:0]
    if epitope_residue_keys:
        epitope_ca = target_ca[mask_by_residue_keys(target_ca, epitope_residue_keys)]
        epitope_residue_count = int(len(epitope_ca))
        epitope_atoms = target_atoms[mask_by_residue_keys(target_atoms, epitope_residue_keys)]

    loop_residue_id_values = sorted(set().union(*loop_residue_ids.values())) if loop_residue_ids else []
    loop_antibody_ca = antibody_ca[np.isin(antibody_ca.res_id, loop_residue_id_values)] if loop_residue_id_values else antibody_ca[:0]
    loop_antibody_atoms = antibody_atoms[np.isin(antibody_atoms.res_id, loop_residue_id_values)] if loop_residue_id_values else antibody_atoms[:0]

    loop_metrics = per_loop_geometry_metrics(
        antibody_ca=antibody_ca,
        antibody_atoms=antibody_atoms,
        epitope_ca=epitope_ca,
        epitope_atoms=epitope_atoms,
        target_ca=target_ca,
        target_atoms=target_atoms,
        antibody_chain_ids=antibody_chain_ids,
        loop_residue_ids=loop_residue_ids,
        epitope_contact_distance_threshold=epitope_contact_distance_threshold,
        target_contact_distance_threshold=target_contact_distance_threshold,
    )
    whole_hotspot_metrics, whole_hotspot_covered_count = per_hotspot_metrics(
        antibody_ca=antibody_ca,
        antibody_atoms=antibody_atoms,
        target_ca=target_ca,
        target_atoms=target_atoms,
        epitope_residue_keys=epitope_residue_keys,
        epitope_contact_distance_threshold=epitope_contact_distance_threshold,
    )
    loop_hotspot_metrics, loop_hotspot_covered_count = per_hotspot_metrics(
        antibody_ca=loop_antibody_ca,
        antibody_atoms=loop_antibody_atoms,
        target_ca=target_ca,
        target_atoms=target_atoms,
        epitope_residue_keys=epitope_residue_keys,
        epitope_contact_distance_threshold=epitope_contact_distance_threshold,
    )

    whole_antibody_metrics = summarize_query_geometry(
        query_ca=antibody_ca,
        query_atoms=antibody_atoms,
        epitope_ca=epitope_ca,
        epitope_atoms=epitope_atoms,
        target_ca=target_ca,
        target_atoms=target_atoms,
        epitope_contact_distance_threshold=epitope_contact_distance_threshold,
        target_contact_distance_threshold=target_contact_distance_threshold,
    )
    cdr_loop_metrics = summarize_query_geometry(
        query_ca=loop_antibody_ca,
        query_atoms=loop_antibody_atoms,
        epitope_ca=epitope_ca,
        epitope_atoms=epitope_atoms,
        target_ca=target_ca,
        target_atoms=target_atoms,
        epitope_contact_distance_threshold=epitope_contact_distance_threshold,
        target_contact_distance_threshold=target_contact_distance_threshold,
    )

    return {
        'detected_antibody_chains': ','.join(antibody_chain_ids),
        'detected_target_chain': ','.join(target_chain_ids),
        'antibody_residue_count': int(len(antibody_ca)),
        'target_residue_count': int(len(target_ca)),
        'epitope_residue_count': epitope_residue_count,
        'epitope_mapping_mode': epitope_mapping_mode,
        'target_contact_distance_threshold': float(target_contact_distance_threshold),
        'antibody_ca_rog': antibody_ca_rog,
        'screening_metrics_by_scope': {
            'cdr_loops': cdr_loop_metrics,
            'whole_antibody': whole_antibody_metrics,
        },
        'rfa_loop_metrics': loop_metrics,
        'rfa_hotspot_metrics_by_scope': {
            'cdr_loops': loop_hotspot_metrics,
            'whole_antibody': whole_hotspot_metrics,
        },
        'rfa_hotspot_covered_count_by_scope': {
            'cdr_loops': int(loop_hotspot_covered_count),
            'whole_antibody': int(whole_hotspot_covered_count),
        },
    }

def screen_design(
    pdb_path: Path,
    epitope_residues: list[str],
    antibody_chain: str | None,
    target_chain: str | None,
    screen_reference_scope: str,
    min_contacts: int | None,
    max_epitope_distance: float | None,
    contact_distance_threshold: float,
    min_target_contacts: int | None,
    max_target_distance: float | None,
    max_epitope_centroid_distance: float | None,
    target_contact_distance_threshold: float,
    reference_target_pdb: Path | None,
) -> dict[str, Any]:
    geometry_metrics = compute_geometry_metrics(
        pdb_path,
        epitope_residues=epitope_residues,
        antibody_chain=antibody_chain,
        target_chain=target_chain,
        target_contact_distance_threshold=target_contact_distance_threshold,
        epitope_contact_distance_threshold=contact_distance_threshold,
        reference_target_pdb=reference_target_pdb,
    )
    metrics_by_scope = geometry_metrics.pop("screening_metrics_by_scope", {})
    requested_scope = normalize_screen_reference_scope(screen_reference_scope)
    effective_scope, headline_metrics, scope_fallback_reason = choose_headline_scope(
        requested_scope=requested_scope,
        metrics_by_scope=metrics_by_scope,
    )

    annotated_loop_metrics = annotate_loop_metrics(
        geometry_metrics.get("rfa_loop_metrics") or {},
        epitope_contact_distance_threshold=contact_distance_threshold,
        target_contact_distance_threshold=target_contact_distance_threshold,
    )
    hotspot_metrics_by_scope = geometry_metrics.pop("rfa_hotspot_metrics_by_scope", {})
    hotspot_covered_count_by_scope = geometry_metrics.pop("rfa_hotspot_covered_count_by_scope", {})
    geometry_metrics["rfa_loop_metrics"] = {
        **annotated_loop_metrics,
        "_screening": build_loop_screening_summary(
            loop_metrics=annotated_loop_metrics,
            metrics_by_scope=metrics_by_scope,
            requested_scope=requested_scope,
            effective_scope=effective_scope,
            scope_fallback_reason=scope_fallback_reason,
        ),
    }
    geometry_metrics["rfa_hotspot_metrics"] = {
        "_screening": build_hotspot_screening_summary(
            hotspot_metrics_by_scope=hotspot_metrics_by_scope,
            hotspot_covered_count_by_scope=hotspot_covered_count_by_scope,
            effective_scope=effective_scope,
        ),
        **(hotspot_metrics_by_scope.get(effective_scope) or {}),
    }
    geometry_metrics["rfa_hotspot_covered_count"] = int(hotspot_covered_count_by_scope.get(effective_scope) or 0)

    contact_count = int(headline_metrics.get("epitope_contact_count") or 0)
    min_distance = headline_metrics.get("epitope_min_distance")

    passed = True
    reasons: list[str] = []

    if min_contacts is not None and contact_count < min_contacts:
        passed = False
        reasons.append(f"contacts<{min_contacts}")

    if max_epitope_distance is not None:
        if min_distance is None:
            passed = False
            reasons.append("distance_missing")
        elif float(min_distance) > float(max_epitope_distance):
            passed = False
            reasons.append(f"min_distance>{max_epitope_distance}")

    target_contact_count = headline_metrics.get("target_contact_count")
    target_min_distance = headline_metrics.get("target_min_distance")
    epitope_centroid_distance = headline_metrics.get("epitope_centroid_distance")

    if min_target_contacts is not None and int(target_contact_count) < int(min_target_contacts):
        passed = False
        reasons.append(f"target_contacts<{min_target_contacts}")

    if max_target_distance is not None:
        if target_min_distance is None:
            passed = False
            reasons.append("target_distance_missing")
        elif float(target_min_distance) > float(max_target_distance):
            passed = False
            reasons.append(f"target_min_distance>{max_target_distance}")

    if max_epitope_centroid_distance is not None:
        if epitope_centroid_distance is None:
            passed = False
            reasons.append("epitope_centroid_missing")
        elif float(epitope_centroid_distance) > float(max_epitope_centroid_distance):
            passed = False
            reasons.append(f"epitope_centroid>{max_epitope_centroid_distance}")

    return {
        "design_name": pdb_path.stem,
        "pdb_path": str(pdb_path.resolve()),
        "passed_screen": bool(passed),
        "screening_reason": ",".join(reasons) if reasons else "passed",
        "screening_scope_requested": requested_scope,
        "screening_scope_effective": effective_scope,
        "screening_scope_fallback_reason": scope_fallback_reason,
        "redesign_candidate_loops": ",".join(
            geometry_metrics["rfa_loop_metrics"].get("_screening", {}).get("redesign_candidate_loops", [])
        ),
        **geometry_metrics,
        **headline_metrics,
    }


def _retain_closed_result(source, destination):
    """Retain a completed native leaf; replace names, never shared bytes."""
    import errno
    import os
    import tempfile
    source, destination = Path(source), Path(destination)
    fd, name = tempfile.mkstemp(prefix=".result-", dir=destination.parent)
    os.close(fd)
    temporary = Path(name)
    temporary.unlink()
    try:
        try:
            os.link(source.resolve(strict=True), temporary)
        except OSError as exc:
            if exc.errno != errno.EXDEV:
                raise
            shutil.copyfile(source, temporary)
        os.replace(temporary, destination)
    finally:
        temporary.unlink(missing_ok=True)


def main() -> int:
    parser = argparse.ArgumentParser(description="Screen RFantibody backbones against the selected epitope")
    parser.add_argument("--pdb-dir", required=True, help="Directory containing RFantibody PDBs")
    parser.add_argument("--output-dir", default="screened_output", help="Directory for passed PDBs and summary files")
    parser.add_argument("--summary-json", default="screening_summary.json", help="Path to overall summary JSON")
    parser.add_argument("--epitope-residues", default="", help="Comma-separated residue specs such as A45,A53,A68")
    parser.add_argument("--antibody-chains", default="H", help="Comma-separated antibody chain hints")
    parser.add_argument("--target-chain", default="", help="Optional target chain hint")
    parser.add_argument("--reference-target-pdb", default="", help="Original normalized target structure used to map epitope residues onto RFantibody outputs")
    parser.add_argument("--min-epitope-contacts", type=int, default=None, help="Minimum CA contacts to the selected epitope")
    parser.add_argument("--max-epitope-distance", type=float, default=None, help="Maximum allowed minimum CA distance to the selected epitope")
    parser.add_argument("--contact-distance-threshold", type=float, default=8.0, help="CA contact cutoff in angstroms")
    parser.add_argument("--min-target-contacts", type=int, default=None, help="Minimum loose CA contacts to any target residues")
    parser.add_argument("--max-target-distance", type=float, default=None, help="Maximum allowed minimum CA distance to any target residue")
    parser.add_argument("--max-epitope-centroid-distance", type=float, default=None, help="Maximum antibody-to-epitope centroid distance in angstroms")
    parser.add_argument("--target-contact-distance-threshold", type=float, default=12.0, help="Loose antibody-target CA contact cutoff in angstroms")
    parser.add_argument("--screen-reference-scope", default="cdr_loops", help="Screen against CDR loops (default) or whole antibody")
    args = parser.parse_args()

    pdb_dir = Path(args.pdb_dir).expanduser().resolve()
    output_dir = Path(args.output_dir)
    output_dir.mkdir(parents=True, exist_ok=True)

    epitope_residues = parse_residue_list(args.epitope_residues)
    antibody_chain = parse_chain_hints(args.antibody_chains)
    target_chain = parse_chain_hints(args.target_chain)
    reference_target_pdb = Path(args.reference_target_pdb).expanduser().resolve() if args.reference_target_pdb else None
    screen_reference_scope = normalize_screen_reference_scope(args.screen_reference_scope)

    screening_applied = any(
        threshold is not None
        for threshold in (
            args.min_epitope_contacts,
            args.max_epitope_distance,
            args.min_target_contacts,
            args.max_target_distance,
            args.max_epitope_centroid_distance,
        )
    )

    results: list[dict[str, Any]] = []
    passed_count = 0
    failed_count = 0

    pdb_files = sorted(pdb_dir.glob("*.pdb"))
    if not pdb_files:
        summary = {
            "screening_applied": screening_applied,
            "total_designs": 0,
            "passed_designs": 0,
            "failed_designs": 0,
            "epitope_residues": epitope_residues,
            "reference_target_pdb": str(reference_target_pdb) if reference_target_pdb else None,
            "min_epitope_contacts": args.min_epitope_contacts,
            "max_epitope_distance": args.max_epitope_distance,
            "contact_distance_threshold": args.contact_distance_threshold,
            "min_target_contacts": args.min_target_contacts,
            "max_target_distance": args.max_target_distance,
            "max_epitope_centroid_distance": args.max_epitope_centroid_distance,
            "target_contact_distance_threshold": args.target_contact_distance_threshold,
            "results": [],
        }
        Path(args.summary_json).write_text(json.dumps(summary, indent=2))
        return 0

    for pdb_path in pdb_files:
        try:
            result = screen_design(
                pdb_path=pdb_path,
                epitope_residues=epitope_residues,
                antibody_chain=antibody_chain,
                target_chain=target_chain,
                screen_reference_scope=screen_reference_scope,
                min_contacts=args.min_epitope_contacts,
                max_epitope_distance=args.max_epitope_distance,
                contact_distance_threshold=args.contact_distance_threshold,
                min_target_contacts=args.min_target_contacts,
                max_target_distance=args.max_target_distance,
                max_epitope_centroid_distance=args.max_epitope_centroid_distance,
                target_contact_distance_threshold=args.target_contact_distance_threshold,
                reference_target_pdb=reference_target_pdb,
            )
        except Exception as exc:
            result = {
                "design_name": pdb_path.stem,
                "pdb_path": str(pdb_path.resolve()),
                "epitope_contact_count": 0,
                "epitope_min_distance": None,
                "epitope_min_atom_distance": None,
                "epitope_nearest_antibody_residue": None,
                "epitope_nearest_target_residue": None,
                "epitope_nearest_antibody_atom": None,
                "epitope_nearest_target_atom": None,
                "epitope_mapping_mode": "error",
                "target_contact_count": 0,
                "target_min_distance": None,
                "target_min_atom_distance": None,
                "target_nearest_antibody_residue": None,
                "target_nearest_target_residue": None,
                "target_nearest_antibody_atom": None,
                "target_nearest_target_atom": None,
                "epitope_centroid_distance": None,
                "target_centroid_distance": None,
                "antibody_ca_rog": None,
                "detected_antibody_chains": "",
                "detected_target_chain": "",
                "antibody_residue_count": 0,
                "target_residue_count": 0,
                "epitope_residue_count": 0,
                "target_contact_distance_threshold": args.target_contact_distance_threshold,
                "screening_scope_requested": screen_reference_scope,
                "screening_scope_effective": screen_reference_scope,
                "screening_scope_fallback_reason": None,
                "redesign_candidate_loops": "",
                "passed_screen": False if screening_applied else True,
                "screening_reason": f"error:{exc}",
            }

        results.append(result)
        if result["passed_screen"]:
            passed_count += 1
            _retain_closed_result(pdb_path, output_dir / pdb_path.name)
            trb_path = pdb_path.with_suffix(".trb")
            if trb_path.exists():
                _retain_closed_result(trb_path, output_dir / trb_path.name)
        else:
            failed_count += 1

    summary_csv = output_dir / "rfantibody_screening_summary.csv"
    with summary_csv.open("w", newline="") as handle:
        writer = csv.DictWriter(
            handle,
            fieldnames=[
                "design_name",
                "epitope_contact_count",
                "epitope_min_distance",
                "epitope_min_atom_distance",
                "epitope_nearest_antibody_residue",
                "epitope_nearest_target_residue",
                "epitope_nearest_antibody_atom",
                "epitope_nearest_target_atom",
                "epitope_mapping_mode",
                "reference_residue_count",
                "target_contact_count",
                "target_min_distance",
                "target_min_atom_distance",
                "target_nearest_antibody_residue",
                "target_nearest_target_residue",
                "target_nearest_antibody_atom",
                "target_nearest_target_atom",
                "epitope_centroid_distance",
                "target_centroid_distance",
                "target_contact_distance_threshold",
                "screening_scope_requested",
                "screening_scope_effective",
                "screening_scope_fallback_reason",
                "redesign_candidate_loops",
                "rfa_hotspot_covered_count",
                "antibody_ca_rog",
                "rfa_loop_metrics",
                "rfa_hotspot_metrics",
                "detected_antibody_chains",
                "detected_target_chain",
                "antibody_residue_count",
                "target_residue_count",
                "epitope_residue_count",
                "passed_screen",
                "screening_reason",
                "pdb_path",
            ],
        )
        writer.writeheader()
        for row in results:
            serialized = dict(row)
            for json_key in ("rfa_loop_metrics", "rfa_hotspot_metrics"):
                if serialized.get(json_key) is not None:
                    serialized[json_key] = json.dumps(serialized.get(json_key))
            writer.writerow(serialized)

    summary = {
        "screening_applied": screening_applied,
        "total_designs": len(results),
        "passed_designs": passed_count,
        "failed_designs": failed_count,
        "epitope_residues": epitope_residues,
        "reference_target_pdb": str(reference_target_pdb) if reference_target_pdb else None,
        "min_epitope_contacts": args.min_epitope_contacts,
        "max_epitope_distance": args.max_epitope_distance,
        "contact_distance_threshold": args.contact_distance_threshold,
        "min_target_contacts": args.min_target_contacts,
        "max_target_distance": args.max_target_distance,
        "max_epitope_centroid_distance": args.max_epitope_centroid_distance,
        "target_contact_distance_threshold": args.target_contact_distance_threshold,
        "screen_reference_scope": screen_reference_scope,
        "results": results,
        "summary_csv": str(summary_csv.resolve()),
    }
    Path(args.summary_json).write_text(json.dumps(summary, indent=2))
    print(json.dumps(summary, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
