#!/usr/bin/env python3
"""Postprocess PyTorch Frustratometer fanout outputs into canonical CM derived artifacts."""

from __future__ import annotations

import argparse
import errno
import hashlib
import json
import os
import shutil
import sys
from pathlib import Path, PurePosixPath
from typing import Any, Mapping, Sequence

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "platform" / "api"))

from services.conformational_mapping.analysis import analyze_landscapes  # noqa: E402
from services.conformational_mapping.clash import build_clash_rows  # noqa: E402
from services.conformational_mapping.contracts import canonical_json_bytes, canonical_sha256  # noqa: E402
from services.conformational_mapping.frustratometer_adapter import (  # noqa: E402
    bind_cm_candidate_snapshot_bytes,
    build_cm_frustratometer_summary,
    build_cm_landscape_from_frustratometer_output,
    normalize_cm_frustratometer_requiredness,
    normalize_cm_frustratometer_settings,
    normalize_cm_structure,
    read_structure_bytes_nofollow,
    select_cm_frustratometer_candidates,
)
from services.conformational_mapping.resampling import pair_terminal_manifests  # noqa: E402
from services.conformational_mapping.state_landscape_analysis import (  # noqa: E402
    derive_state_landscape_analysis_for_request,
)
from services.frustratometer.settings import DIRECTORY, MODEL_ID  # noqa: E402


class CMFrustratometerPostprocessError(RuntimeError):
    """A required canonical PyTorch Frustratometer result is absent, invalid, or stale."""


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _record(root: Path, path: Path, role: str, candidate_id: str | None = None) -> dict[str, object]:
    return {
        "relative_path": path.relative_to(root).as_posix(),
        "sha256": _sha256(path),
        "bytes": path.stat().st_size,
        "semantic_role": role,
        "candidate_id": candidate_id,
    }


def _retain_result_file(source: str | Path, destination: str | Path) -> str:
    try:
        os.link(Path(source).resolve(strict=True), destination)
    except OSError as exc:
        if exc.errno != errno.EXDEV:
            raise
        shutil.copy2(source, destination)
    return str(destination)


def _resolve_candidate_frustratometer_root(
    candidate_entry: Mapping[str, Any],
    *,
    parent_out_dir: Path | None,
) -> Path:
    raw_output_dir = candidate_entry.get("output_dir")
    if isinstance(raw_output_dir, str) and raw_output_dir.strip():
        base = Path(raw_output_dir.strip())
        direct = base / DIRECTORY if (base / DIRECTORY).is_dir() else base
        if direct.is_dir():
            return direct
    rel_output_dir = candidate_entry.get("relative_output_dir")
    if isinstance(rel_output_dir, str) and rel_output_dir.strip() and parent_out_dir is not None:
        resolved = (parent_out_dir / rel_output_dir.strip()).resolve()
        if resolved.is_dir():
            return resolved
    raise CMFrustratometerPostprocessError(
        f"PyTorch Frustratometer native output directory is missing for candidate {candidate_entry.get('candidate_id')}"
    )



def _load_snapshots_by_target(
    canonical_dir: Path, request_path: Path, snapshots_path: Path | None = None
) -> tuple[list[Any], dict[str, Mapping[str, Any]]]:
    candidates = []
    if snapshots_path is not None:
        candidates.append(snapshots_path)
    candidates.append(canonical_dir / 'cm_complex_snapshots_v1.json')
    candidates.append(request_path.parent / 'cm_complex_snapshots_v1.json')
    for path in candidates:
        if path.is_file():
            raw = json.loads(path.read_text(encoding='utf-8'))
            items = raw if isinstance(raw, list) else [raw]
            by_target = {
                str(item.get('target_id')): item
                for item in items
                if isinstance(item, Mapping) and item.get('target_id')
            }
            return items, by_target
    return [], {}


