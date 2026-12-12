"""Behavioral tests for Wave 3 Lane 2D: R2.21 (D4, D9) and R2.03 (MD prep/prod & CM provenance)."""
from __future__ import annotations

import copy
import hashlib
import json
import shutil
import uuid
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from fastapi import Request
from fastapi.testclient import TestClient
from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine
from sqlalchemy.orm import sessionmaker

import main
import paths as bms_paths
from database import (
    Base,
    ConformationalMappingRequest,
    ConformationalMappingSource,
    Design,
    Job,
    JobArtifact,
    MdAttemptSegment,
    MdReplicaRun,
    MdRun,
    get_session,
)
from md_test_helpers import ONE_AKI_FIXTURE, _native_files, _native_intent
from routers import conformational_mapping as cm_router
from routers.job_results import _scientific_family_ids
from schemas import CandidateRef
from services import job_result_roots
from services.conformational_mapping import submission as cm_submission
from services.conformational_mapping.contracts import canonical_sha256
from services.md import native_launch, read_model as md_read_model, results as md_results, starting_structures
from scripts.bms_md.contract import write_atom_order_manifest


MULTIMODEL_CIF = """data_binder_multi
#
loop_
_atom_site.group_PDB
_atom_site.id
_atom_site.type_symbol
_atom_site.label_atom_id
_atom_site.label_alt_id
_atom_site.label_comp_id
_atom_site.label_asym_id
_atom_site.label_entity_id
_atom_site.label_seq_id
_atom_site.pdbx_PDB_ins_code
_atom_site.Cartn_x
_atom_site.Cartn_y
_atom_site.Cartn_z
_atom_site.occupancy
_atom_site.B_iso_or_equiv
_atom_site.auth_seq_id
_atom_site.auth_comp_id
_atom_site.auth_asym_id
_atom_site.auth_atom_id
_atom_site.pdbx_PDB_model_num
ATOM 1 N N . ALA A 1 1 ? 0.000 0.000 0.000 1.00 20.00 1 ALA A N 1
ATOM 2 C CA . ALA A 1 1 ? 1.458 0.000 0.000 1.00 20.00 1 ALA A CA 1
ATOM 3 C C . ALA A 1 1 ? 2.009 1.420 0.000 1.00 20.00 1 ALA A C 1
ATOM 4 O O . ALA A 1 1 ? 1.251 2.390 0.000 1.00 20.00 1 ALA A O 1
ATOM 5 N N . GLY A 1 1 ? 10.000 10.000 10.000 1.00 25.00 1 GLY A N 2
ATOM 6 C CA . GLY A 1 1 ? 11.458 10.000 10.000 1.00 25.00 1 GLY A CA 2
ATOM 7 C C . GLY A 1 1 ? 12.009 11.420 10.000 1.00 25.00 1 GLY A C 2
ATOM 8 O O . GLY A 1 1 ? 11.251 12.390 10.000 1.00 25.00 1 GLY A O 2
#
"""

SINGLE_MODEL_PDB = """ATOM      1  N   ALA A   1       0.000   0.000   0.000  1.00 20.00           N
ATOM      2  CA  ALA A   1       1.458   0.000   0.000  1.00 20.00           C
ATOM      3  C   ALA A   1       2.009   1.420   0.000  1.00 20.00           C
ATOM      4  O   ALA A   1       1.251   2.390   0.000  1.00 20.00           O
END
"""

SHIFTED_POST_PREP_PDB = """ATOM      1  N   ALA A   1       0.000   0.000   0.000  1.00 20.00           N
ATOM      2  CA  ALA A   1       1.458   0.000   0.000  1.00 20.00           C
ATOM      3  C   ALA A   1       2.009   1.420   0.000  1.00 20.00           C
ATOM      4  O   ALA A   1       4.251   5.390   3.500  1.00 20.00           O
END
"""


def _http_request(path: str = "/api/conformational-mapping/sources/from-structure") -> Request:
    return Request({
        "type": "http",
        "method": "POST",
        "scheme": "http",
        "path": path,
        "query_string": b"",
        "headers": [],
        "client": ("127.0.0.1", 42000),
        "server": ("127.0.0.1", 8000),
    })


async def _make_session_factory(tmp_path: Path):
    db_path = tmp_path / "lane2d_test.db"
    engine = create_async_engine(f"sqlite+aiosqlite:///{db_path}")
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    factory = sessionmaker(engine, class_=AsyncSession, expire_on_commit=False)
    return engine, factory


