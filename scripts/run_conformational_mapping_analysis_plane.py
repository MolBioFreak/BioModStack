#!/usr/bin/env python3
"""Normalize, score via PyTorch Frustratometer, and index one canonical conformational ensemble."""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "platform" / "api"))

from services.conformational_mapping.analysis import analyze_landscapes  # noqa: E402
from services.conformational_mapping.clash import build_clash_rows  # noqa: E402
from services.conformational_mapping.contracts import canonical_json_bytes, canonical_sha256  # noqa: E402
from services.conformational_mapping import frustratometer_adapter as _frustratometer_runtime  # noqa: E402
from services.conformational_mapping.frustratometer_adapter import (  # noqa: E402
    bind_cm_candidate_snapshot_bytes,
    build_cm_landscape_from_frustratometer_output,
    normalize_cm_frustratometer_settings,
    normalize_cm_structure,
    read_structure_bytes_nofollow,
)
from services.conformational_mapping.resampling import pair_terminal_manifests  # noqa: E402
from services.conformational_mapping.state_landscape_analysis import (  # noqa: E402
    derive_state_landscape_analysis_for_request,
)
from services.frustratometer.settings import CONTRACT, DIRECTORY  # noqa: E402


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _record(root: Path, path: Path, role: str, candidate_id: str | None) -> dict[str, object]:
    return {
        "relative_path": path.relative_to(root).as_posix(),
        "sha256": _sha256(path),
        "bytes": path.stat().st_size,
        "semantic_role": role,
        "candidate_id": candidate_id,
    }


def _candidate_structure_path(root: Path, relative_value: object) -> Path:
    """Preserve path components so the adapter can reject symlinks no-follow."""

    if not isinstance(relative_value, str) or not relative_value or "\\" in relative_value:
        raise RuntimeError("candidate structure path is unsafe")
    relative = Path(relative_value)
    if relative.is_absolute() or any(part in {"", ".", ".."} for part in relative.parts):
        raise RuntimeError("candidate structure path must be a safe relative path")
    return root / relative


def _sha256_fd(fd: int) -> str:
    return _frustratometer_runtime.sha256_fd(fd)


def _open_verified_container(container: Path, expected_sha256: str) -> tuple[int, str]:
    try:
        return _frustratometer_runtime.open_verified_container(container, expected_sha256)
    except _frustratometer_runtime.FrustratometerRuntimeError as exc:
        raise RuntimeError(str(exc)) from exc


def _frustratometer_command(
    *,
    apptainer: str,
    container: Path,
    runner_script: Path,
    lib_dir: Path,
    request_json: Path,
    normalized: Path,
    output_root: Path,
    gpu_id: int,
) -> list[str]:
    if isinstance(gpu_id, bool) or not isinstance(gpu_id, int) or gpu_id < 0:
        raise ValueError("gpu_id must be a non-negative integer")
    return [
        apptainer, "exec", "--no-home", "--nv",
        "--env", "CUDA_DEVICE_ORDER=PCI_BUS_ID",
        "--env", f"CUDA_VISIBLE_DEVICES={gpu_id}",
        "--bind", f"{request_json.resolve()}:/bms/input/prepared_request.json:ro",
        "--bind", f"{normalized.resolve()}:/bms/input/{normalized.name}:ro",
        "--bind", f"{output_root.resolve()}:/bms/output:rw",
        "--bind", f"{runner_script.resolve()}:/probe/run_frustratometer.py:ro",
        "--bind", f"{lib_dir.resolve()}:/probe/lib:ro",
        str(container),
        "/opt/venv/bin/python", "/probe/run_frustratometer.py",
        "--request", "/bms/input/prepared_request.json",
        "--input", f"/bms/input/{normalized.name}",
        "--out", "/bms/output",
        "--accelerator", "gpu",
        "--devices", "1",
        "--num-workers", "0",
    ]


def _execute_pinned_command(argv: list[str], container_fd: int) -> None:
    completed = subprocess.run(
        argv,
        pass_fds=(container_fd,),
        check=False,
        text=True,
        capture_output=True,
    )
    if completed.returncode != 0:
        raise RuntimeError(
            f"PyTorch Frustratometer container execution failed (rc={completed.returncode}): {completed.stderr or completed.stdout}"
        )


