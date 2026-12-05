from __future__ import annotations

import hashlib
import json
import math
import os
import re
import stat
import statistics
import tempfile
from datetime import datetime, timezone
from pathlib import Path, PurePosixPath
from typing import Any, Mapping

from .analyzers import prepare_specialized_analyzers
from .contract import atom_order_identity, build_atom_order_manifest

ANALYSIS_SCHEMA = "bms.md.analysis.v1"
METHOD = "md_backbone_rmsd_v1"
SELECTION = "protein and backbone"
MAX_POINTS_LIMIT = 10_000
RUNTIME_SHA256_ENV = "BMS_MD_ANALYSIS_SIF_SHA256"


class MDAnalysisContractError(RuntimeError):
    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _fsync_directory(path: Path) -> None:
    descriptor = os.open(path, os.O_RDONLY | getattr(os, "O_DIRECTORY", 0))
    try:
        os.fsync(descriptor)
    finally:
        os.close(descriptor)


def _assert_finite_json(value: Any, *, location: str = "$") -> None:
    if isinstance(value, float) and not math.isfinite(value):
        raise MDAnalysisContractError(
            "MD_ANALYSIS_NON_FINITE",
            f"analysis evidence contains a non-finite number at {location}",
        )
    if isinstance(value, Mapping):
        for key, nested in value.items():
            _assert_finite_json(nested, location=f"{location}.{key}")
    elif isinstance(value, (list, tuple)):
        for index, nested in enumerate(value):
            _assert_finite_json(nested, location=f"{location}[{index}]")


def _json_bytes(payload: Mapping[str, Any]) -> bytes:
    _assert_finite_json(payload)
    try:
        return (json.dumps(payload, indent=2, sort_keys=True, allow_nan=False) + "\n").encode("utf-8")
    except (TypeError, ValueError) as exc:
        raise MDAnalysisContractError("MD_ANALYSIS_JSON_INVALID", "analysis evidence is not strict JSON") from exc


def _write_json_atomic(path: Path, payload: Mapping[str, Any]) -> None:
    temporary = path.with_suffix(path.suffix + f".tmp-{os.getpid()}")
    try:
        temporary.write_bytes(_json_bytes(payload))
        with temporary.open("rb") as handle:
            os.fsync(handle.fileno())
        os.replace(temporary, path)
        _fsync_directory(path.parent)
    finally:
        temporary.unlink(missing_ok=True)


def _publish_staged_generation(
    staged: list[tuple[Path, Path]],
    *,
    commit_marker: Path,
) -> None:
    if not staged or staged[-1][1] != commit_marker:
        raise ValueError("commit marker must be the final staged target")
    transaction = f"{os.getpid()}-{os.urandom(8).hex()}"
    backups: dict[Path, Path | None] = {}
    parent = commit_marker.parent
    if any(target.parent != parent for _, target in staged):
        raise ValueError("all generation artifacts must share one directory")
    try:
        for temporary, target in staged:
            if temporary.parent != parent:
                raise ValueError("staged artifact must share the target directory")
            if not temporary.is_file():
                raise FileNotFoundError(temporary)
            with temporary.open("rb") as handle:
                os.fsync(handle.fileno())
            backup: Path | None = None
            if target.exists():
                backup = target.with_name(f"{target.name}.backup-{transaction}")
                os.link(target, backup)
            backups[target] = backup
        _fsync_directory(parent)
        for temporary, target in staged:
            os.replace(temporary, target)
        _fsync_directory(parent)
    except BaseException:
        for _, target in reversed(staged):
            backup = backups.get(target)
            if backup is None:
                target.unlink(missing_ok=True)
            elif backup.exists():
                os.rename(backup, target)
        _fsync_directory(parent)
        raise
    finally:
        for temporary, _ in staged:
            temporary.unlink(missing_ok=True)
        for backup in backups.values():
            if backup is not None:
                backup.unlink(missing_ok=True)


def _implementation_sha256() -> str:
    repo_root = Path(__file__).resolve().parents[2]
    paths = [
        Path(__file__).resolve(),
        Path(__file__).resolve().with_name("analyzers.py"),
        Path(__file__).resolve().with_name("contract.py"),
        repo_root / "schemas" / "md_analysis_v1.schema.json",
    ]
    digest = hashlib.sha256()
    for path in sorted(paths, key=lambda value: value.relative_to(repo_root).as_posix()):
        relative = path.relative_to(repo_root).as_posix()
        digest.update(relative.encode("utf-8") + b"\0")
        digest.update(path.read_bytes())
    return digest.hexdigest()