def _safe_candidate_source(canonical_dir: Path, relative_value: object) -> Path:
    if not isinstance(relative_value, str) or not relative_value or chr(92) in relative_value:
        raise CMFrustratometerPostprocessError('candidate authoritative structure path is missing or unsafe')
    relative = PurePosixPath(relative_value)
    if relative.is_absolute() or relative.as_posix() != relative_value or any(
        part in {'', '.', '..'} for part in relative.parts
    ):
        raise CMFrustratometerPostprocessError('candidate authoritative structure path is noncanonical')
    root = canonical_dir.resolve(strict=True)
    source = root.joinpath(*relative.parts).resolve(strict=True)
    if not source.is_relative_to(root) or not source.is_file():
        raise CMFrustratometerPostprocessError('candidate authoritative structure is missing or not a regular file')
    return source


def _materialize_unscored_candidate(
    *,
    candidate: Mapping[str, Any],
    canonical_dir: Path,
    snapshot_by_target: Mapping[str, Mapping[str, Any]],
    output_dir: Path,
    derived: Path,
) -> tuple[dict[str, Any], list[dict[str, object]]] | None:
    candidate_id = str(candidate['candidate_id'])
    coordinates = candidate['backend_coordinates']
    target_id = str(coordinates['target_id'])
    snapshot = snapshot_by_target.get(target_id)
    if snapshot is None:
        return None
    source = _safe_candidate_source(canonical_dir, candidate['authoritative_structure_path'])
    source_bytes = read_structure_bytes_nofollow(source)
    bound_snapshot = bind_cm_candidate_snapshot_bytes(
        snapshot,
        candidate_id=candidate_id,
        source_bytes=source_bytes,
        source_suffix=source.suffix,
        source_relative_path=str(candidate['authoritative_structure_path']),
    )
    candidate_out = derived / candidate_id
    candidate_out.mkdir(parents=True, exist_ok=True)
    normalized_dst = candidate_out / 'normalized.pdb'
    map_dst = candidate_out / 'cm_structure_map_v1.json'
    snap_dst = candidate_out / 'cm_candidate_complex_snapshot_v1.json'
    structure_map = normalize_cm_structure(
        input_path=source,
        output_pdb_path=normalized_dst,
        map_path=map_dst,
        target_id=target_id,
        candidate_id=candidate_id,
        complex_snapshot=bound_snapshot,
    )
    snap_dst.write_bytes(canonical_json_bytes(bound_snapshot))
    recs = [
        _record(output_dir, snap_dst, 'candidate_complex_snapshot', candidate_id),
        _record(output_dir, normalized_dst, 'normalized_pdb', candidate_id),
        _record(output_dir, map_dst, 'structure_map', candidate_id),
    ]
    return structure_map, recs


