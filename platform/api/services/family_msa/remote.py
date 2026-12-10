"""Remote Nextflow staging and controller-side ingestion for Family MSA jobs."""
from __future__ import annotations

import hashlib
import json
import logging
import tempfile
import uuid
from pathlib import Path
from typing import Any

from bms_alignment import AlignmentRequest
from bms_alignment.engines import compile_engine, map_tree
from bms_alignment.models import MafftSettings
from bms_alignment.native import compile_mafft, prepare_mafft_inputs
from bms_alignment.observations import observe_alignment, validate_alignment_output
from sqlalchemy import delete

logger = logging.getLogger(__name__)

FAMILY_MSA_MODELS = frozenset({"family_msa_protein", "family_msa_nucleic"})
REQUEST_SUBDIR = ".family_msa_request"
OUTPUT_SUBDIR = "family_msa"


def family_msa_result_contract(model_id: str) -> dict[str, Any]:
    return {
        "schema": "bms.family-msa.remote-result-contract.v1",
        "model_id": str(model_id),
        "mode": "family_msa",
        "output_subdir": OUTPUT_SUBDIR,
        "required_files": ["engine-result.json", "engine.log"],
    }


def build_remote_family_msa_inputs(payload: dict[str, Any]) -> tuple[dict[str, bytes], dict[str, Any]]:
    """Compile a Family MSA request into portable relative files for Nextflow/remote execution.

    Returns ``(relative_files_bytes, plan_dict)`` without touching ``output_dir`` so
    preview compilation remains pure and side-effect-free.
    """
    if payload.get("managed_operation"):
        raise ValueError("Managed family alignment operations run locally on Project resources")
    from services.storage_blobs import hydrate_if_blob_ref
    request = AlignmentRequest.model_validate(
        {key: (hydrate_if_blob_ref(payload[key]) if key == "roster" else payload[key])
         for key in ("roster", "settings") if key in payload}
    )
    settings = request.settings
    files: dict[str, bytes] = {}
    focus_report: dict[str, Any] | None = None
    tree_mapping: dict[str, Any] | None = None
    twilight_mafft_guide: dict[str, Any] | None = None
    ensemble = False

    if settings.engine == "mafft":
        with tempfile.TemporaryDirectory(prefix="bms-family-msa-stage-") as tmp:
            work = Path(tmp)
            _, _, focus_report = prepare_mafft_inputs(request, work)
            for item in sorted(work.iterdir()):
                if item.is_file():
                    files[item.name] = item.read_bytes()
        argv = compile_mafft(request, "mafft", "input.fasta")
        stdout_to_alignment = True
    else:
        ids = [f"bmsrow{i:08d}" for i in range(1, len(request.roster.rows) + 1)]
        row_map = dict(zip(ids, [row.row_id for row in request.roster.rows]))
        files["row-map.json"] = (json.dumps(row_map, indent=2) + "\n").encode("utf-8")
        files["input.fasta"] = "".join(
            f">{ident}\n{row.sequence}\n" for ident, row in zip(ids, request.roster.rows)
        ).encode("utf-8")
        if settings.engine == "muscle" and settings.hmmin is not None:
            files["hmmin.txt"] = settings.hmmin.encode("utf-8")
        tree_name: str | None = None
        if settings.engine == "famsa" and settings.guide_tree_newick is not None:
            raw = settings.guide_tree_newick
            files["guide.original.nwk"] = raw.encode("utf-8")
            reverse = {v: k for k, v in row_map.items()}
            mapping = {ident: ident for ident in ids}
            mapping.update({leaf: reverse.get(row_id, row_id) for leaf, row_id in settings.leaf_mapping.items()})
            mapped, tree_mapping = map_tree(raw, mapping, ids)
            tree_name = "guide.submitted.nwk"
            files[tree_name] = mapped.encode("utf-8")
        if settings.engine == "twilight":
            if settings.matrix is not None:
                files["matrix.txt"] = settings.matrix.encode("utf-8")
            tree_name = "guide.submitted.nwk"
            if settings.guide_source == "mafft":
                prep_roster = request.roster.model_copy(deep=True)
                for row, ident in zip(prep_roster.rows, ids):
                    row.row_id = ident
                prep_request = AlignmentRequest(
                    roster=prep_roster,
                    settings=MafftSettings(engine="mafft", threads=settings.threads, treeout=True),
                )
                twilight_mafft_guide = {
                    "argv": compile_mafft(prep_request, "mafft", "input.fasta"),
                    "synthetic_ids": ids,
                }
            else:
                raw = settings.guide_tree or ""
                reverse = {v: k for k, v in row_map.items()}
                mapping = {ident: ident for ident in ids}
                mapping.update({leaf: reverse.get(row_id, row_id) for leaf, row_id in settings.leaf_mapping.items()})
                mapped, tree_mapping = map_tree(raw, mapping, ids)
                files["guide.original.nwk"] = raw.encode("utf-8")
                files[tree_name] = mapped.encode("utf-8")
        ensemble = settings.engine == "muscle" and (
            settings.ensemble != "none" or settings.permutation == "all"
        )
        output_name = "ensemble.@.fasta" if ensemble else "alignment.fasta"
        argv = compile_engine(request, settings.engine, "input.fasta", output_name, tree_name)
        stdout_to_alignment = False

    files["request.json"] = (request.model_dump_json() + "\n").encode("utf-8")
    plan = {
        "schema": "bms.family-msa.remote-plan.v1",
        "engine": settings.engine,
        "argv": argv,
        "stdout_to_alignment": stdout_to_alignment,
        "ensemble": ensemble,
        "focus_mapping": focus_report,
        "tree_mapping": tree_mapping,
        "twilight_mafft_guide": twilight_mafft_guide,
    }
    files["plan.json"] = (json.dumps(plan, indent=2, sort_keys=True) + "\n").encode("utf-8")
    return files, plan