def resolve_runtime_sha256(explicit: str | None = None, *, environ: Mapping[str, str] | None = None) -> str:
    environment = os.environ if environ is None else environ
    value = explicit or environment.get(RUNTIME_SHA256_ENV)
    if not isinstance(value, str) or not re.fullmatch(r"[0-9a-f]{64}", value):
        raise MDAnalysisContractError(
            "MD_ANALYSIS_RUNTIME_IDENTITY_MISSING",
            "qualified MDAnalysis runtime SIF SHA-256 is missing or invalid",
        )
    return value


def _canonical_json_sha256(payload: Mapping[str, Any]) -> str:
    encoded = json.dumps(payload, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def analysis_identity_sha256(report: Mapping[str, Any]) -> str:
    scientific_content = {
        key: value
        for key, value in report.items()
        if key not in {"created_at", "analysis_identity_sha256"}
    }
    return _canonical_json_sha256(scientific_content)


def _open_contained_artifact(root: Path, raw: Any) -> tuple[int, Path]:
    if not isinstance(raw, str) or not raw or raw.startswith("/") or "\\" in raw:
        raise MDAnalysisContractError("MD_ANALYSIS_PATH_ESCAPE", "artifact path is not a contained relative path")
    relative = PurePosixPath(raw)
    if relative.as_posix() != raw or any(part in {"", ".", ".."} for part in relative.parts):
        raise MDAnalysisContractError("MD_ANALYSIS_PATH_ESCAPE", "artifact path is not a contained relative path")
    resolved_root = root.resolve(strict=True)
    directory_descriptor = os.open(resolved_root, os.O_RDONLY | getattr(os, "O_DIRECTORY", 0))
    try:
        for component in relative.parts[:-1]:
            next_descriptor = os.open(
                component,
                os.O_RDONLY | getattr(os, "O_DIRECTORY", 0) | getattr(os, "O_NOFOLLOW", 0),
                dir_fd=directory_descriptor,
            )
            os.close(directory_descriptor)
            directory_descriptor = next_descriptor
        opened = os.open(
            relative.parts[-1],
            os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0),
            dir_fd=directory_descriptor,
        )
        return opened, resolved_root.joinpath(*relative.parts)
    except OSError as exc:
        raise MDAnalysisContractError("MD_ANALYSIS_ARTIFACT_MISSING", "declared artifact is unavailable") from exc
    finally:
        os.close(directory_descriptor)


MAX_INLINE_SNAPSHOT_BYTES = 64 * 1024 * 1024


def _stat_fingerprint(stat_result: os.stat_result) -> tuple[int, int, int, int, int]:
    return (
        stat_result.st_dev,
        stat_result.st_ino,
        stat_result.st_size,
        stat_result.st_mtime_ns,
        stat_result.st_ctime_ns,
    )


def _verify_artifact(
    root: Path,
    record: Mapping[str, Any],
    *,
    snapshot_root: Path | None = None,
    fingerprints: list[tuple[Path, tuple[int, int, int, int, int]]] | None = None,
) -> tuple[Path, str]:
    digest = record.get("sha256")
    size = record.get("bytes")
    if not isinstance(digest, str) or not re.fullmatch(r"[0-9a-f]{64}", digest):
        raise MDAnalysisContractError("MD_ANALYSIS_INVALID_ARTIFACT", "artifact SHA-256 is missing or invalid")
    if isinstance(size, bool) or not isinstance(size, int) or size < 0:
        raise MDAnalysisContractError("MD_ANALYSIS_INVALID_ARTIFACT", "artifact byte size is missing or invalid")
    try:
        opened, source_path = _open_contained_artifact(root, record.get("path"))
    except OSError as exc:
        raise MDAnalysisContractError("MD_ANALYSIS_ARTIFACT_MISSING", "declared artifact is unavailable") from exc
    actual_digest = hashlib.sha256()
    consumed = 0
    snapshot_path: Path | None = None
    snapshot_handle: Any = None
    before_fp: tuple[int, int, int, int, int] | None = None
    try:
        stat_result = os.fstat(opened)
        if not stat.S_ISREG(stat_result.st_mode) or stat_result.st_size != size:
            raise MDAnalysisContractError("MD_ANALYSIS_SIZE_MISMATCH", "artifact size does not match its manifest")
        before_fp = _stat_fingerprint(stat_result)
        # Copy small artifacts into the private snapshot directory; avoid copying
        # multi-hundred-MB trajectories into /tmp by verifying their stat fingerprint
        # before and after MDAnalysis finishes reading.
        copy_to_snapshot = snapshot_root is not None and size <= MAX_INLINE_SNAPSHOT_BYTES
        if copy_to_snapshot:
            snapshot_root = Path(snapshot_root)
            snapshot_root.mkdir(mode=0o700, parents=True, exist_ok=True)
            snapshot_path = snapshot_root / f"{os.urandom(16).hex()}{source_path.suffix.lower()}"
            snapshot_handle = snapshot_path.open("xb")
        while True:
            chunk = os.read(opened, 1024 * 1024)
            if not chunk:
                break
            consumed += len(chunk)
            actual_digest.update(chunk)
            if snapshot_handle is not None:
                snapshot_handle.write(chunk)
        if snapshot_handle is not None:
            snapshot_handle.flush()
            os.fsync(snapshot_handle.fileno())
    finally:
        if snapshot_handle is not None:
            snapshot_handle.close()
        os.close(opened)
    if consumed != size:
        if snapshot_path is not None:
            snapshot_path.unlink(missing_ok=True)
        raise MDAnalysisContractError("MD_ANALYSIS_SIZE_MISMATCH", "artifact size changed while hashing")
    if actual_digest.hexdigest() != digest:
        if snapshot_path is not None:
            snapshot_path.unlink(missing_ok=True)
        raise MDAnalysisContractError("MD_ANALYSIS_HASH_MISMATCH", "artifact SHA-256 does not match its manifest")
    if snapshot_path is None and fingerprints is not None and before_fp is not None:
        fingerprints.append((source_path, before_fp))
    return snapshot_path or source_path, digest