def finalize_ensemble_only(
    *,
    request_path: Path,
    canonical_dir: Path,
    snapshots_path: Path | None = None,
    output_dir: Path,
) -> dict[str, Any]:
    if output_dir.exists():
        raise CMFrustratometerPostprocessError('CM postprocessing output already exists')
    request = json.loads(request_path.read_text(encoding='utf-8'))
    ensemble = json.loads((canonical_dir / 'cm_ensemble_v1.json').read_text(encoding='utf-8'))
    candidates = ensemble.get('candidates')
    expected = ensemble.get('expected_cardinality')
    if not isinstance(candidates, list) or not candidates or expected != len(candidates):
        raise CMFrustratometerPostprocessError('canonical CM ensemble cardinality is incomplete')
    requiredness = normalize_cm_frustratometer_requiredness(
        request.get('frustratometer_requiredness')
    )
    if requiredness == 'required':
        raise CMFrustratometerPostprocessError(
            'cannot skip PyTorch Frustratometer when frustratometer_requiredness is required'
        )
    selected_candidates, _skipped_candidates, _effective_selection = select_cm_frustratometer_candidates(
        candidates,
        requiredness=requiredness,
        selection=request.get('frustratometer_selection'),
    )
    if selected_candidates:
        raise CMFrustratometerPostprocessError(
            'cannot skip PyTorch Frustratometer when eligible candidates were selected for scoring'
        )
    candidate_ids = [str(item.get('candidate_id') or '') for item in candidates]
    if len(set(candidate_ids)) != expected or any(not cid for cid in candidate_ids):
        raise CMFrustratometerPostprocessError('canonical ensemble candidate IDs are invalid')
    snapshots, snapshot_by_target = _load_snapshots_by_target(
        canonical_dir, request_path, snapshots_path=snapshots_path
    )
    try:
        def retain_canonical(source: str, destination: str) -> str:
            relative = Path(source).relative_to(canonical_dir)
            if relative.parts[0] == 'derived' or relative.name == 'cm_derived_index_v1.json':
                return shutil.copyfile(source, destination)
            return _retain_result_file(source, destination)

        shutil.copytree(canonical_dir, output_dir, copy_function=retain_canonical)
        derived = output_dir / 'derived'
        derived.mkdir(exist_ok=True)
        records: list[dict[str, object]] = []
        structure_maps: list[dict[str, Any]] = []
        for candidate in candidates:
            materialized = _materialize_unscored_candidate(
                candidate=candidate,
                canonical_dir=canonical_dir,
                snapshot_by_target=snapshot_by_target,
                output_dir=output_dir,
                derived=derived,
            )
            if materialized is not None:
                smap, srecs = materialized
                structure_maps.append(smap)
                records.extend(srecs)
        frustratometer_summary = build_cm_frustratometer_summary(
            requiredness=requiredness,
            all_candidate_ids=candidate_ids,
            selected_candidate_ids=[],
            scored_candidate_ids=[],
            selection=request.get('frustratometer_selection'),
        )
        summary_path = derived / 'cm_frustratometer_summary_v1.json'
        summary_path.write_bytes(canonical_json_bytes(frustratometer_summary))
        records.append(_record(output_dir, summary_path, 'frustratometer_summary'))
        lineage = {
            'schema_name': 'cm_lineage', 'schema_version': 1,
            'request_id': request['request_id'], 'request_sha256': request['request_sha256'],
            'backend': request['backend'], 'source_ensemble_sha256': canonical_sha256(ensemble),
            'source_snapshot_sha256': canonical_sha256(snapshots),
            'resampling_pair_id': None,
        }
        lineage_path = derived / 'cm_lineage_v1.json'
        lineage_path.write_bytes(canonical_json_bytes(lineage))
        records.append(_record(output_dir, lineage_path, 'lineage'))
        index_without_hash: dict[str, Any] = {
            'schema_name': 'cm_derived_index', 'schema_version': 1,
            'request_id': request['request_id'],
            'source_ensemble_sha256': canonical_sha256(ensemble),
            'records': records,
            'structure_maps': structure_maps,
            'landscapes': [],
            'analysis': None,
            'lineage': lineage,
            'support': None,
            'missingness': None,
            'resampling': None,
            'frustratometer_summary': frustratometer_summary,
        }
        index = {
            **index_without_hash,
            'index_sha256': canonical_sha256(index_without_hash),
        }
        (output_dir / 'cm_derived_index_v1.json').write_bytes(canonical_json_bytes(index))
        return index
    except BaseException:
        shutil.rmtree(output_dir, ignore_errors=True)
        raise