def _main(active_pins: list[_frustratometer_runtime.PinnedContainer]) -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--request", type=Path, required=True)
    parser.add_argument("--snapshots", type=Path, required=True)
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--container", type=Path, required=True)
    parser.add_argument("--gpu-id", type=int, default=0)
    parser.add_argument("--apptainer", default=os.environ.get("BMS_CONTAINER_EXECUTABLE", "apptainer"))
    args = parser.parse_args()

    request = json.loads(args.request.read_text(encoding="utf-8"))
    ensemble = json.loads((args.out / "cm_ensemble_v1.json").read_text(encoding="utf-8"))
    snapshots_value = json.loads(args.snapshots.read_text(encoding="utf-8"))
    snapshots = snapshots_value if isinstance(snapshots_value, list) else [snapshots_value]
    snapshot_by_target = {str(item["target_id"]): item for item in snapshots}
    registry = json.loads((args.request.parent / "cm_runtime_registry_v1.json").read_text(encoding="utf-8"))
    expected_container_sha = str((registry.get("analysis_runtime") or {}).get("container_sha256") or "")
    pin = _frustratometer_runtime.PinnedContainer(args.container, expected_container_sha)
    pin.__enter__()
    active_pins.append(pin)

    effective_settings = normalize_cm_frustratometer_settings(request.get("frustratometer_settings"))
    repo_scripts = Path(__file__).resolve().parent
    runner_script = repo_scripts / "run_frustratometer.py"
    lib_dir = repo_scripts / "lib"
    derived = args.out / "derived"
    derived.mkdir(exist_ok=True)

    maps: list[dict[str, Any]] = []
    landscapes: dict[str, dict[str, Any]] = {}
    records: list[dict[str, object]] = []
    clash_rows: dict[tuple[str, str, int, str], bool] = {}

    for candidate in ensemble["candidates"]:
        candidate_id = str(candidate["candidate_id"])
        target_id = str(candidate["backend_coordinates"]["target_id"])
        snapshot = snapshot_by_target.get(target_id)
        if snapshot is None:
            raise RuntimeError(f"candidate target lacks authoritative complex snapshot: {target_id}")
        structure = _candidate_structure_path(args.out, candidate["authoritative_structure_path"])
        if structure.suffix.lower() not in {".cif", ".mmcif", ".pdb"}:
            raise RuntimeError("canonical analysis requires an authoritative coordinate structure")
        source_bytes = read_structure_bytes_nofollow(structure)
        candidate_snapshot = bind_cm_candidate_snapshot_bytes(
            snapshot,
            candidate_id=candidate_id,
            source_bytes=source_bytes,
            source_suffix=structure.suffix,
            source_relative_path=candidate["authoritative_structure_path"],
        )
        candidate_root = derived / candidate_id
        candidate_root.mkdir(parents=True)
        normalized = candidate_root / "normalized.pdb"
        map_path = candidate_root / "cm_structure_map_v1.json"
        snapshot_path = candidate_root / "cm_candidate_complex_snapshot_v1.json"
        landscape_path = candidate_root / "cm_frustration_landscape_v1.json"
        runtime_output = candidate_root / ".frustratometer-runtime-output"
        runtime_output.mkdir()
        snapshot_path.write_bytes(canonical_json_bytes(candidate_snapshot))
        structure_map = normalize_cm_structure(
            input_path=structure,
            output_pdb_path=normalized,
            map_path=map_path,
            target_id=target_id,
            candidate_id=candidate_id,
            complex_snapshot=candidate_snapshot,
            selected_model=None,
            selected_altloc="A",
        )
        prepared_req_path = candidate_root / ".prepared_frustratometer_request.json"
        prepared_req = {
            "contract": CONTRACT,
            "settings": effective_settings,
            "source": {
                "requested_path": str(normalized),
                "filename": normalized.name,
                "sha256": structure_map["normalized_pdb_sha256"],
                "size_bytes": normalized.stat().st_size,
                "source_kind": "workflow_candidate",
                "source_job_id": str(request["request_id"]),
            },
        }
        prepared_req_path.write_bytes(canonical_json_bytes(prepared_req))
        argv = _frustratometer_command(
            apptainer=args.apptainer,
            container=pin.fd_path,
            runner_script=runner_script,
            lib_dir=lib_dir,
            request_json=prepared_req_path,
            normalized=normalized,
            output_root=runtime_output,
            gpu_id=args.gpu_id,
        )
        assert pin.fd is not None
        _execute_pinned_command(argv, pin.fd)
        native_out = runtime_output / DIRECTORY
        landscape = build_cm_landscape_from_frustratometer_output(
            native_out,
            structure_map,
            target_id=target_id,
            candidate_id=candidate_id,
            settings=effective_settings,
            image_digest=pin.sha256,
        )
        landscape_path.write_bytes(canonical_json_bytes(landscape))
        prepared_req_path.unlink(missing_ok=True)
        shutil.rmtree(runtime_output, ignore_errors=True)

        candidate_clashes = build_clash_rows(
            normalized, structure_map, candidate_id=candidate_id,
            detector_id=request["analysis_policy"]["clash_detector_id"],
            detector_version=request["analysis_policy"]["clash_detector_version"],
        )
        if set(clash_rows).intersection(candidate_clashes):
            raise RuntimeError("clash detector emitted duplicate canonical identities")
        clash_rows.update(candidate_clashes)
        maps.append(structure_map)
        landscapes[candidate_id] = landscape
        records.extend([
            _record(args.out, snapshot_path, "candidate_complex_snapshot", candidate_id),
            _record(args.out, normalized, "normalized_pdb", candidate_id),
            _record(args.out, map_path, "structure_map", candidate_id),
            _record(args.out, landscape_path, "frustration_landscape", candidate_id),
        ])

    comparisons: list[dict[str, object]] = []
    resampling_manifest: dict[str, object] | None = None
    pair_request_path = args.request.parent / "cm_resampling_pair_request_v1.json"
    if pair_request_path.is_file() and len(request["targets"]) == 2:
        pair_request = json.loads(pair_request_path.read_text(encoding="utf-8"))
        target_a, target_b = (item["target_id"] for item in request["targets"])
        candidates_a = [item for item in ensemble["candidates"] if item["backend_coordinates"]["target_id"] == target_a]
        candidates_b = [item for item in ensemble["candidates"] if item["backend_coordinates"]["target_id"] == target_b]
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
            raise RuntimeError("state-conditioned comparison has unmatched candidate coordinates")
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
            raise RuntimeError("matched WT/mutant terminal coordinate set is incomplete")

    analysis = analyze_landscapes(
        ensemble, landscapes, policy=request["analysis_policy"], clash_rows=clash_rows,
        comparisons=comparisons,
    )
    analysis_path = derived / "cm_analysis_v1.json"
    analysis_path.write_bytes(canonical_json_bytes(analysis))
    records.append(_record(args.out, analysis_path, "analysis", None))
    state_landscape_analysis = derive_state_landscape_analysis_for_request(
        request, ensemble, [landscapes[key] for key in sorted(landscapes)], maps,
    )
    if state_landscape_analysis is not None:
        state_path = derived / "cm_state_landscape_analysis_v1.json"
        state_path.write_bytes(canonical_json_bytes(state_landscape_analysis))
        records.append(_record(args.out, state_path, "state_landscape_analysis", None))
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
        records.append(_record(args.out, path, role, None))
    if resampling_manifest is not None:
        resampling_path = derived / "cm_resampling_terminal_manifest_v1.json"
        resampling_path.write_bytes(canonical_json_bytes(resampling_manifest))
        records.append(_record(args.out, resampling_path, "resampling", None))
    index_without_hash: dict[str, Any] = {
        "schema_name": "cm_derived_index", "schema_version": 1,
        "request_id": request["request_id"],
        "source_ensemble_sha256": canonical_sha256(ensemble),
        "records": records,
        "structure_maps": maps,
        "landscapes": [landscapes[key] for key in sorted(landscapes)],
        "analysis": analysis,
        "lineage": lineage,
        "support": support,
        "missingness": missingness,
        "resampling": resampling_manifest,
    }
    if state_landscape_analysis is not None:
        index_without_hash["state_landscape_analyses"] = [state_landscape_analysis]
    index = {**index_without_hash, "index_sha256": canonical_sha256(index_without_hash)}
    (args.out / "cm_derived_index_v1.json").write_bytes(canonical_json_bytes(index))
    pin.close()
    active_pins.remove(pin)


def main() -> None:
    active_pins: list[_frustratometer_runtime.PinnedContainer] = []
    try:
        _main(active_pins)
    finally:
        for pin in reversed(active_pins):
            pin.close()


if __name__ == "__main__":
    main()