def _role_record(manifest: Mapping[str, Any], role: str) -> Mapping[str, Any]:
    artifacts = manifest.get("artifacts")
    if not isinstance(artifacts, Mapping):
        raise MDAnalysisContractError("MD_ANALYSIS_MISSING_ROLE", f"missing required artifact role: {role}")
    matches = [value for value in artifacts.values() if isinstance(value, Mapping) and value.get("semantic_role") == role]
    if len(matches) != 1:
        raise MDAnalysisContractError("MD_ANALYSIS_MISSING_ROLE", f"expected exactly one artifact role: {role}")
    return matches[0]


def _base_report(
    manifest_path: Path,
    *,
    version: str = "unavailable",
    runtime_sha256: str | None = None,
) -> dict[str, Any]:
    manifest_sha256 = _sha256(manifest_path) if manifest_path.is_file() else None
    tool: dict[str, Any] = {
        "name": "MDAnalysis",
        "version": version,
        "implementation_sha256": _implementation_sha256(),
    }
    if runtime_sha256 is not None:
        tool["runtime_sif_sha256"] = runtime_sha256
    return {
        "schema": ANALYSIS_SCHEMA,
        "status": "failed",
        "method": METHOD,
        "created_at": datetime.now(timezone.utc).isoformat(),
        "inputs": {"manifest_sha256": manifest_sha256},
        "tool": tool,
    }


def _attach_constant_ph(
    report: dict[str, Any],
    manifest_path: Path,
    manifest: Mapping[str, Any],
    *,
    max_points: int,
) -> None:
    options = manifest.get("config", {}).get("analysis") or {}
    raw_discard = options.get("cphmd_discard_fraction", 0.0)
    discard_fraction = float(raw_discard) if raw_discard is not None else 0.0
    try:
        from .cphmd_analysis import analyze_replica_cphmd
        constant_ph = analyze_replica_cphmd(
            manifest_path,
            manifest,
            max_points=max_points,
            discard_fraction=discard_fraction,
        )
    except MDAnalysisContractError:
        raise
    except Exception as exc:
        raise MDAnalysisContractError(
            "MD_ANALYSIS_CPHMD_FAILED",
            f"constant-pH analysis failed: {exc}",
        ) from exc
    if constant_ph is not None:
        report["constant_ph"] = constant_ph