def postprocess_frustratometer_results(
    *,
    request_path: Path,
    canonical_dir: Path,
    prepared_dir: Path,
    preparation_manifest_path: Path,
    parent_receipt_path: Path | None = None,
    parent_out_dir: Path | None = None,
    candidate_outputs: Mapping[str, Path] | None = None,
    output_dir: Path,
) -> dict[str, Any]:
    if output_dir.exists():
        raise CMFrustratometerPostprocessError("CM postprocessing output already exists")
    request = json.loads(request_path.read_text(encoding="utf-8"))
    ensemble = json.loads((canonical_dir / "cm_ensemble_v1.json").read_text(encoding="utf-8"))
    preparation = json.loads(preparation_manifest_path.read_text(encoding="utf-8"))
    candidates = ensemble.get("candidates")
    prepared_rows = preparation.get("candidates")
    expected = ensemble.get("expected_cardinality")
    requiredness = normalize_cm_frustratometer_requiredness(
        request.get('frustratometer_requiredness')
    )
    selected_cardinality = preparation.get('selected_cardinality', preparation.get('expected_cardinality'))
    if (
        not isinstance(candidates, list)
        or not isinstance(prepared_rows, list)
        or expected != len(candidates)
        or expected != preparation.get('expected_cardinality')
        or selected_cardinality != len(prepared_rows)
        or not prepared_rows
        or not isinstance(preparation.get('parent_job_id'), str)
        or not preparation['parent_job_id']
    ):
        raise CMFrustratometerPostprocessError(
            'required canonical result cardinality/parent binding is incomplete'
        )
    candidate_ids = [str(item.get('candidate_id') or '') for item in candidates]
    prepared_ids = [str(item.get('candidate_id') or '') for item in prepared_rows]
    if len(set(candidate_ids)) != expected or len(set(prepared_ids)) != len(prepared_ids):
        raise CMFrustratometerPostprocessError(
            'canonical result candidate identity/order differs from CM ensemble'
        )
    expected_selected, _expected_skipped, _effective_selection = select_cm_frustratometer_candidates(
        candidates,
        requiredness=requiredness,
        selection=request.get('frustratometer_selection'),
    )
    expected_selected_ids = [str(item['candidate_id']) for item in expected_selected]
    if prepared_ids != expected_selected_ids:
        raise CMFrustratometerPostprocessError(
            'canonical result candidate identity/order differs from CM ensemble'
        )
    candidate_by_id = {str(item['candidate_id']): item for item in candidates}
    prepared_by_id = {str(item["candidate_id"]): item for item in prepared_rows}
    effective_settings = normalize_cm_frustratometer_settings(
        request.get("frustratometer_settings") or preparation.get("settings")
    )

    resolved_roots: dict[str, Path] = {}
    if candidate_outputs:
        for cid, root in candidate_outputs.items():
            resolved_roots[str(cid)] = Path(root)
    if parent_receipt_path is not None:
        receipt = json.loads(parent_receipt_path.read_text(encoding="utf-8"))
        if (
            receipt.get("schema_name") != "bms_frustratometer_parent_receipt"
            or receipt.get("schema_version") != 1
            or receipt.get("model_id") != MODEL_ID
            or receipt.get("parent_job_id") != preparation["parent_job_id"]
            or receipt.get("parent_workflow_id") != "conformational_mapping"
            or receipt.get("status") != "completed"
        ):
            raise CMFrustratometerPostprocessError("PyTorch Frustratometer parent receipt is invalid or incomplete")
        for entry in receipt.get("candidates") or []:
            if not isinstance(entry, Mapping):
                raise CMFrustratometerPostprocessError("parent receipt candidate record is malformed")
            if entry.get("status") != "completed":
                raise CMFrustratometerPostprocessError(
                    f"PyTorch Frustratometer candidate did not complete: {entry.get('candidate_id')}"
                )
            cid = str((entry.get("meta") or {}).get("candidate_id") or entry.get("candidate_id") or "")
            if cid not in prepared_by_id:
                raise CMFrustratometerPostprocessError(f"unexpected candidate in parent receipt: {cid}")
            if cid not in resolved_roots:
                resolved_roots[cid] = _resolve_candidate_frustratometer_root(
                    entry, parent_out_dir=parent_out_dir
                )

    if set(resolved_roots) != set(prepared_ids):
        raise CMFrustratometerPostprocessError(
            "required PyTorch Frustratometer candidate outputs are incomplete"
        )

    try:
        def retain_canonical(source: str, destination: str) -> str:
            relative = Path(source).relative_to(canonical_dir)
            if relative.parts[0] == "derived" or relative.name == "cm_derived_index_v1.json":
                return shutil.copyfile(source, destination)
            return _retain_result_file(source, destination)

        shutil.copytree(canonical_dir, output_dir, copy_function=retain_canonical)
        derived = output_dir / "derived"
        derived.mkdir(exist_ok=True)
        records: list[dict[str, object]] = []
        landscapes: dict[str, dict[str, Any]] = {}
        structure_maps: list[dict[str, Any]] = []
        clash_rows: dict[tuple[str, str, int, str], bool] = {}

        _all_snapshots, snapshot_by_target = _load_snapshots_by_target(canonical_dir, request_path)
        for candidate_id in candidate_ids:
            if candidate_id not in prepared_by_id:
                materialized = _materialize_unscored_candidate(
                    candidate=candidate_by_id[candidate_id],
                    canonical_dir=canonical_dir,
                    snapshot_by_target=snapshot_by_target,
                    output_dir=output_dir,
                    derived=derived,
                )
                if materialized is not None:
                    smap, srecs = materialized
                    structure_maps.append(smap)
                    records.extend(srecs)
                continue
            prepared = prepared_by_id[candidate_id]
            pdb_src = prepared_dir / str(prepared["pdb_relative_path"])
            map_src = prepared_dir / str(prepared["structure_map_relative_path"])
            snap_src = prepared_dir / str(prepared["snapshot_relative_path"])
            if _sha256(pdb_src) != prepared["normalized_pdb_sha256"] or _sha256(map_src) != prepared["structure_map_sha256"]:
                raise CMFrustratometerPostprocessError(
                    f"prepared candidate artifacts changed after preparation: {candidate_id}"
                )
            structure_map = json.loads(map_src.read_text(encoding="utf-8"))
            landscape = build_cm_landscape_from_frustratometer_output(
                resolved_roots[candidate_id],
                structure_map,
                target_id=str(prepared["target_id"]),
                candidate_id=candidate_id,
                settings=effective_settings,
            )
            candidate_out = derived / candidate_id
            candidate_out.mkdir(parents=True, exist_ok=True)
            normalized_dst = candidate_out / "normalized.pdb"
            map_dst = candidate_out / "cm_structure_map_v1.json"
            snap_dst = candidate_out / "cm_candidate_complex_snapshot_v1.json"
            landscape_dst = candidate_out / "cm_frustration_landscape_v1.json"
            shutil.copy2(pdb_src, normalized_dst)
            map_dst.write_bytes(canonical_json_bytes(structure_map))
            shutil.copy2(snap_src, snap_dst)
            landscape_dst.write_bytes(canonical_json_bytes(landscape))

            candidate_clashes = build_clash_rows(
                normalized_dst,
                structure_map,
                candidate_id=candidate_id,
                detector_id=request["analysis_policy"]["clash_detector_id"],
                detector_version=request["analysis_policy"]["clash_detector_version"],
            )
            if set(clash_rows).intersection(candidate_clashes):
                raise CMFrustratometerPostprocessError("clash detector emitted duplicate canonical identities")
            clash_rows.update(candidate_clashes)
            structure_maps.append(structure_map)
            landscapes[candidate_id] = landscape
            records.extend([
                _record(output_dir, snap_dst, "candidate_complex_snapshot", candidate_id),
                _record(output_dir, normalized_dst, "normalized_pdb", candidate_id),
                _record(output_dir, map_dst, "structure_map", candidate_id),
                _record(output_dir, landscape_dst, "frustration_landscape", candidate_id),
            ])

        comparisons: list[dict[str, object]] = []
        resampling_manifest: dict[str, object] | None = None
        pair_request_path = request_path.parent / "cm_resampling_pair_request_v1.json"
        if pair_request_path.is_file() and len(request["targets"]) == 2:
            pair_request = json.loads(pair_request_path.read_text(encoding="utf-8"))
            target_a, target_b = (item["target_id"] for item in request["targets"])
            candidates_a = [item for item in candidates if item["backend_coordinates"]["target_id"] == target_a]
            candidates_b = [item for item in candidates if item["backend_coordinates"]["target_id"] == target_b]
            ids_a = {item["candidate_id"] for item in candidates_a}
            ids_b = {item["candidate_id"] for item in candidates_b}
            coordinates_a = {
                (str(item["backend_coordinates"]["ordered_seed"]), str(item["backend_coordinates"]["sample_index"])): item["candidate_id"]
                for item in candidates_a
            }
            coordinates_b = {
                (str(item["backend_coordinates"]["ordered_seed"]), str(item["backend_coordinates"]["sample_index"])): item["candidate_id"]
                for item in candidates_b
            }
            if set(coordinates_a) != set(coordinates_b):
                raise CMFrustratometerPostprocessError("state-conditioned comparison has unmatched candidate coordinates")
            mutation = pair_request["substitution"]
            residue = next(
                row for candidate_id in ids_a for row in landscapes[candidate_id]["residues"]
                if row["entity_instance_id"] == mutation["entity_instance_id"]
                and row["sequence_index"] == mutation["sequence_index"]
            )
            invariant_fields = {
                "runtime_policy_sha256": canonical_sha256(request["runtime_policy"]),
                "feature_policy_mode": request["feature_policy"]["mode"],
                "pair_id": pair_request["pair_id"],
                "tool_identity_sha256": canonical_sha256(pair_request["tool_identity"]),
            }
            comparisons.append({
                "comparison_id": pair_request["pair_id"],
                "ensemble_a": {**ensemble, "candidates": candidates_a, "expected_cardinality": len(candidates_a)},
                "ensemble_b": {**ensemble, "candidates": candidates_b, "expected_cardinality": len(candidates_b)},
                "landscapes_a": [landscapes[key] for key in sorted(ids_a)],
                "landscapes_b": [landscapes[key] for key in sorted(ids_b)],
                "invariant_fields_a": invariant_fields,
                "invariant_fields_b": invariant_fields,
                "mutated_residue_keys": [canonical_sha256(list((
                    residue["entity_instance_id"], residue["auth_asym_id"], residue["auth_seq_id"],
                    residue.get("insertion_code") or "", residue["sequence_index"],
                )))],
            })
            resampling_manifest = pair_terminal_manifests(
                pair_request,
                {**ensemble, "candidates": candidates_a, "expected_cardinality": len(candidates_a)},
                {**ensemble, "candidates": candidates_b, "expected_cardinality": len(candidates_b)},
            )
            if resampling_manifest["terminal_status"] != "complete":
                raise CMFrustratometerPostprocessError("matched WT/mutant terminal coordinate set is incomplete")

        analysis = analyze_landscapes(
            ensemble, landscapes, policy=request['analysis_policy'],
            clash_rows=clash_rows, comparisons=comparisons,
            scored_candidate_ids=prepared_ids if len(prepared_ids) < len(candidate_ids) else None,
        )
        analysis_path = derived / "cm_analysis_v1.json"
        analysis_path.write_bytes(canonical_json_bytes(analysis))
        records.append(_record(output_dir, analysis_path, "analysis"))
        state_analysis = derive_state_landscape_analysis_for_request(
            request, ensemble,
            [landscapes[key] for key in sorted(landscapes)], structure_maps,
        )
        if state_analysis is not None:
            state_path = derived / "cm_state_landscape_analysis_v1.json"
            state_path.write_bytes(canonical_json_bytes(state_analysis))
            records.append(_record(output_dir, state_path, "state_landscape_analysis"))
        support = {
            "schema_name": "cm_support", "schema_version": 1,
            "request_id": request["request_id"], "analysis_id": analysis["analysis_id"],
            "source_analysis_sha256": canonical_sha256(analysis),
            "records": analysis["support_records"], "pair_ledger": analysis["pair_ledger"],
            "ranking_policy": analysis["ranking_policy"], "clash_records": analysis["clash_records"],
        }
        missingness = {
            "schema_name": "cm_missingness", "schema_version": 1,
            "request_id": request["request_id"], "analysis_id": analysis["analysis_id"],
            "source_analysis_sha256": canonical_sha256(analysis),
            "coordinate_exclusions": analysis["exclusions"],
            "result_records": [
                {
                    "source_row_key": row["source_row_key"], "status": row["status"],
                    "failure_reason": row["failure_reason"],
                    "expected_coordinate_count": row["expected_coordinate_count"],
                    "valid_coordinate_count": row["valid_coordinate_count"],
                    "clash_exclusions": row["components"].get("clash_exclusions", []),
                }
                for row in analysis["results"]
            ],
        }
        snapshots_path = request_path.parent / "cm_complex_snapshots_v1.json"
        snapshots = json.loads(snapshots_path.read_text(encoding="utf-8")) if snapshots_path.is_file() else []
        lineage = {
            "schema_name": "cm_lineage", "schema_version": 1,
            "request_id": request["request_id"], "request_sha256": request["request_sha256"],
            "backend": request["backend"], "source_ensemble_sha256": canonical_sha256(ensemble),
            "source_snapshot_sha256": canonical_sha256(snapshots),
            "resampling_pair_id": resampling_manifest["pair_id"] if resampling_manifest else None,
        }
        for path, payload, role in (
            (derived / "cm_support_v1.json", support, "support"),
            (derived / "cm_missingness_v1.json", missingness, "missingness"),
            (derived / "cm_lineage_v1.json", lineage, "lineage"),
        ):
            path.write_bytes(canonical_json_bytes(payload))
            records.append(_record(output_dir, path, role))
        if resampling_manifest is not None:
            path = derived / "cm_resampling_terminal_manifest_v1.json"
            path.write_bytes(canonical_json_bytes(resampling_manifest))
            records.append(_record(output_dir, path, "resampling"))

        index_without_hash: dict[str, Any] = {
            "schema_name": "cm_derived_index", "schema_version": 1,
            "request_id": request["request_id"],
            "source_ensemble_sha256": canonical_sha256(ensemble),
            "records": records,
            "structure_maps": structure_maps,
            "landscapes": [landscapes[key] for key in sorted(landscapes)],
            "analysis": analysis,
            "lineage": lineage,
            "support": support,
            "missingness": missingness,
            "resampling": resampling_manifest,
        }
        if state_analysis is not None:
            index_without_hash['state_landscape_analyses'] = [state_analysis]
        emit_summary = (
            requiredness != 'required'
            or request.get('frustratometer_selection') is not None
            or len(prepared_ids) != len(candidate_ids)
        )
        if emit_summary:
            frustratometer_summary = build_cm_frustratometer_summary(
                requiredness=requiredness,
                all_candidate_ids=candidate_ids,
                selected_candidate_ids=prepared_ids,
                scored_candidate_ids=prepared_ids,
                selection=request.get('frustratometer_selection'),
            )
            summary_path = derived / 'cm_frustratometer_summary_v1.json'
            summary_path.write_bytes(canonical_json_bytes(frustratometer_summary))
            records.append(_record(output_dir, summary_path, 'frustratometer_summary'))
            index_without_hash['frustratometer_summary'] = frustratometer_summary
        index = {
            **index_without_hash,
            "index_sha256": canonical_sha256(index_without_hash),
        }
        (output_dir / "cm_derived_index_v1.json").write_bytes(canonical_json_bytes(index))
        return index
    except BaseException:
        shutil.rmtree(output_dir, ignore_errors=True)
        raise