# ---------------------------------------------------------------------------
# Defect D4 / C2.21: MD durable lineage for native_document & cm_candidate
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_d4_native_document_md_launch_populates_durable_lineage_and_joins_family(tmp_path: Path) -> None:
    engine, factory = await _make_session_factory(tmp_path)
    try:
        root_id = str(uuid.uuid4())
        producer_id = str(uuid.uuid4())
        md_id = str(uuid.uuid4())

        async with factory() as session:
            session.add(Job(
                id=root_id, name="RFD4 Root", status="completed", model_id="rfdiffusion", mode="design",
                params={}, lineage_root_job_id=root_id, stage_family="design", stage_mode="de_novo",
            ))
            session.add(Job(
                id=producer_id, name="BoltzGen Eval", status="completed", model_id="boltzgen", mode="design",
                params={}, parent_job_id=root_id, lineage_root_job_id=root_id,
                stage_family="design", stage_mode="binder",
            ))
            await session.commit()

        # Native-document candidate has producer_job_id set and design_id=None.
        source_ref = starting_structures.StartingStructureSourceRef(
            kind="candidate",
            id=producer_id,
            candidate_ref=CandidateRef(
                kind="native_document",
                job_id=producer_id,
                artifact_id="art-model-2",
                model=2,
            ),
        )
        resolved = starting_structures.ResolvedStartingStructure(
            source_ref=source_ref,
            path=ONE_AKI_FIXTURE,
            label="BoltzGen native model 2",
            producer_job_id=producer_id,
            design_id=None,
            source_provenance={
                "source_job_id": producer_id,
                "lineage_root_job_id": root_id,
                "source_stage_family": "design",
                "source_stage_mode": "binder",
                "selection_source_type": "structure",
                "model_number": 2,
            },
        )
        lineage = starting_structures.md_lineage_params(resolved, resolved.source_provenance)
        assert lineage["lineage_root_job_id"] == root_id
        assert lineage["selection_source_job_id"] == producer_id
        assert lineage["source_stage_job_id"] == producer_id
        assert lineage["selection_source_type"] == "structure"
        assert lineage["source_stage_family"] == "design"
        assert lineage["source_stage_mode"] == "binder"
        assert lineage["source_selection_count"] == 1
        assert "source_design_id" not in lineage

        # Verify _native_md_job_request populates durable lineage even when design_id is None.
        native_root = _native_files(tmp_path / "native_sys")
        intent = _native_intent(native_root)
        native_req = SimpleNamespace(intent=native_launch.MdNativeLaunchIntent.model_validate(intent))
        preview = SimpleNamespace(
            source=SimpleNamespace(sha256="a" * 64),
            input_identity={"schema": "bms.md.native-input.v1"},
            effective_request={"schema": "bms.md.job.v3", "engine": "gromacs"},
        )
        job_create = native_launch._native_md_job_request(native_req, preview, resolved)
        assert job_create.params["lineage_root_job_id"] == root_id
        assert job_create.params["selection_source_job_id"] == producer_id
        assert job_create.params["source_stage_job_id"] == producer_id
        assert job_create.params["selection_source_type"] == "structure"
        assert job_create.params["source_selection_count"] == 1

        # Persisting MD job with those durable lineage fields joins _scientific_family_ids.
        async with factory() as session:
            session.add(Job(
                id=md_id, name="MD from native_document", status="queued",
                model_id="molecular_dynamics", mode="simulate",
                params=job_create.params,
                lineage_root_job_id=job_create.params["lineage_root_job_id"],
                selection_source_job_id=job_create.params["selection_source_job_id"],
                source_stage_job_id=job_create.params["source_stage_job_id"],
                selection_source_type=job_create.params["selection_source_type"],
                source_stage_family=job_create.params["source_stage_family"],
                source_stage_mode=job_create.params["source_stage_mode"],
                source_selection_count=job_create.params["source_selection_count"],
            ))
            await session.commit()

            family_ids = set((await session.execute(_scientific_family_ids(root_id))).scalars().all())
            assert root_id in family_ids
            assert producer_id in family_ids
            assert md_id in family_ids
    finally:
        await engine.dispose()