def _analyze_manifest_from_snapshots(
    manifest_path: Path,
    *,
    stride: int = 1,
    max_points: int = 2000,
    runtime_sha256: str | None = None,
    snapshot_root: Path,
) -> dict[str, Any]:
    manifest_path = Path(manifest_path).resolve()
    resolved_runtime_sha256 = resolve_runtime_sha256(runtime_sha256)
    if stride < 1 or not 1 <= max_points <= MAX_POINTS_LIMIT:
        raise MDAnalysisContractError("MD_ANALYSIS_INVALID_POLICY", "stride and max_points are outside supported bounds")
    try:
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    except (OSError, ValueError, json.JSONDecodeError) as exc:
        raise MDAnalysisContractError("MD_ANALYSIS_MANIFEST_INVALID", "replica manifest is unavailable or invalid") from exc
    _validate_run_manifest_schema(manifest)
    if manifest.get("status") != "completed":
        raise MDAnalysisContractError("MD_ANALYSIS_UNSUPPORTED_PAIR", "analysis requires a completed bms.md.run.v1 manifest")
    topology_record = _role_record(manifest, "analysis_topology")
    trajectory_record = _role_record(manifest, "analysis_trajectory")
    atom_order_record = _role_record(manifest, "atom_order_manifest")
    identity = topology_record.get("atom_order_identity")
    if not isinstance(identity, str) or not re.fullmatch(r"sha256:[0-9a-f]{64}", identity) or trajectory_record.get("atom_order_identity") != identity:
        raise MDAnalysisContractError("MD_ANALYSIS_ATOM_ORDER_MISMATCH", "topology and trajectory atom-order identities do not match")
    verified_fingerprints: list[tuple[Path, tuple[int, int, int, int, int]]] = []
    topology, topology_hash = _verify_artifact(
        manifest_path.parent,
        topology_record,
        snapshot_root=snapshot_root,
        fingerprints=verified_fingerprints,
    )
    trajectory, trajectory_hash = _verify_artifact(
        manifest_path.parent,
        trajectory_record,
        snapshot_root=snapshot_root,
        fingerprints=verified_fingerprints,
    )
    atom_order_path, atom_order_hash = _verify_artifact(
        manifest_path.parent,
        atom_order_record,
        snapshot_root=snapshot_root,
        fingerprints=verified_fingerprints,
    )
    if identity != f"sha256:{atom_order_hash}":
        raise MDAnalysisContractError("MD_ANALYSIS_ATOM_ORDER_MISMATCH", "atom-order identity does not bind the declared atom-order manifest")
    try:
        atom_order_manifest = json.loads(atom_order_path.read_text(encoding="utf-8"))
    except (OSError, ValueError, json.JSONDecodeError) as exc:
        raise MDAnalysisContractError("MD_ANALYSIS_ATOM_ORDER_MISMATCH", "atom-order manifest is unavailable or invalid") from exc
    if (
        not isinstance(atom_order_manifest, Mapping)
        or atom_order_manifest.get("schema") != "bms.md.atom-order.v1"
        or not isinstance(atom_order_manifest.get("atom_count"), int)
        or atom_order_manifest.get("atom_count", 0) < 1
        or not isinstance(atom_order_manifest.get("atoms"), list)
        or len(atom_order_manifest["atoms"]) != atom_order_manifest["atom_count"]
    ):
        raise MDAnalysisContractError("MD_ANALYSIS_ATOM_ORDER_MISMATCH", "atom-order manifest contract is invalid")
    try:
        topology_atom_order = build_atom_order_manifest(topology)
    except ValueError as exc:
        raise MDAnalysisContractError(
            "MD_ANALYSIS_ATOM_ORDER_MISMATCH",
            "analysis topology cannot establish canonical atom order",
        ) from exc
    if topology_atom_order != atom_order_manifest or atom_order_identity(topology_atom_order) != identity:
        raise MDAnalysisContractError(
            "MD_ANALYSIS_ATOM_ORDER_MISMATCH",
            "atom-order manifest does not match the canonical topology atom order",
        )
    if (topology.suffix.lower(), trajectory.suffix.lower()) not in {(".gro", ".xtc"), (".gro", ".trr"), (".pdb", ".dcd")}:
        raise MDAnalysisContractError(
            "MD_ANALYSIS_UNSUPPORTED_PAIR",
            "MD analysis supports checksum-bound GRO+XTC, GRO+TRR, and PDB+DCD pairs",
        )

    # Prefer production_tpr as MDAnalysis topology when present so covalent bonds (for PBC unwrap)
    # and per-molecule segments (for multi-chain interface contacts & RMSF) are preserved!
    mda_topology = topology
    try:
        tpr_record = _role_record(manifest, "production_tpr")
        tpr_path, _ = _verify_artifact(manifest_path.parent, tpr_record, snapshot_root=snapshot_root)
        if tpr_path.suffix.lower() == ".tpr" and tpr_path.is_file():
            mda_topology = tpr_path
    except MDAnalysisContractError:
        pass

    try:
        import MDAnalysis as mda
        import numpy as np
        from MDAnalysis.analysis import align, rms
        from MDAnalysis.transformations import center_in_box, unwrap
        from MDAnalysis.transformations.nojump import NoJump
    except ImportError as exc:
        raise MDAnalysisContractError("MD_ANALYSIS_RUNTIME_UNAVAILABLE", "pinned MDAnalysis runtime is unavailable") from exc

    try:
        try:
            universe = mda.Universe(str(mda_topology), str(trajectory))
        except Exception:
            if mda_topology != topology:
                universe = mda.Universe(str(topology), str(trajectory))
            else:
                raise
        if universe.atoms.n_atoms != atom_order_manifest["atom_count"]:
            raise MDAnalysisContractError(
                "MD_ANALYSIS_ATOM_ORDER_MISMATCH",
                "topology atom count does not match the atom-order manifest",
            )
        options = manifest.get("config", {}).get("analysis") or {}
        selection = options.get("selection", SELECTION)
        backbone = universe.select_atoms(selection) if selection else universe.atoms[:0]
        if backbone.n_atoms == 0:
            report = _base_report(manifest_path, version=str(mda.__version__), runtime_sha256=resolved_runtime_sha256)
            report.update(
                status="not_applicable",
                job_id=str(manifest["job_id"]),
                replica=int(manifest["replica_index"]),
                selection=selection,
                reason="structural analysis disabled" if selection is None else f"selection is empty: {selection}",
            )
            specialized, states = prepare_specialized_analyzers(universe, manifest, max_points=max_points)
            if specialized:
                contact_stride = max(stride, math.ceil(len(universe.trajectory) / max_points))
                for ts in universe.trajectory[::contact_stride]:
                    for analyzer in specialized:
                        analyzer.sample(int(ts.frame), float(ts.time))
            report["specialized_analyzers"] = states + [analyzer.result() for analyzer in specialized]
            _attach_constant_ph(report, manifest_path, manifest, max_points=max_points)
            report["analysis_identity_sha256"] = analysis_identity_sha256(report)
            return report

        # Guard PBC transforms on valid nonzero box dimensions (supports boxless/vacuum v3 runs!).
        # Unwrap covalent molecules first (when TPR bond topology is loaded), then NoJump, then center
        # WITHOUT wrap=True (which would re-split unwrapped coordinates across periodic faces!).
        dims = universe.dimensions
        has_valid_box = dims is not None and len(dims) >= 3 and all(float(v) > 0.0 for v in dims[:3])
        if has_valid_box:
            transforms: list[Any] = []
            if hasattr(universe, "bonds") and len(universe.bonds) > 0:
                transforms.append(unwrap(universe.atoms))
            transforms.append(NoJump(check_continuity=True))
            transforms.append(center_in_box(backbone, wrap=False))
            universe.trajectory.add_transformations(*transforms)

        frame_count = len(universe.trajectory)
        effective_stride = max(stride, math.ceil(frame_count / max_points))
        admitted = list(range(0, frame_count, effective_stride))
        if admitted and admitted[-1] != frame_count - 1:
            if len(admitted) == max_points:
                admitted[-1] = frame_count - 1
            else:
                admitted.append(frame_count - 1)
        if not admitted:
            raise MDAnalysisContractError("MD_ANALYSIS_CORRUPT_TRAJECTORY", "trajectory contains no admitted frames")
        admitted_set = set(admitted)
        reference = None
        values: list[dict[str, Any]] = []
        coordinate_sum = np.zeros((backbone.n_atoms, 3), dtype=np.float64)
        coordinate_square_sum = np.zeros((backbone.n_atoms, 3), dtype=np.float64)
        specialized, specialized_states = prepare_specialized_analyzers(universe, manifest, max_points=max_points)
        for ts in universe.trajectory:
            source_frame = int(ts.frame)
            if source_frame not in admitted_set:
                continue
            # CRITICAL PHYSICS FIX: Sample PBC minimum-image distances BEFORE align.alignto rotates
            # coordinates out of the canonical lab box frame!
            for analyzer in specialized:
                analyzer.sample(source_frame, float(ts.time))
            if reference is None:
                reference = mda.Merge(backbone).load_new(backbone.positions.copy()[None, :, :])
            # Use explicit mobile/reference dict selection so index-based/spatial custom selections
            # never crash against the subset-only merged reference Universe!
            align.alignto(
                universe,
                reference,
                select={"mobile": selection, "reference": "all"},
                weights="mass",
                match_atoms=False,
            )
            value = float(
                rms.rmsd(
                    backbone.positions,
                    reference.atoms.positions,
                    weights=backbone.masses,
                    center=False,
                    superposition=False,
                )
            )
            if not math.isfinite(value):
                raise MDAnalysisContractError("MD_ANALYSIS_CORRUPT_TRAJECTORY", "RMSD produced a non-finite value")
            radius_of_gyration = float(backbone.radius_of_gyration())
            if not math.isfinite(radius_of_gyration):
                raise MDAnalysisContractError("MD_ANALYSIS_CORRUPT_TRAJECTORY", "radius of gyration produced a non-finite value")
            coordinates = backbone.positions.astype(np.float64, copy=True)
            coordinate_sum += coordinates
            coordinate_square_sum += coordinates * coordinates
            values.append({
                "replica": int(manifest["replica_index"]),
                "time_ps": float(ts.time),
                "source_frame": source_frame,
                "rmsd_angstrom": value,
                "radius_of_gyration_angstrom": radius_of_gyration,
            })
    except MDAnalysisContractError:
        raise
    except Exception as exc:
        raise MDAnalysisContractError("MD_ANALYSIS_CORRUPT_TRAJECTORY", "MDAnalysis rejected the topology/trajectory pair") from exc

    _, post_topology_hash = _verify_artifact(manifest_path.parent, topology_record)
    _, post_trajectory_hash = _verify_artifact(manifest_path.parent, trajectory_record)
    _, post_atom_order_hash = _verify_artifact(manifest_path.parent, atom_order_record)
    if (
        post_topology_hash != topology_hash
        or post_trajectory_hash != trajectory_hash
        or post_atom_order_hash != atom_order_hash
    ):
        raise MDAnalysisContractError("MD_ANALYSIS_INPUT_DRIFT", "analysis inputs changed while the trajectory was being read")

    rmsd_values = [point["rmsd_angstrom"] for point in values]
    mean_coordinates = coordinate_sum / len(values)
    coordinate_variance = np.maximum(coordinate_square_sum / len(values) - mean_coordinates * mean_coordinates, 0.0)
    atom_rmsf = np.sqrt(coordinate_variance.sum(axis=1))
    local_atom_index = {int(atom_index): local_index for local_index, atom_index in enumerate(backbone.indices)}
    residue_metrics: list[dict[str, Any]] = []
    for residue in backbone.residues:
        local_indices = [local_atom_index[int(atom_index)] for atom_index in residue.atoms.indices if int(atom_index) in local_atom_index]
        if not local_indices:
            continue
        residue_metrics.append({
            "segid": str(residue.segid or ""),
            "resid": int(residue.resid),
            "resname": str(residue.resname),
            ("backbone_rmsf_angstrom" if selection == SELECTION else "rmsf_angstrom"): float(np.sqrt(np.mean(np.square(atom_rmsf[local_indices])))),
            ("backbone_atom_count" if selection == SELECTION else "atom_count"): len(local_indices),
        })
    block_count = min(5, len(values))
    block_statistics: list[dict[str, Any]] = []
    for block_index in range(block_count):
        start = block_index * len(values) // block_count
        stop = (block_index + 1) * len(values) // block_count
        block = values[start:stop]
        if block:
            block_statistics.append({
                "block": block_index,
                "count": len(block),
                "source_frame_start": block[0]["source_frame"],
                "source_frame_stop": block[-1]["source_frame"],
                "time_ps_start": block[0]["time_ps"],
                "time_ps_stop": block[-1]["time_ps"],
                "mean_rmsd_angstrom": statistics.fmean(point["rmsd_angstrom"] for point in block),
                "mean_radius_of_gyration_angstrom": statistics.fmean(point["radius_of_gyration_angstrom"] for point in block),
            })
    policy = {
        "pbc": "nojump_then_center_protein" if selection == SELECTION else "nojump_then_center_selection",
        "alignment": "mass_weighted_backbone_fit" if selection == SELECTION else "mass_weighted_selection_fit",
        "exclusions": "non_protein_and_non_backbone" if selection == SELECTION else "outside_selection",
        "requested_stride": stride,
        "effective_stride": effective_stride,
        "max_points": max_points,
    }
    report = _base_report(
        manifest_path,
        version=str(mda.__version__),
        runtime_sha256=resolved_runtime_sha256,
    )
    report.update({
        "status": "completed",
        "job_id": str(manifest["job_id"]),
        "replica": int(manifest["replica_index"]),
        "selection": selection,
        "reference": "first_admitted_frame",
        "policy": policy,
        "policy_sha256": _canonical_json_sha256(policy),
        "frame_admission": {
            "source_frame_count": frame_count,
            "admitted_frame_count": len(values),
            "first_source_frame": values[0]["source_frame"],
            "last_source_frame": values[-1]["source_frame"],
            "first_time_ps": values[0]["time_ps"],
            "last_time_ps": values[-1]["time_ps"],
        },
        "units": {"time": "ps", "rmsd": "angstrom"},
        "points": values,
        "summary": {
            "count": len(values), "min": min(rmsd_values), "mean": statistics.fmean(rmsd_values),
            "max": max(rmsd_values), "final": rmsd_values[-1],
        },
        "residue_metrics": residue_metrics,
        "block_statistics": block_statistics,
        "evidence": {
            "status": "insufficient_evidence",
            "reason": "a per-replica structural trace cannot establish ensemble convergence or equilibrium",
            "statistical_unit": "replica",
            "frames_are_independent_replicates": False,
        },
        "observables": {
            ("backbone_rmsd" if selection == SELECTION else "selection_rmsd"): "completed",
            ("backbone_rmsf" if selection == SELECTION else "selection_rmsf"): "completed",
            "radius_of_gyration": "completed",
            "sasa": "unavailable_validated_backend",
        },
        "specialized_analyzers": specialized_states + [analyzer.result() for analyzer in specialized],
    })
    report["method"] = METHOD if selection == SELECTION else "md_selection_rmsd_v1"
    report["inputs"].update({
        "topology_sha256": topology_hash,
        "trajectory_sha256": trajectory_hash,
        "atom_order_manifest_sha256": atom_order_hash,
        "atom_order_identity": identity,
    })
    for path, expected_fp in verified_fingerprints:
        try:
            current_stat = os.lstat(path)
        except OSError as exc:
            raise MDAnalysisContractError("MD_ANALYSIS_ARTIFACT_MISSING", "verified artifact disappeared during analysis") from exc
        if not stat.S_ISREG(current_stat.st_mode) or _stat_fingerprint(current_stat) != expected_fp:
            raise MDAnalysisContractError("MD_ANALYSIS_HASH_MISMATCH", "verified artifact changed during analysis")
    _attach_constant_ph(report, manifest_path, manifest, max_points=max_points)
    report["analysis_identity_sha256"] = analysis_identity_sha256(report)
    return report