def _file_sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


async def ingest_remote_family_msa_results(session: Any, job: Any, local_output: Path) -> dict[str, Any]:
    """Verify pulled Family MSA outputs and publish canonical JobArtifact rows + manifest."""
    from database import JobArtifact
    from services.family_msa.result_manifest import write_result_manifest

    output_root = Path(local_output).resolve()
    work = output_root / OUTPUT_SUBDIR
    if not work.is_dir():
        raise ValueError("Remote family alignment outputs directory is missing")
    engine_result_path = work / "engine-result.json"
    if engine_result_path.is_symlink() or not engine_result_path.is_file():
        raise ValueError("Remote family alignment engine-result.json is missing")
    engine_result = json.loads(engine_result_path.read_text(encoding="utf-8"))

    from services.storage_blobs import hydrate_if_blob_ref
    payload = {
        k: (hydrate_if_blob_ref(v) if k in {"roster", "_family_msa_requested"} else v)
        for k, v in dict(job.params or {}).items()
    }
    request = AlignmentRequest.model_validate(
        {key: payload[key] for key in ("roster", "settings") if key in payload}
    )
    settings = request.settings
    plan_path = work / "plan.json"
    plan = json.loads(plan_path.read_text(encoding="utf-8")) if plan_path.is_file() else {}
    row_map_path = work / "row-map.json"
    row_map = json.loads(row_map_path.read_text(encoding="utf-8")) if row_map_path.is_file() else None

    native_roster = request.roster.model_copy(deep=True)
    if isinstance(row_map, dict) and row_map:
        by_source = {value: key for key, value in row_map.items()}
        for row in native_roster.rows:
            if row.row_id in by_source:
                row.row_id = by_source[row.row_id]

    observations: Any = None
    output_integrity: dict[str, Any] | None = None
    if settings.engine == "mafft":
        observations = observe_alignment(
            work / "alignment.fasta",
            native_roster,
            allow_reverse_complement=settings.direction is not None,
        )
        output_integrity = validate_alignment_output(request, observations)
    else:
        ensemble = bool(plan.get("ensemble"))
        aligned_files = (
            sorted(work.glob("ensemble.*.fasta"))
            if ensemble
            else ([work / "alignment.fasta"] if (work / "alignment.fasta").is_file() else [])
        )
        obs_list: list[dict[str, Any]] = []
        for aligned in aligned_files:
            details = observe_alignment(aligned, native_roster)
            if "output_headers" in details:
                details["native_order"] = details["output_headers"]
            if "observation_error" in details:
                details["parse_error"] = details["observation_error"]
            obs_list.append({"artifact": aligned.name, **details})
        observations = obs_list
        output_integrity = validate_alignment_output(request, obs_list)

    returncode = int(engine_result.get("returncode", 0) or 0)
    error = engine_result.get("error") or (f"{settings.engine} exited with status {returncode}" if returncode else None)
    receipt_payload: dict[str, Any] = {
        "requested": payload.get("_family_msa_requested", payload),
        "argv": engine_result.get("argv") or plan.get("argv") or [],
        "returncode": returncode,
        "effective_settings": settings.model_dump(mode="json"),
        "runtime": {
            "kind": "remote_image",
            "image": "msa_engines.sif",
            "execution_target_id": job.execution_target_id,
            "remote_attempt_id": job.remote_attempt_id,
        },
        "error": error,
        "observations": observations,
        "output_integrity": output_integrity,
    }
    if plan.get("focus_mapping") is not None:
        receipt_payload["focus_mapping"] = plan["focus_mapping"]
    if engine_result.get("tree_mapping") is not None:
        receipt_payload["tree_mapping"] = engine_result["tree_mapping"]
    if engine_result.get("preparation") is not None:
        receipt_payload["preparation"] = engine_result["preparation"]

    receipt_path = work / "receipt.json"
    receipt_path.write_text(json.dumps(receipt_payload, indent=2) + "\n", encoding="utf-8")

    files: list[tuple[Path, str, str]] = [
        (work / "input.fasta", "input", "text/x-fasta"),
        (work / "engine.log", "engine_log", "text/plain"),
        (receipt_path, "receipt", "application/json"),
    ]
    if settings.engine == "mafft":
        files.extend([
            (work / "alignment.fasta", "alignment", "text/x-fasta"),
            (work / "input.fasta.tree", "guide_tree", "text/plain"),
        ])
        registered = {p for p, _, _ in files}
        for path in sorted(work.iterdir()):
            if path.is_file() and path not in registered and path.name != "result-manifest.json":
                role = "row_map" if path.name == "row-map.json" else "native_artifact"
                media = "application/json" if path.suffix == ".json" else "text/plain"
                files.append((path, role, media))
    else:
        files.extend([
            (work / "request.json", "native_request", "application/json"),
            (engine_result_path, "native_receipt", "application/json"),
        ])
        registered = {p for p, _, _ in files}
        for path in sorted(work.rglob("*")):
            if not path.is_file() or path in registered or path.name == "result-manifest.json":
                continue
            name = path.name
            rel_parts = path.relative_to(work).parts
            role = (
                "guide_preparation"
                if "guide-preparation" in rel_parts and not name.endswith((".nwk", ".tree"))
                else "alignment"
                if name == "alignment.fasta" or (name.startswith("ensemble.") and name.endswith(".fasta"))
                else "guide_tree"
                if name.endswith((".nwk", ".tree"))
                else "row_map"
                if name == "row-map.json"
                else "native_receipt"
                if name == "receipt.json"
                else "engine_log"
                if name == "engine.log"
                else "native_artifact"
            )
            media = (
                "text/x-fasta"
                if name.endswith(".fasta")
                else "application/json"
                if name.endswith(".json")
                else "text/plain"
            )
            files.append((path, role, media))

    attempt = job.retry_count or 0
    run_identity = job.nextflow_run_id or job.remote_attempt_id or f"remote:{job.id}:{attempt}"
    await session.execute(
        delete(JobArtifact).where(
            JobArtifact.owner_job_id == str(job.id),
            JobArtifact.attempt == attempt,
        )
    )
    artifacts = []
    for path, role, media_type in files:
        if path.is_file() and not path.is_symlink():
            artifact = JobArtifact(
                id=str(uuid.uuid4()),
                owner_job_id=str(job.id),
                attempt=attempt,
                logical_path=str(path.relative_to(output_root)),
                storage_path=str(path),
                sha256=_file_sha256(path),
                bytes=path.stat().st_size,
                media_type=media_type,
                provenance={"role": role, "run_identity": run_identity},
            )
            artifacts.append(artifact)
            session.add(artifact)
    manifest_path, manifest_data = write_result_manifest(
        work,
        job_id=str(job.id),
        attempt=attempt,
        run_identity=run_identity,
        artifacts=artifacts,
        status="failed" if error else "completed",
    )
    session.add(
        JobArtifact(
            id=str(uuid.uuid4()),
            owner_job_id=str(job.id),
            attempt=attempt,
            logical_path=str(manifest_path.relative_to(output_root)),
            storage_path=str(manifest_path),
            sha256=hashlib.sha256(manifest_data).hexdigest(),
            bytes=len(manifest_data),
            media_type="application/json",
            provenance={"role": "result_manifest", "run_identity": run_identity},
        )
    )
    return {"returncode": returncode, "error": error, "artifact_count": len(artifacts)}
