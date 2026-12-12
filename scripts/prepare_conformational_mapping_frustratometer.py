#!/usr/bin/env python3
"""Prepare every canonical CM ensemble candidate for PyTorch Frustratometer fanout."""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import shutil
import sys
import tempfile
from pathlib import Path, PurePosixPath
from typing import Any, Mapping

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "platform" / "api"))

from services.conformational_mapping.contracts import canonical_json_bytes, canonical_sha256  # noqa: E402
from services.conformational_mapping.frustratometer_adapter import (  # noqa: E402
    normalize_cm_frustratometer_requiredness,
    normalize_cm_frustratometer_settings,
    prepare_cm_candidate,
    select_cm_frustratometer_candidates,
)


_CANDIDATE_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,127}")


def _safe_candidate_source(canonical_dir: Path, relative_value: object) -> Path:
    if not isinstance(relative_value, str) or not relative_value or "\\" in relative_value:
        raise ValueError("candidate authoritative structure path is missing or unsafe")
    relative = PurePosixPath(relative_value)
    if relative.is_absolute() or relative.as_posix() != relative_value or any(
        part in {"", ".", ".."} for part in relative.parts
    ):
        raise ValueError("candidate authoritative structure path is noncanonical")
    canonical_dir = canonical_dir.resolve(strict=True)
    source = canonical_dir.joinpath(*relative.parts).resolve(strict=True)
    if not source.is_relative_to(canonical_dir) or not source.is_file():
        raise ValueError("candidate authoritative structure is missing or not a regular file")
    return source


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def prepare_ensemble_candidates(
    *,
    parent_job_id: str,
    request_path: Path,
    snapshots_path: Path,
    canonical_dir: Path,
    output_dir: Path,
    manifest_path: Path,
) -> dict[str, Any]:
    canonical_dir = canonical_dir.resolve(strict=True)
    request = json.loads(request_path.read_text(encoding="utf-8"))
    ensemble = json.loads(
        (canonical_dir / "cm_ensemble_v1.json").read_text(encoding="utf-8")
    )
    snapshots_value = json.loads(snapshots_path.read_text(encoding="utf-8"))
    snapshots = snapshots_value if isinstance(snapshots_value, list) else [snapshots_value]
    snapshot_by_target = {
        str(snapshot.get("target_id")): snapshot
        for snapshot in snapshots
        if isinstance(snapshot, Mapping)
    }
    candidates = ensemble.get("candidates")
    expected_cardinality = ensemble.get("expected_cardinality")
    if not isinstance(candidates, list) or not candidates:
        raise ValueError("CM canonical ensemble has no candidates")
    if expected_cardinality != len(candidates):
        raise ValueError("CM canonical ensemble candidate cardinality is incomplete")
    requiredness = normalize_cm_frustratometer_requiredness(
        request.get('frustratometer_requiredness')
    )
    backend = request.get('backend')
    if ensemble.get('backend') not in {None, backend}:
        raise ValueError('CM ensemble backend does not match parent request')
    candidate_ids: list[str] = []
    for candidate in candidates:
        candidate_id = candidate.get("candidate_id") if isinstance(candidate, Mapping) else None
        if not isinstance(candidate_id, str) or _CANDIDATE_ID.fullmatch(candidate_id) is None:
            raise ValueError("CM candidate ID is missing or path-unsafe")
        if candidate_id in candidate_ids:
            raise ValueError("CM canonical ensemble has duplicate candidate IDs")
        coordinates = candidate.get("backend_coordinates")
        if not isinstance(coordinates, Mapping) or coordinates.get("backend") != backend:
            raise ValueError("CM candidate backend coordinates do not match parent request")
        candidate_ids.append(candidate_id)

    if output_dir.exists() or manifest_path.exists():
        raise ValueError("CM PyTorch Frustratometer preparation output already exists")
    output_dir.parent.mkdir(parents=True, exist_ok=True)
    manifest_path.parent.mkdir(parents=True, exist_ok=True)
    staging = Path(tempfile.mkdtemp(prefix=".cm-frustratometer.", dir=output_dir.parent))
    temporary_manifest = manifest_path.with_name(f".{manifest_path.name}.{os.getpid()}.tmp")
    published = False
    try:
        selected_candidates, skipped_candidates, effective_selection = select_cm_frustratometer_candidates(
            candidates,
            requiredness=requiredness,
            selection=request.get('frustratometer_selection'),
        )
        normalized_settings = (
            normalize_cm_frustratometer_settings(request.get('frustratometer_settings'))
            if requiredness != 'disabled' and selected_candidates
            else None
        )
        records: list[dict[str, Any]] = []
        for candidate in selected_candidates:
            candidate_id = str(candidate["candidate_id"])
            coordinates = candidate["backend_coordinates"]
            target_id = str(coordinates["target_id"])
            snapshot = snapshot_by_target.get(target_id)
            if snapshot is None:
                raise ValueError(f"CM candidate target has no complex snapshot: {target_id}")
            source = _safe_candidate_source(
                canonical_dir, candidate["authoritative_structure_path"]
            )
            prepared = prepare_cm_candidate(
                input_path=source,
                candidate_dir=staging / candidate_id,
                target_id=target_id,
                parent_job_id=parent_job_id,
                candidate_id=candidate_id,
                complex_snapshot=snapshot,
                frustratometer_settings=normalized_settings,
                source_relative_path=str(candidate["authoritative_structure_path"]),
            )
            records.append({
                "candidate_id": candidate_id,
                "target_id": target_id,
                "backend_coordinates": dict(coordinates),
                "source_sha256": prepared["source_sha256"],
                "normalized_pdb_sha256": prepared["normalized_pdb_sha256"],
                "structure_map_sha256": prepared["structure_map_sha256"],
                "cm_complex_snapshot_sha256": prepared["cm_complex_snapshot_sha256"],
                "settings_sha256": prepared["settings_sha256"],
                "pdb_relative_path": prepared["pdb_relative_path"],
                "structure_map_relative_path": prepared["structure_map_relative_path"],
                "snapshot_relative_path": prepared["snapshot_relative_path"],
            })
        selected_ids = [str(candidate['candidate_id']) for candidate in selected_candidates]
        skipped_ids = [str(candidate['candidate_id']) for candidate in skipped_candidates]
        if not records:
            prep_status = 'skipped'
        elif len(records) == expected_cardinality:
            prep_status = 'complete'
        else:
            prep_status = 'partial'
        manifest = {
            'schema_name': 'cm_frustratometer_preparation_manifest',
            'schema_version': 1,
            'parent_job_id': parent_job_id,
            'parent_workflow_id': 'conformational_mapping',
            'backend': backend,
            'requiredness': requiredness,
            'status': prep_status,
            'expected_cardinality': expected_cardinality,
            'total_candidates': expected_cardinality,
            'selected_cardinality': len(records),
            'selected_candidate_ids': selected_ids,
            'skipped_candidate_ids': skipped_ids,
            'excluded_candidate_ids': skipped_ids,
            'selection': effective_selection,
            'settings': normalized_settings,
            'settings_sha256': canonical_sha256(normalized_settings) if normalized_settings is not None else None,
            'candidates': records,
        }
        temporary_manifest.write_bytes(canonical_json_bytes(manifest))
        os.replace(staging, output_dir)
        published = True
        os.replace(temporary_manifest, manifest_path)
        return manifest
    except BaseException:
        if published:
            shutil.rmtree(output_dir, ignore_errors=True)
        raise
    finally:
        shutil.rmtree(staging, ignore_errors=True)
        temporary_manifest.unlink(missing_ok=True)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--parent-job-id", required=True)
    parser.add_argument("--request", type=Path, required=True)
    parser.add_argument("--snapshots", type=Path, required=True)
    parser.add_argument("--canonical", type=Path, required=True)
    parser.add_argument("--output-dir", type=Path, required=True)
    parser.add_argument("--manifest", type=Path, required=True)
    args = parser.parse_args(argv)
    try:
        prepare_ensemble_candidates(
            parent_job_id=args.parent_job_id,
            request_path=args.request,
            snapshots_path=args.snapshots,
            canonical_dir=args.canonical,
            output_dir=args.output_dir,
            manifest_path=args.manifest,
        )
    except Exception as exc:
        print(f"cm_frustratometer_preparation_error:{exc}", file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