def analyze_manifest(
    manifest_path: Path,
    *,
    stride: int = 1,
    max_points: int = 2000,
    runtime_sha256: str | None = None,
) -> dict[str, Any]:
    with tempfile.TemporaryDirectory(prefix="bms-md-analysis-inputs-") as temporary:
        return _analyze_manifest_from_snapshots(
            manifest_path,
            stride=stride,
            max_points=max_points,
            runtime_sha256=runtime_sha256,
            snapshot_root=Path(temporary),
        )


def _validate_report_schema(report: Mapping[str, Any]) -> None:
    _assert_finite_json(report)
    try:
        from jsonschema import Draft202012Validator
    except ImportError as exc:
        raise MDAnalysisContractError(
            "MD_ANALYSIS_RUNTIME_UNAVAILABLE",
            "pinned JSON Schema validator is unavailable",
        ) from exc
    schema_path = Path(__file__).resolve().parents[2] / "schemas" / "md_analysis_v1.schema.json"
    try:
        schema = json.loads(schema_path.read_text(encoding="utf-8"))
        Draft202012Validator(schema).validate(report)
    except MDAnalysisContractError:
        raise
    except Exception as exc:
        raise MDAnalysisContractError("MD_ANALYSIS_SCHEMA_INVALID", "analysis report failed its pinned JSON Schema") from exc