@pytest.mark.asyncio
async def test_d4_cm_candidate_resolution_carries_lineage_root_and_structure_type(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    engine, factory = await _make_session_factory(tmp_path)
    try:
        req_id = str(uuid.uuid4())
        root_id = str(uuid.uuid4())
        cand_id = "cm_cand_lineage_001"
        job_dir = tmp_path / f"cm_{req_id}"
        cand_dir = job_dir / "candidates"
        cand_dir.mkdir(parents=True)
        struct_file = cand_dir / f"{cand_id}.cif"
        struct_file.write_text(MULTIMODEL_CIF, encoding="utf-8")
        sha = hashlib.sha256(struct_file.read_bytes()).hexdigest()
        rel = struct_file.relative_to(job_dir).as_posix()
        native_manifest = {
            "schema_name": "cm_native_artifacts",
            "schema_version": 1,
            "request_id": req_id,
            "backend": "bioemu2_ensemble",
            "files": [{
                "candidate_id": cand_id,
                "semantic_role": "authoritative_cif",
                "relative_path": rel,
                "path": rel,
                "sha256": sha,
                "bytes": struct_file.stat().st_size,
                "related_paths": [],
            }],
        }
        ensemble_manifest = {
            "schema_name": "cm_ensemble",
            "schema_version": 1,
            "request_id": req_id,
            "backend": "bioemu2_ensemble",
            "native_manifest_path": "cm_native_artifacts_v1.json",
            "native_manifest_sha256": canonical_sha256(native_manifest),
            "candidates": [{
                "candidate_id": cand_id,
                "backend_coordinates": {"target_id": "target_1", "seed": 42, "sample_index": 0},
                "authoritative_structure_path": rel,
                "authoritative_structure_sha256": sha,
                "sidecar_paths": [],
            }],
        }
        (job_dir / "cm_native_artifacts_v1.json").write_text(json.dumps(native_manifest), encoding="utf-8")
        (job_dir / "cm_ensemble_v1.json").write_text(json.dumps(ensemble_manifest), encoding="utf-8")
        async with factory() as session:
            session.add(Job(
                id=req_id, name="BioEmu2 Rollout", status="completed",
                model_id="conformational_mapping", mode="map", params={},
                output_dir=str(job_dir),
                lineage_root_job_id=root_id, stage_family="conformational_mapping",
                stage_mode="bioemu2_ensemble",
            ))
            session.add(ConformationalMappingRequest(
                request_id=req_id, job_id=req_id, principal_id="personal-local-user",
                backend="bioemu2_ensemble", status="completed",
                result_contract_id="conformational_mapping_bioemu2_v1",
                request_sha256="1" * 64, coordinate_plan_sha256="2" * 64,
                resume_key="0" * 64,
                request_json={}, coordinate_plan_json={"expected_cardinality": 1},
                progress_json={},
            ))
            await session.commit()

            monkeypatch.setattr(starting_structures, "_require_allowed_source_path", lambda p, **_: p)
            ref = starting_structures.StartingStructureSourceRef(kind="cm_candidate", id=req_id, cm_candidate_id=cand_id)
            resolved = await starting_structures._resolve_cm_candidate(ref, session)
            assert resolved.producer_job_id == req_id
            assert resolved.design_id is None
            assert resolved.source_provenance["lineage_root_job_id"] == root_id
            assert resolved.source_provenance["selection_source_type"] == "structure"
            lineage = starting_structures.md_lineage_params(resolved, resolved.source_provenance)
            assert lineage["lineage_root_job_id"] == root_id
            assert lineage["selection_source_job_id"] == req_id
            assert lineage["selection_source_type"] == "structure"
    finally:
        await engine.dispose()


# ---------------------------------------------------------------------------
# Defect D9 / C2.21: CM BMS-artifact intake & durable CM Job lineage
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_d9_register_structure_source_multimodel_idempotent_validation_and_durability(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    engine, factory = await _make_session_factory(tmp_path)
    results_root = tmp_path / "bms_results"
    results_root.mkdir(parents=True)
    storage_dir = tmp_path / "cm_storage"
    storage_dir.mkdir(parents=True)
    producer_out = results_root / "producer_job_out"
    producer_out.mkdir(parents=True)
    cif_path = producer_out / "pred_multi.cif"
    cif_path.write_text(MULTIMODEL_CIF, encoding="utf-8")
    cif_bytes = cif_path.read_bytes()
    cif_sha = hashlib.sha256(cif_bytes).hexdigest()

    monkeypatch.setenv("BMS_CM_AUTHORIZATION_ENABLED", "0")
    monkeypatch.setattr(cm_submission, "get_data_root", lambda: storage_dir)
    monkeypatch.setattr(cm_router, "get_data_root", lambda: storage_dir)
    monkeypatch.setattr(bms_paths, "get_data_root", lambda: tmp_path)
    monkeypatch.setattr(bms_paths, "get_results_dir", lambda: results_root)
    monkeypatch.setattr(job_result_roots, "get_results_dir", lambda: results_root)
    monkeypatch.setattr(bms_paths, "resolve_runtime_data_path", lambda p: Path(p))

    root_id = str(uuid.uuid4())
    producer_id = str(uuid.uuid4())
    artifact_id = str(uuid.uuid4())

    async def _override_db():
        async with factory() as session:
            yield session

    main.app.dependency_overrides[get_session] = _override_db
    try:
        async with factory() as session:
            session.add(Job(
                id=root_id, name="Campaign Root", status="completed", model_id="boltzgen", mode="design",
                params={}, lineage_root_job_id=root_id, stage_family="design", stage_mode="binder",
                output_dir=str(producer_out),
            ))
            session.add(Job(
                id=producer_id, name="BoltzGen Multi-Model", status="completed",
                model_id="boltzgen", mode="design", params={},
                output_dir=str(producer_out),
                parent_job_id=root_id, lineage_root_job_id=root_id,
                stage_family="design", stage_mode="binder",
                provenance={
                    "boltzgen_generation_publication": {
                        "attempt": 0,
                        "remote_attempt_id": None,
                        "root": str(producer_out),
                        "campaign_root": ".",
                        "files": {
                            "pred_multi.cif": {"sha256": cif_sha, "bytes": len(cif_bytes)},
                        },
                    }
                },
            ))
            session.add(JobArtifact(
                id=artifact_id, owner_job_id=producer_id, attempt=0,
                logical_path="boltzgen/native/pred_multi.cif", storage_path=str(cif_path),
                sha256=cif_sha, bytes=len(cif_bytes), media_type="chemical/x-mmcif",
                provenance={
                    "native_document": {
                        "path": "pred_multi.cif",
                        "sha256": cif_sha,
                        "producer_model_id": "boltzgen",
                    }
                },
            ))
            await session.commit()

        client = TestClient(main.app)
        payload_m2 = {
            "source_structure": {
                "kind": "native_document",
                "job_id": producer_id,
                "artifact_id": artifact_id,
                "document": {
                    "artifact_id": artifact_id,
                    "model": 2,
                },
                "model_number": 2,
                "label": "Binder candidate model 2",
            }
        }
        resp1 = client.post("/api/conformational-mapping/sources/from-structure", json=payload_m2)
        assert resp1.status_code == 201, resp1.text
        body1 = resp1.json()
        assert body1["source_kind"] == "structure_artifact"
        assert body1["format"] == "mmcif"
        assert body1["source_job_id"] == producer_id
        assert body1["lineage_root_job_id"] == root_id
        assert body1["source_artifact_id"] == artifact_id
        assert body1["model_number"] == 2
        assert body1["selection_source_type"] == "structure"
        assert body1["authority_receipt"]["authority_kind"] == "bms_structure_source"

        stored_m2 = storage_dir / "conformational_mapping_sources" / body1["source_id"] / "content.cif"
        assert stored_m2.is_file()
        stored_m2_text = stored_m2.read_text(encoding="utf-8")
        assert "GLY" in stored_m2_text
        assert "ALA" not in stored_m2_text
        assert hashlib.sha256(stored_m2.read_bytes()).hexdigest() == body1["sha256"]

        # Idempotent re-registration returns identical source handle and digest.
        resp1_again = client.post("/api/conformational-mapping/sources/from-structure", json=payload_m2)
        assert resp1_again.status_code == 201
        assert resp1_again.json()["source_id"] == body1["source_id"]
        assert resp1_again.json()["sha256"] == body1["sha256"]

        # Model 1 registers a distinct handle with ALA coordinates only.
        payload_m1 = copy.deepcopy(payload_m2)
        payload_m1["source_structure"]["model_number"] = 1
        payload_m1["source_structure"]["document"]["model"] = 1
        resp_m1 = client.post("/api/conformational-mapping/sources/from-structure", json=payload_m1)
        assert resp_m1.status_code == 201
        body_m1 = resp_m1.json()
        assert body_m1["source_id"] != body1["source_id"]
        assert body_m1["sha256"] != body1["sha256"]
        stored_m1 = storage_dir / "conformational_mapping_sources" / body_m1["source_id"] / "content.cif"
        assert "ALA" in stored_m1.read_text(encoding="utf-8")
        assert "GLY" not in stored_m1.read_text(encoding="utf-8")

        # Missing requested model fails cleanly with 422 (no silent fallback to model 1).
        payload_bad_model = copy.deepcopy(payload_m2)
        payload_bad_model["source_structure"]["model_number"] = 99
        payload_bad_model["source_structure"]["document"]["model"] = 99
        resp_bad_model = client.post("/api/conformational-mapping/sources/from-structure", json=payload_bad_model)
        assert resp_bad_model.status_code == 422

        # Sequence-only candidate is rejected cleanly with 422 (no silent substitution).
        resp_seq = client.post(
            "/api/conformational-mapping/sources/from-structure",
            json={"source_structure": {"kind": "sequence", "job_id": producer_id, "sequence": "ACDEFGHIK"}},
        )
        assert resp_seq.status_code == 422

        # Deleting producer output_dir must not break the immutable retained CM source.
        shutil.rmtree(producer_out)
        assert stored_m2.is_file()
        assert hashlib.sha256(stored_m2.read_bytes()).hexdigest() == body1["sha256"]
    finally:
        main.app.dependency_overrides.pop(get_session, None)
        await engine.dispose()


@pytest.mark.asyncio
async def test_d9_pdb_design_converts_to_canonical_mmcif_and_cm_submission_persists_lineage(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    engine, factory = await _make_session_factory(tmp_path)
    results_root = tmp_path / "bms_results"
    results_root.mkdir(parents=True)
    storage_dir = tmp_path / "cm_storage"
    storage_dir.mkdir(parents=True)
    design_out = results_root / "design_out"
    design_out.mkdir(parents=True)
    pdb_path = design_out / "design_0.pdb"
    pdb_path.write_text(SINGLE_MODEL_PDB, encoding="utf-8")

    monkeypatch.setenv("BMS_CM_AUTHORIZATION_ENABLED", "0")
    monkeypatch.setattr(cm_submission, "get_data_root", lambda: storage_dir)
    monkeypatch.setattr(cm_router, "get_data_root", lambda: storage_dir)
    monkeypatch.setattr(cm_router, "get_results_dir", lambda: results_root)
    monkeypatch.setattr(bms_paths, "get_data_root", lambda: tmp_path)
    monkeypatch.setattr(bms_paths, "get_results_dir", lambda: results_root)
    monkeypatch.setattr(job_result_roots, "get_results_dir", lambda: results_root)

    root_id = str(uuid.uuid4())
    producer_id = str(uuid.uuid4())
    design_id = str(uuid.uuid4())

    async with factory() as session:
        session.add(Job(
            id=root_id, name="Binder Campaign Root", status="completed",
            model_id="bindcraft", mode="design", params={},
            lineage_root_job_id=root_id, stage_family="design", stage_mode="binder",
        ))
        session.add(Job(
            id=producer_id, name="Binder Design Run", status="completed",
            model_id="bindcraft", mode="design", params={},
            output_dir=str(design_out),
            parent_job_id=root_id, lineage_root_job_id=root_id,
            stage_family="design", stage_mode="binder",
        ))
        session.add(Design(
            id=design_id, job_id=producer_id, name="design_0",
            pdb_path=str(pdb_path), lineage_root_job_id=root_id,
            stage_family="design", stage_mode="binder",
        ))
        await session.commit()

        req_body = cm_router.RegisterStructureSourceRequest(
            job_id=producer_id,
            design_id=design_id,
            label="Binder design_0",
        )
        registered = await cm_router.register_source_from_structure(req_body, _http_request(), session)
        assert registered["source_kind"] == "structure_artifact"
        assert registered["format"] == "mmcif"
        assert registered["source_job_id"] == producer_id
        assert registered["lineage_root_job_id"] == root_id
        assert registered["selection_source_type"] == "structure"

        cif_file = storage_dir / "conformational_mapping_sources" / registered["source_id"] / "content.cif"
        cif_text = cif_file.read_text(encoding="utf-8")
        assert "_atom_site.group_PDB" in cif_text
        assert "ALA" in cif_text
        assert "1.458" in cif_text

        src_row = await session.get(ConformationalMappingSource, registered["source_id"])
        assert src_row is not None
        lineage = cm_submission.extract_cm_submission_lineage([src_row])
        assert lineage["lineage_root_job_id"] == root_id
        assert lineage["selection_source_job_id"] == producer_id
        assert lineage["source_stage_job_id"] == producer_id
        assert lineage["selection_source_type"] == "structure"
        assert lineage["source_structure"]["job_id"] == producer_id
        assert lineage["source_structure"]["design_id"] == design_id

        # Submit an external_import CM request using this registered source and verify durable Job lineage.
        submit_body = cm_router.SubmitRequest(
            name="CM from binder design_0",
            backend="external_import",
            registered_artifact_ids=[registered["source_id"]],
            ordered_seeds=[0],
            samples_per_seed=1,
            frustratometer_requiredness="disabled",
            feature_policy={"mode": "features_disabled_control_v1", "protein_msa_enabled": False, "templates_enabled": False, "rna_msa_enabled": False},
            runtime_policy={"use_default_params": True},
            analysis_policy=cm_submission._canonical_analysis_policy(),
        )
        monkeypatch.setattr(cm_router, "_runtime_registry", lambda *a, **kw: {"images": {}, "checkpoints": {}})
        monkeypatch.setattr(cm_router, "_build_retry_authority", lambda *a, **kw: {"schema": "test"})
        monkeypatch.setattr(cm_router, "_cm_job_admission", lambda *a, **kw: {})
        receipt, _token = await cm_router.submit_cm_request_internal(
            submit_body, session, principal_id=cm_submission._PERSONAL_WORKFLOW_PRINCIPAL
        )
        cm_job_id = receipt["job_id"]
        cm_job = await session.get(Job, cm_job_id)
        assert cm_job is not None
        assert cm_job.lineage_root_job_id == root_id
        assert cm_job.selection_source_job_id == producer_id
        assert cm_job.source_stage_job_id == producer_id
        assert cm_job.selection_source_type == "structure"
        assert cm_job.provenance["source_structure"]["job_id"] == producer_id
        assert cm_job.provenance["source_structure"]["design_id"] == design_id

        family_ids = set((await session.execute(_scientific_family_ids(root_id))).scalars().all())
        assert cm_job_id in family_ids
    await engine.dispose()


# ---------------------------------------------------------------------------
# R2.03 / C2.03: Preparation vs production, frame-0 retention, timeline checks
# ---------------------------------------------------------------------------


def _record(path: Path, root: Path, **extra: Any) -> dict[str, Any]:
    return {
        "path": path.relative_to(root).as_posix(),
        "bytes": path.stat().st_size,
        "sha256": hashlib.sha256(path.read_bytes()).hexdigest(),
        **extra,
    }


def _build_md_job_fixture(
    tmp_path: Path,
    points: list[dict[str, Any]],
    *,
    start_pdb: str = SINGLE_MODEL_PDB,
    post_prep_pdb: str = SINGLE_MODEL_PDB,
    reference_override: str | None = None,
    time_unit: str | None = "ps",
) -> SimpleNamespace:
    job_id = "md-r203-job"
    start_file = tmp_path / "consumed_start.pdb"
    start_file.write_text(start_pdb, encoding="utf-8")
    start_sha = hashlib.sha256(start_file.read_bytes()).hexdigest()

    replica_root = tmp_path / "replicas" / "replica_0"
    replica_root.mkdir(parents=True)
    topology = replica_root / "final.pdb"
    trajectory = replica_root / "production.xtc"
    topology.write_text(post_prep_pdb, encoding="utf-8")
    trajectory.write_bytes(b"xtc-bytes")
    atom_order = replica_root / "atom-order-manifest.json"
    _, identity = write_atom_order_manifest(topology, atom_order)

    from scripts.bms_md.native_config import replica_seed as derive_replica_seed

    engine_runtime = {"sif_sha256": "9" * 64, "image_name": "gromacs-md-2026.2.sif"}
    job_spec = {
        "schema": "bms.md.job.v3",
        "job_id": job_id,
        "engine": "gromacs",
        "replicas": 1,
        "random_seed": 20260717,
        "engine_runtime": engine_runtime,
        "input": {"structure": str(start_file)},
        "stages": [
            {"name": "minimization", "mdp": {"integrator": "steep"}},
            {"name": "nvt", "mdp": {"integrator": "md"}},
            {"name": "npt", "mdp": {"integrator": "md"}},
            {"name": "production", "mdp": {"integrator": "md"}},
        ],
    }
    manifest = {
        "schema": "bms.md.run.v1",
        "job_schema": "bms.md.job.v3",
        "status": "completed",
        "created_at": "2026-12-12T00:00:00Z",
        "job_id": job_id,
        "replica_index": 0,
        "orchestration_seed": 20260717,
        "replica_seed": derive_replica_seed(20260717, 0),
        "engine": {"name": "gromacs", "version": "2026.2", "platform": "CUDA", "runtime": engine_runtime},
        "config": job_spec,
        "stages": {"minimization": {"status": "completed"}, "nvt": {"status": "completed"}, "npt": {"status": "completed"}, "production": {"status": "completed"}},
        "artifacts": {
            "final_coordinates": _record(topology, replica_root, semantic_role="analysis_topology", atom_order_identity=identity),
            "representative_structure": {
                **_record(topology, replica_root, semantic_role="representative_structure"),
                "source_trajectory_sha256": hashlib.sha256(trajectory.read_bytes()).hexdigest(),
            },
            "trajectory": _record(trajectory, replica_root, semantic_role="analysis_trajectory", atom_order_identity=identity),
            "atom_order_manifest": _record(atom_order, replica_root, semantic_role="atom_order_manifest", atom_order_identity=identity),
        },
    }
    manifest_path = replica_root / "manifest.json"
    manifest_path.write_text(json.dumps(manifest), encoding="utf-8")
    aggregate = {
        "schema": "bms.md.aggregate.v1",
        "status": "completed",
        "job_id": job_id,
        "replicas": [{"replica_index": 0, "manifest": "replicas/replica_0/manifest.json"}],
    }
    (tmp_path / "manifest.json").write_text(json.dumps(aggregate), encoding="utf-8")

    analysis_dir = tmp_path / "analysis"
    analysis_dir.mkdir(parents=True)
    ts_path = analysis_dir / "timeseries.parquet"
    rm_path = analysis_dir / "residue_metrics.parquet"
    ts_path.write_bytes(b"t")
    rm_path.write_bytes(b"r")
    rmsd_report: dict[str, Any] = {
        "schema": "bms.md.analysis.v1",
        "status": "completed",
        "method": "md_backbone_rmsd_v1",
        "created_at": "2026-12-12T00:00:00Z",
        "job_id": job_id,
        "replica": 0,
        "inputs": {
            "manifest_sha256": hashlib.sha256(manifest_path.read_bytes()).hexdigest(),
            "topology_sha256": manifest["artifacts"]["final_coordinates"]["sha256"],
            "trajectory_sha256": manifest["artifacts"]["trajectory"]["sha256"],
            "atom_order_manifest_sha256": manifest["artifacts"]["atom_order_manifest"]["sha256"],
            "atom_order_identity": identity,
        },
        "tool": {
            "name": "MDAnalysis",
            "version": "2.9.0",
            "implementation_sha256": md_results.expected_analysis_implementation_sha256(),
            "runtime_sif_sha256": "a" * 64,
        },
        "selection": "protein and backbone",
        "reference": reference_override or "first_admitted_frame",
        "policy": {
            "pbc": "nojump_then_center_protein",
            "alignment": "mass_weighted_backbone_fit",
            "exclusions": "non_protein_and_non_backbone",
            "requested_stride": 1,
            "effective_stride": 1,
            "max_points": len(points),
        },
        "policy_sha256": "3" * 64,
        "frame_admission": {
            "source_frame_count": len(points),
            "admitted_frame_count": len(points),
            "first_source_frame": 0,
            "last_source_frame": max(0, len(points) - 1),
            "first_time_ps": float(points[0]["time_ps"]) if points else 0.0,
            "last_time_ps": float(points[-1]["time_ps"]) if points else 0.0,
        },
        "units": {"time": time_unit or "ps", "rmsd": "angstrom"},
        "points": points,
        "residue_metrics": [],
        "summary": {
            "count": len(points),
            "frame_count": len(points),
            "mean": sum(float(p["rmsd_angstrom"]) for p in points) / max(len(points), 1),
            "min": min((float(p["rmsd_angstrom"]) for p in points), default=0.0),
            "max": max((float(p["rmsd_angstrom"]) for p in points), default=0.0),
            "final": float(points[-1]["rmsd_angstrom"]) if points else 0.0,
            "std": 0.0,
        },
        "block_statistics": [],
        "evidence": {
            "status": "insufficient_evidence",
            "reason": "one replica",
            "statistical_unit": "replica",
            "frames_are_independent_replicates": False,
        },
        "observables": {
            "backbone_rmsd": "completed",
            "backbone_rmsf": "completed",
            "radius_of_gyration": "completed",
            "sasa": "unavailable_validated_backend",
        },
        "specialized_analyzers": [],
        "derived_artifacts": {
            "timeseries": _record(ts_path, analysis_dir),
            "residue_metrics": _record(rm_path, analysis_dir),
        },
    }
    if time_unit is not None:
        rmsd_report["time_unit"] = time_unit
    scientific = {k: v for k, v in rmsd_report.items() if k not in {"created_at", "analysis_identity_sha256"}}
    rmsd_report["analysis_identity_sha256"] = hashlib.sha256(
        json.dumps(scientific, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode("utf-8")
    ).hexdigest()
    report_path = analysis_dir / "md_analysis_replica_0.json"
    report_path.write_text(json.dumps(rmsd_report), encoding="utf-8")
    sidecar = {
        "schema": "bms.md.analysis-artifacts.v1",
        "status": "completed",
        "job_id": job_id,
        "replica": 0,
        "input_manifest_sha256": rmsd_report["inputs"]["manifest_sha256"],
        "analysis_identity_sha256": rmsd_report["analysis_identity_sha256"],
        "artifacts": {
            "analysis_report": _record(report_path, analysis_dir, semantic_role="md_analysis_report"),
            "timeseries": {**rmsd_report["derived_artifacts"]["timeseries"], "semantic_role": "md_analysis_timeseries"},
            "residue_metrics": {**rmsd_report["derived_artifacts"]["residue_metrics"], "semantic_role": "md_analysis_residue_metrics"},
        },
    }
    (analysis_dir / "md_analysis_replica_0.artifacts.json").write_text(json.dumps(sidecar), encoding="utf-8")

    return SimpleNamespace(
        id=job_id,
        model_id="molecular_dynamics",
        output_dir=str(tmp_path),
        child_output_dir=None,
        status="completed",
        provenance=None,
        params={
            "md_job_spec": job_spec,
            "md_source_provenance": {
                "source_job_id": "parent-pred-job",
                "source_artifact_id": "art-model-2",
                "original_sha256": "f" * 64,
                "source_sha256": start_sha,
                "model_number": 2,
                "lineage_root_job_id": "campaign-root-1",
                "source_ref": {"kind": "candidate", "job_id": "parent-pred-job"},
            },
            "intent": {"name": "Binder MD Model 2"},
        },
    )


def test_c203_shifted_start_stationary_production_separates_prep_displacement_from_drift(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("BMS_MD_RESULT_ROOT", str(tmp_path))
    # Preparation shifted the structure by 2.5 A from intended parent reference,
    # then production remained strictly stationary around the post-prep start.
    points = [
        {
            "replica": 0,
            "source_frame": idx,
            "time_ps": float(idx * 10),
            "rmsd_angstrom": 0.0,
            "rmsd_to_actual_start_angstrom": 0.0,
            "rmsd_to_intended_reference_angstrom": 2.5,
            "radius_of_gyration_angstrom": 12.0,
        }
        for idx in range(11)
    ]
    job = _build_md_job_fixture(tmp_path, points)
    report = md_results.analysis_report(job)
    summary_payload = md_results.summary(job)

    for container in (report, summary_payload):
        pvp = container["preparation_vs_production"]
        assert pvp["schema"] == "bms.md.preparation-vs-production.v1"
        assert pvp["frame_zero_retained_in_population"] is True
        assert pvp["intended_reference"]["source_job_id"] == "parent-pred-job"
        assert pvp["intended_reference"]["source_artifact_id"] == "art-model-2"
        assert pvp["intended_reference"]["model_number"] == 2
        assert pvp["intended_reference"]["original_sha256"] == "f" * 64
        assert pvp["consumed_starting_structure"]["differs_from_original_document"] is True
        assert [s["name"] for s in pvp["protocol_stages"]["preparation_stages"]] == ["minimization", "nvt", "npt"]
        assert [s["name"] for s in pvp["protocol_stages"]["production_stages"]] == ["production"]

    rep = report["preparation_vs_production"]["replicas"][0]
    assert rep["timeline"]["frame_zero_retained"] is True
    assert rep["timeline"]["population_frame_count"] == 11
    assert rep["post_preparation_frame"]["time"] == pytest.approx(0.0)
    assert rep["preparation_displacement"]["value_angstrom"] == pytest.approx(2.5)
    assert rep["displacement_to_actual_start"]["mean_angstrom"] == pytest.approx(0.0)
    assert rep["displacement_to_intended_reference"]["mean_angstrom"] == pytest.approx(2.5)
    assert rep["displacement_to_actual_start"]["fit_selection"] == rep["displacement_to_intended_reference"]["fit_selection"]
    assert rep["displacement_to_actual_start"]["measure_selection"] == rep["displacement_to_intended_reference"]["measure_selection"]
    assert rep["production_drift"]["stationary"] is True
    assert rep["production_drift"]["slope_angstrom_per_time_unit"] == pytest.approx(0.0)
    assert rep["production_drift"]["net_change_angstrom"] == pytest.approx(0.0)
    # Trajectory points still retain frame 0.
    assert len(report["reports"][0]["points"]) == 11
    assert report["reports"][0]["points"][0]["time_ps"] == pytest.approx(0.0)


def test_c203_on_disk_preparation_displacement_computes_kabsch_backbone_rmsd(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("BMS_MD_RESULT_ROOT", str(tmp_path))
    points = [
        {"replica": 0, "source_frame": idx, "time_ps": float(idx * 10), "rmsd_angstrom": 0.0, "radius_of_gyration_angstrom": 12.0}
        for idx in range(5)
    ]
    job = _build_md_job_fixture(
        tmp_path,
        points,
        start_pdb=SINGLE_MODEL_PDB,
        post_prep_pdb=SHIFTED_POST_PREP_PDB,
    )
    report = md_results.analysis_report(job)
    prep_disp = report["preparation_vs_production"]["replicas"][0]["preparation_displacement"]
    assert prep_disp["status"] == "measured"
    assert prep_disp["value_angstrom"] is not None
    assert prep_disp["value_angstrom"] > 0.5


def test_c203_timeline_checks_cover_out_of_order_duplicates_restarts_gaps_and_unknown_units() -> None:
    # 1. Out-of-order timestamps: sorted by explicit timestamp (never file order).
    out_of_order = md_results.analyze_trajectory_timeline([
        {"source_frame": 0, "time_ps": 0.0, "rmsd_angstrom": 0.0},
        {"source_frame": 1, "time_ps": 30.0, "rmsd_angstrom": 0.9},
        {"source_frame": 2, "time_ps": 10.0, "rmsd_angstrom": 0.3},
        {"source_frame": 3, "time_ps": 20.0, "rmsd_angstrom": 0.6},
    ])
    assert out_of_order["timeline"]["ordered_by"] == "declared_timestamp"
    assert out_of_order["timeline"]["timeline_from_file_order"] is False
    assert out_of_order["timeline"]["out_of_order_timestamps"] is True
    assert out_of_order["timeline"]["frame_zero_retained"] is True
    assert out_of_order["timeline"]["population_frame_count"] == 4
    assert out_of_order["displacement_to_actual_start"]["final_angstrom"] == pytest.approx(0.9)

    # 2. Duplicate timestamps.
    dup = md_results.analyze_trajectory_timeline([
        {"source_frame": 0, "time_ps": 0.0, "rmsd_angstrom": 0.0},
        {"source_frame": 1, "time_ps": 10.0, "rmsd_angstrom": 0.4},
        {"source_frame": 2, "time_ps": 10.0, "rmsd_angstrom": 0.5},
        {"source_frame": 3, "time_ps": 20.0, "rmsd_angstrom": 0.6},
    ])
    assert dup["timeline"]["duplicate_timestamp_count"] == 1

    # 3. Restart segments: continuous duration does NOT bridge across restarts.
    restarted = md_results.analyze_trajectory_timeline([
        {"source_frame": 0, "segment_id": 0, "time_ps": 0.0, "rmsd_angstrom": 0.0},
        {"source_frame": 1, "segment_id": 0, "time_ps": 10.0, "rmsd_angstrom": 0.2},
        {"source_frame": 2, "segment_id": 0, "time_ps": 20.0, "rmsd_angstrom": 0.3},
        {"source_frame": 3, "segment_id": 1, "time_ps": 0.0, "rmsd_angstrom": 0.1},
        {"source_frame": 4, "segment_id": 1, "time_ps": 10.0, "rmsd_angstrom": 0.2},
        {"source_frame": 5, "segment_id": 1, "time_ps": 20.0, "rmsd_angstrom": 0.3},
    ])
    assert restarted["timeline"]["segment_count"] == 2
    assert restarted["timeline"]["restart_count"] == 1
    assert restarted["timeline"]["reported_duration"] == pytest.approx(40.0)

    # 4. Large gap: continuous duration excludes gap span.
    gapped = md_results.analyze_trajectory_timeline([
        {"source_frame": 0, "time_ps": 0.0, "rmsd_angstrom": 0.0},
        {"source_frame": 1, "time_ps": 10.0, "rmsd_angstrom": 0.2},
        {"source_frame": 2, "time_ps": 20.0, "rmsd_angstrom": 0.3},
        {"source_frame": 3, "time_ps": 100.0, "rmsd_angstrom": 0.4},
        {"source_frame": 4, "time_ps": 110.0, "rmsd_angstrom": 0.5},
    ])
    assert gapped["timeline"]["gap_count"] == 1
    assert gapped["timeline"]["reported_duration"] == pytest.approx(30.0)

    # 5. Unknown time unit.
    unknown_unit = md_results.analyze_trajectory_timeline(
        [{"source_frame": 0, "time": 0.0, "rmsd_angstrom": 0.0}, {"source_frame": 1, "time": 5.0, "rmsd_angstrom": 0.2}],
        time_unit="furlongs",
    )
    assert unknown_unit["timeline"]["time_unit"] == "unknown"
    assert unknown_unit["timeline"]["time_unit_known"] is False


def test_c203_convergence_frame_zero_accounting_retains_population_and_preserves_shifted_start() -> None:
    # Case A: self-reference t=0 rmsd=0.0 -> diagnostic may omit deterministic 0.0 while disclosing full population.
    self_ref_points = [
        {"replica": 0, "source_frame": i, "time_ps": float(i * 10), "rmsd_angstrom": 0.0 if i == 0 else 1.2 + 0.01 * i}
        for i in range(13)
    ]
    entries_a = md_results._extract_md_convergence_entries_with_accounting([
        {"replica": 0, "status": "completed", "points": self_ref_points}
    ])
    assert len(entries_a) == 1
    _rep_a, _ridx_a, _vals_a, times_a, accounting_a = entries_a[0]
    assert len(times_a) == 12
    assert times_a[0] == pytest.approx(10.0)
    assert accounting_a["population_frame_count"] == 13
    assert accounting_a["diagnostic_frame_count"] == 12
    assert accounting_a["diagnostic_omitted_frame_zero"] is True
    assert accounting_a["frame_zero_retained_in_population"] is True

    # Case B: shifted intended-reference t=0 rmsd=2.5 -> NEVER dropped even in convergence diagnostics.
    shifted_points = [
        {"replica": 0, "source_frame": i, "time_ps": float(i * 10), "rmsd_angstrom": 2.5}
        for i in range(13)
    ]
    entries_b = md_results._extract_md_convergence_entries_with_accounting([
        {"replica": 0, "status": "completed", "reference": "intended_reference", "points": shifted_points}
    ])
    assert len(entries_b) == 1
    _rep_b, _ridx_b, _vals_b, times_b, accounting_b = entries_b[0]
    assert len(times_b) == 13
    assert times_b[0] == pytest.approx(0.0)
    assert accounting_b["population_frame_count"] == 13
    assert accounting_b["diagnostic_frame_count"] == 13
    assert accounting_b["diagnostic_omitted_frame_zero"] is False
    assert accounting_b["frame_zero_retained_in_population"] is True


@pytest.mark.asyncio
async def test_c203_read_model_snapshot_includes_preparation_vs_production_and_restarts(tmp_path: Path) -> None:
    engine, factory = await _make_session_factory(tmp_path)
    try:
        job_id = str(uuid.uuid4())
        async with factory() as session:
            norm_req = {
                "schema": "bms.md.job.v3",
                "engine": "gromacs",
                "replicas": 1,
                "stages": [
                    {"name": "minimization"},
                    {"name": "nvt"},
                    {"name": "npt"},
                    {"name": "production", "duration_ps": 100.0},
                ],
            }
            job = Job(
                id=job_id, name="MD Read Model", status="completed",
                model_id="molecular_dynamics", mode="simulate",
                output_dir=str(tmp_path),
                params={
                    "md_job_spec": norm_req,
                    "md_source_provenance": {
                        "source_job_id": "parent-1",
                        "source_artifact_id": "art-1",
                        "original_sha256": "1" * 64,
                        "source_sha256": "2" * 64,
                        "model_number": 2,
                    },
                },
            )
            state = MdRun(
                job_id=job_id, normalized_request=norm_req, request_sha256="a" * 64,
                phase="completed", state_version=2,
                chemistry_profile_id="amber_ff19sb_opc_protein_v1",
                chemistry_profile_sha256="b" * 64,
                chemistry_assurance="validated",
            )
            replica = MdReplicaRun(
                id=f"{job_id}:r0", md_job_id=job_id, replica_index=0, attempt=1,
                state="completed", active=True, engine="gromacs",
            )
            seg1 = MdAttemptSegment(
                id=f"{job_id}:r0:s1", replica_run_id=replica.id,
                segment_index=0, state="completed",
                execution_plan_sha256="c" * 64, compatibility_key="d" * 64,
                start_time_ps=0.0, end_time_ps=50.0,
            )
            seg2 = MdAttemptSegment(
                id=f"{job_id}:r0:s2", replica_run_id=replica.id,
                segment_index=1, state="completed", source_segment_id=seg1.id,
                execution_plan_sha256="c" * 64, compatibility_key="d" * 64,
                start_time_ps=50.0, end_time_ps=100.0,
            )
            session.add_all([job, state, replica, seg1, seg2])
            await session.commit()

            snap = await md_read_model.md_run_snapshot(session, job_id)
            assert snap is not None
            pvp = snap["preparation_vs_production"]
            assert pvp["intended_reference"]["source_job_id"] == "parent-1"
            assert pvp["consumed_starting_structure"]["differs_from_original_document"] is True
            assert [s["name"] for s in pvp["protocol_stages"]["preparation_stages"]] == ["minimization", "nvt", "npt"]
            assert pvp["replica_segments"]["0"]["segment_count"] == 2
            assert pvp["replica_segments"]["0"]["restart_count"] == 1
    finally:
        await engine.dispose()