def _parse_candidate_outputs(items: Sequence[str]) -> dict[str, Path]:
    mapping: dict[str, Path] = {}
    for item in items:
        if "=" not in item:
            raise ValueError(f"--candidate-output must be CANDIDATE_ID=PATH: {item}")
        cid, raw_path = item.split("=", 1)
        mapping[cid.strip()] = Path(raw_path.strip())
    return mapping


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--request', type=Path, required=True)
    parser.add_argument('--canonical', type=Path, required=True)
    parser.add_argument('--snapshots', type=Path)
    parser.add_argument('--skip-frustratometer', action='store_true')
    parser.add_argument('--prepared-dir', type=Path)
    parser.add_argument('--preparation-manifest', type=Path)
    parser.add_argument('--parent-receipt', type=Path)
    parser.add_argument('--parent-out-dir', type=Path)
    parser.add_argument('--candidate-output', action='append', default=[])
    parser.add_argument('--out', type=Path, required=True)
    args = parser.parse_args(argv)
    try:
        if args.skip_frustratometer:
            finalize_ensemble_only(
                request_path=args.request,
                canonical_dir=args.canonical,
                snapshots_path=args.snapshots,
                output_dir=args.out,
            )
        else:
            if args.prepared_dir is None or args.preparation_manifest is None:
                raise CMFrustratometerPostprocessError(
                    '--prepared-dir and --preparation-manifest are required unless --skip-frustratometer is set'
                )
            postprocess_frustratometer_results(
                request_path=args.request,
                canonical_dir=args.canonical,
                prepared_dir=args.prepared_dir,
                preparation_manifest_path=args.preparation_manifest,
                parent_receipt_path=args.parent_receipt,
                parent_out_dir=args.parent_out_dir,
                candidate_outputs=_parse_candidate_outputs(args.candidate_output) if args.candidate_output else None,
                output_dir=args.out,
            )
    except Exception as exc:
        print(f"cm_frustratometer_postprocess_error:{exc}", file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