def _validate_run_manifest_schema(manifest: Mapping[str, Any]) -> None:
    try:
        from jsonschema import Draft202012Validator

        schema_path = Path(__file__).resolve().parents[2] / "schemas" / "md_run_v1.schema.json"
        schema = json.loads(schema_path.read_text(encoding="utf-8"))
        Draft202012Validator(schema).validate(manifest)
    except Exception as exc:
        raise MDAnalysisContractError(
            "MD_ANALYSIS_MANIFEST_INVALID",
            "replica manifest fails the authoritative bms.md.run.v1 schema",
        ) from exc


def write_analysis_report(
    manifest_path: Path,
    output_path: Path,
    *,
    stride: int = 1,
    max_points: int = 2000,
    runtime_sha256: str | None = None,
) -> tuple[Path, bool]:
    manifest_path = Path(manifest_path).resolve()
    resolved_runtime: str | None = None
    try:
        resolved_runtime = resolve_runtime_sha256(runtime_sha256)
        report = analyze_manifest(
            manifest_path,
            stride=stride,
            max_points=max_points,
            runtime_sha256=resolved_runtime,
        )
        success = True
    except MDAnalysisContractError as exc:
        report = _base_report(manifest_path, runtime_sha256=resolved_runtime)
        report["failure"] = {"code": exc.code, "message": str(exc)}
        report["analysis_identity_sha256"] = analysis_identity_sha256(report)
        success = False
    try:
        manifest = json.loads(manifest_path.read_text())
    except (OSError, ValueError):
        manifest = {}
    if manifest.get("job_id") and type(manifest.get("replica_index")) is int:
        report.update(job_id=manifest["job_id"], replica=manifest["replica_index"])
    coordinates = (manifest.get("config", {}).get("analysis") or {}).get("pull_coordinates", [])
    if success and coordinates:
        from .analyzers import pull_coordinate_reports
        try:
            record = _role_record(manifest, "pull_coordinates")
            with tempfile.TemporaryDirectory(prefix="bms-md-pull-") as temporary:
                path, digest = _verify_artifact(manifest_path.parent, record, snapshot_root=Path(temporary))
                report["pull_coordinates"] = pull_coordinate_reports(
                    path, coordinates, replica=manifest["replica_index"], max_points=max_points)
            report["pull_source"] = {"sha256": digest, "path": record["path"]}
        except Exception as exc:
            report["pull_error"] = {"code": getattr(exc, "code", "MD_PULL_ANALYSIS_FAILED"), "message": str(exc)}
    report["analysis_identity_sha256"] = analysis_identity_sha256(report)
    output_path = Path(output_path)
    output_path.parent.mkdir(parents=True, exist_ok=True)
    transaction = f"{os.getpid()}-{os.urandom(8).hex()}"
    staged_tables: list[tuple[Path, Path]] = []
    if success and report["status"] == "completed":
        try:
            import pyarrow as pa  # pyright: ignore[reportMissingImports]
            import pyarrow.parquet as parquet  # pyright: ignore[reportMissingImports]

            tables = {
                "timeseries": pa.Table.from_pylist(report["points"]),
                "residue_metrics": pa.Table.from_pylist(report["residue_metrics"]),
            }
            derived: dict[str, dict[str, Any]] = {}
            for name, table in tables.items():
                target = output_path.parent / f"{output_path.stem}.{name}.parquet"
                temporary_table = target.with_name(f"{target.name}.tmp-{transaction}")
                parquet.write_table(table, temporary_table, compression="zstd")
                staged_tables.append((temporary_table, target))
                derived[name] = {
                    "path": target.name,
                    "bytes": temporary_table.stat().st_size,
                    "sha256": _sha256(temporary_table),
                }
            report["derived_artifacts"] = derived
            report["analysis_identity_sha256"] = analysis_identity_sha256(report)
            _validate_report_schema(report)
        except Exception as exc:
            for temporary, _ in staged_tables:
                temporary.unlink(missing_ok=True)
            staged_tables = []
            code = exc.code if isinstance(exc, MDAnalysisContractError) else "MD_ANALYSIS_PARQUET_UNAVAILABLE"
            message = str(exc) if isinstance(exc, MDAnalysisContractError) else "authoritative Parquet artifacts could not be emitted by the pinned runtime"
            preserved_job_id = report.get("job_id")
            preserved_replica = report.get("replica")
            report = _base_report(manifest_path, runtime_sha256=resolved_runtime)
            if preserved_job_id is not None:
                report["job_id"] = preserved_job_id
            if preserved_replica is not None:
                report["replica"] = preserved_replica
            report["failure"] = {"code": code, "message": message}
            report["analysis_identity_sha256"] = analysis_identity_sha256(report)
            success = False
    _validate_report_schema(report)

    report_temporary = output_path.with_name(f"{output_path.name}.tmp-{transaction}")
    report_temporary.write_bytes(_json_bytes(report))
    artifact_manifest_path = output_path.parent / f"{output_path.stem}.artifacts.json"
    artifact_records: dict[str, dict[str, Any]] = {
        "analysis_report": {
            "path": output_path.name,
            "bytes": report_temporary.stat().st_size,
            "sha256": _sha256(report_temporary),
            "semantic_role": "md_analysis_report",
        }
    }
    if success:
        for name, record in report.get("derived_artifacts", {}).items():
            artifact_records[name] = {**record, "semantic_role": f"md_analysis_{name}"}
    artifact_manifest = {
        "schema": "bms.md.analysis-artifacts.v1",
        "status": report["status"],
        "job_id": report.get("job_id"),
        "replica": report.get("replica"),
        "input_manifest_sha256": report["inputs"]["manifest_sha256"],
        "analysis_identity_sha256": report["analysis_identity_sha256"],
        "artifacts": artifact_records,
    }
    artifact_manifest_temporary = artifact_manifest_path.with_name(
        f"{artifact_manifest_path.name}.tmp-{transaction}"
    )
    artifact_manifest_temporary.write_bytes(_json_bytes(artifact_manifest))
    staged = [
        *staged_tables,
        (report_temporary, output_path),
        (artifact_manifest_temporary, artifact_manifest_path),
    ]
    _publish_staged_generation(staged, commit_marker=artifact_manifest_path)
    return output_path, success
