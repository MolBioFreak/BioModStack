"""Tests for Conformational Mapping candidate -> GROMACS MD starting-structure handoff."""
from __future__ import annotations

import hashlib
import json
import os
import uuid
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient
from pydantic import ValidationError
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

import main
from database import Base, ConformationalMappingRequest, Job, get_session
from md_test_helpers import _catalog, _settings
from routers import molecular_dynamics as md_router
from services.conformational_mapping.contracts import canonical_sha256
from services.md import native_launch, starting_structures
from services.md.starting_structures import (
    MdLaunchIntent,
    StartingStructureError,
    StartingStructureSourceRef,
    inspect_resolved_structure,
    resolve_source,
)

SAMPLE_MMCIF = """data_cm_candidate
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
ATOM 1 N N . GLY A 1 1 ? 0.000 0.000 0.000 1.00 20.00 1 GLY A N 1
ATOM 2 C CA . GLY A 1 1 ? 1.458 0.000 0.000 1.00 20.00 1 GLY A CA 1
ATOM 3 C C . GLY A 1 1 ? 2.009 1.420 0.000 1.00 20.00 1 GLY A C 1
ATOM 4 O O . GLY A 1 1 ? 1.251 2.390 0.000 1.00 20.00 1 GLY A O 1
#
""".encode("utf-8")


def _write_cm_result_dir(
    root: Path,
    *,
    request_id: str,
    candidate_id: str = "cand_0",
    rel_path: str = "native/candidates/cand_0.cif",
    cif_bytes: bytes = SAMPLE_MMCIF,
    backend: str = "bioemu2",
    declared_sha256: str | None = None,
    create_file: bool = True,
) -> tuple[Path, str]:
    root.mkdir(parents=True, exist_ok=True)
    cif_path = root / rel_path
    actual_sha256 = hashlib.sha256(cif_bytes).hexdigest()
    sha_for_manifest = declared_sha256 or actual_sha256
    if create_file:
        cif_path.parent.mkdir(parents=True, exist_ok=True)
        cif_path.write_bytes(cif_bytes)

    native_manifest: dict[str, Any] = {
        "schema_name": "cm_native_artifacts",
        "schema_version": 1,
        "request_id": request_id,
        "backend": backend,
        "files": [
            {
                "relative_path": rel_path,
                "sha256": sha_for_manifest,
                "bytes": len(cif_bytes),
                "media_type": "chemical/x-mmcif",
                "semantic_role": "authoritative_cif",
                "candidate_id": candidate_id,
                "backend_coordinates": {"target_id": "target_1", "seed": 42, "sample_index": 0},
                "provenance_sha256": "1" * 64,
                "related_paths": [],
            }
        ],
    }
    ensemble_manifest: dict[str, Any] = {
        "schema_name": "cm_ensemble",
        "schema_version": 1,
        "request_id": request_id,
        "backend": backend,
        "native_manifest_path": "cm_native_artifacts_v1.json",
        "native_manifest_sha256": canonical_sha256(native_manifest),
        "candidates": [
            {
                "candidate_id": candidate_id,
                "backend_coordinates": {"target_id": "target_1", "seed": 42, "sample_index": 0},
                "authoritative_structure_path": rel_path,
                "authoritative_structure_sha256": sha_for_manifest,
                "sidecar_paths": [],
            }
        ],
    }
    (root / "cm_native_artifacts_v1.json").write_text(json.dumps(native_manifest), encoding="utf-8")
    (root / "cm_ensemble_v1.json").write_text(json.dumps(ensemble_manifest), encoding="utf-8")
    return cif_path, actual_sha256


async def _seed_cm_db(
    session_factory: Any,
    *,
    request_id: str,
    job_id: str,
    output_dir: Path,
    backend: str = "bioemu2",
    job_name: str = "Ubiquitin BioEmu2",
) -> None:
    async with session_factory() as session:
        job = Job(
            id=job_id,
            name=job_name,
            model_id="conformational_mapping",
            mode="bioemu2",
            status="completed",
            params={},
            output_dir=str(output_dir),
        )
        cm_req = ConformationalMappingRequest(
            request_id=request_id,
            job_id=job_id,
            principal_id="local-dev",
            backend=backend,
            status="completed",
            request_sha256=hashlib.sha256(request_id.encode("utf-8")).hexdigest(),
            coordinate_plan_sha256="b" * 64,
            resume_key="c" * 64,
            result_contract_id="conformational_mapping_bioemu2_v1",
            request_json={"request_id": request_id, "backend": backend},
            coordinate_plan_json={"expected_cardinality": 1},
            progress_json={"phase": "completed"},
        )
        session.add(job)
        await session.flush()
        session.add(cm_req)
        await session.commit()


def test_source_ref_cm_candidate_validation_and_wire_serialization() -> None:
    request_id = str(uuid.uuid4())

    # Existing source kinds omit cm_candidate_id completely (byte-identical wire format).
    rcsb_ref = StartingStructureSourceRef(kind="rcsb", id="1AKI")
    assert rcsb_ref.model_dump(mode="json") == {"kind": "rcsb", "id": "1AKI"}
    assert "cm_candidate_id" not in rcsb_ref.model_dump(mode="json")
    assert rcsb_ref.model_dump_json() == '{"kind":"rcsb","id":"1AKI"}'

    # Valid cm_candidate reference.
    cm_ref = StartingStructureSourceRef(
        kind="cm_candidate", id=request_id, cm_candidate_id="x0_s42_r0_f1"
    )
    assert cm_ref.model_dump(mode="json") == {
        "kind": "cm_candidate",
        "id": request_id,
        "cm_candidate_id": "x0_s42_r0_f1",
    }

    # cm_candidate requires non-empty cm_candidate_id.
    with pytest.raises(ValidationError):
        StartingStructureSourceRef(kind="cm_candidate", id=request_id)
    with pytest.raises(ValidationError):
        StartingStructureSourceRef(kind="cm_candidate", id=request_id, cm_candidate_id="   ")

    # Non-cm_candidate forbids cm_candidate_id.
    with pytest.raises(ValidationError):
        StartingStructureSourceRef(kind="rcsb", id="1AKI", cm_candidate_id="x0_s42_r0_f1")
    with pytest.raises(ValidationError):
        StartingStructureSourceRef(kind="design", id=request_id, cm_candidate_id="x0_s42_r0_f1")

    # MdLaunchIntent accepts relative return_to routes and rejects external/protocol-relative ones.
    cat = _catalog()
    view = cat.view()
    profile = view.get_profile("amber_ff19sb_opc_protein_v1")
    assert profile is not None
    base_intent = {
        "schema_version": "bms.md.launch-intent.v1",
        "name": "MD - x0_s42_r0_f1",
        "source_ref": {"kind": "cm_candidate", "id": request_id, "cm_candidate_id": "x0_s42_r0_f1"},
        "expected_source_sha256": "0" * 64,
        "chemistry_profile_id": profile["id"],
        "chemistry_profile_sha256": profile["profile_sha256"],
        "catalog_digest": view.catalog_digest,
        "requested_settings": _settings(),
        "launch_context_id": None,
    }
    for ok_return in (
        f"/designs/{request_id}?cm_candidate_id=x0_s42_r0_f1",
        f"/jobs/{request_id}",
        "/projects/p1/conformational-sources/s1",
    ):
        parsed = MdLaunchIntent.model_validate({**base_intent, "return_to": ok_return})
        assert parsed.return_to == ok_return
    for bad_return in ("https://evil.example/x", "//evil.example/x", "designs/no-slash"):
        with pytest.raises(ValidationError):
            MdLaunchIntent.model_validate({**base_intent, "return_to": bad_return})


@pytest.mark.asyncio
async def test_resolve_source_cm_candidate_valid_and_errors(tmp_path: Path) -> None:
    engine = create_async_engine(f"sqlite+aiosqlite:///{tmp_path / 'cm_md.db'}")
    try:
        async with engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)
        session_factory = async_sessionmaker(engine, expire_on_commit=False)

        req_id = str(uuid.uuid4())
        job_id = str(uuid.uuid4())
        result_dir = tmp_path / "cm_result"
        cif_path, expected_sha = _write_cm_result_dir(
            result_dir, request_id=req_id, candidate_id="cand_0"
        )
        await _seed_cm_db(session_factory, request_id=req_id, job_id=job_id, output_dir=result_dir)

        async with session_factory() as session:
            ref = StartingStructureSourceRef(kind="cm_candidate", id=req_id, cm_candidate_id="cand_0")
            resolved = await resolve_source(ref, session)
            try:
                assert resolved.format == "cif"
                assert resolved.path == cif_path.resolve()
                assert resolved.producer_job_id == job_id
                assert "cand_0" in resolved.label
                assert resolved.source_provenance is not None
                assert resolved.source_provenance["cm_request_id"] == req_id
                assert resolved.source_provenance["cm_candidate_id"] == "cand_0"
                assert resolved.source_provenance["authoritative_structure_sha256"] == expected_sha
                assert resolved.source_provenance["backend"] == "bioemu2"

                inspected = inspect_resolved_structure(resolved)
                assert inspected.identity.format == "cif"
                assert inspected.identity.sha256 == expected_sha
                assert inspected.identity.producer_job_id == job_id
                assert inspected.viewer.format == "cif"
                assert f"/starting-structures/cm_candidate/{req_id}/content" in inspected.viewer.url
                assert "selection=" in inspected.viewer.url
            finally:
                resolved.close()

            # Missing candidate returns 404.
            missing_ref = StartingStructureSourceRef(
                kind="cm_candidate", id=req_id, cm_candidate_id="does_not_exist"
            )
            with pytest.raises(StartingStructureError) as missing_exc:
                await resolve_source(missing_ref, session)
            assert missing_exc.value.status_code == 404
            assert missing_exc.value.code == "MD_STARTING_STRUCTURE_NOT_FOUND"

            # Missing CM request returns 404.
            unknown_req_ref = StartingStructureSourceRef(
                kind="cm_candidate", id=str(uuid.uuid4()), cm_candidate_id="cand_0"
            )
            with pytest.raises(StartingStructureError) as unknown_exc:
                await resolve_source(unknown_req_ref, session)
            assert unknown_exc.value.status_code == 404

            # Tampered bytes on disk fail SHA-256 verification with 409.
            cif_path.write_bytes(SAMPLE_MMCIF + b"# tampered\n")
            with pytest.raises(StartingStructureError) as mismatch_exc:
                await resolve_source(ref, session)
            assert mismatch_exc.value.status_code == 409
            assert mismatch_exc.value.code == "MD_STARTING_STRUCTURE_CHANGED"

        # Traversal path inside manifest is rejected safely.
        trav_req_id = str(uuid.uuid4())
        trav_job_id = str(uuid.uuid4())
        trav_dir = tmp_path / "cm_trav"
        outside = tmp_path / "escape.cif"
        outside.write_bytes(SAMPLE_MMCIF)
        _write_cm_result_dir(
            trav_dir,
            request_id=trav_req_id,
            candidate_id="cand_escape",
            rel_path="../escape.cif",
            create_file=False,
        )
        await _seed_cm_db(session_factory, request_id=trav_req_id, job_id=trav_job_id, output_dir=trav_dir)
        async with session_factory() as session:
            with pytest.raises(StartingStructureError) as trav_exc:
                await resolve_source(
                    StartingStructureSourceRef(
                        kind="cm_candidate", id=trav_req_id, cm_candidate_id="cand_escape"
                    ),
                    session,
                )
            assert trav_exc.value.status_code == 422
            assert trav_exc.value.code == "MD_STARTING_STRUCTURE_FORBIDDEN"

        # Symlinked authoritative_cif is rejected safely.
        sym_req_id = str(uuid.uuid4())
        sym_job_id = str(uuid.uuid4())
        sym_dir = tmp_path / "cm_symlink"
        cif_target = tmp_path / "real_target.cif"
        cif_target.write_bytes(SAMPLE_MMCIF)
        sym_cif_path, _ = _write_cm_result_dir(
            sym_dir,
            request_id=sym_req_id,
            candidate_id="cand_sym",
            create_file=False,
        )
        sym_cif_path.parent.mkdir(parents=True, exist_ok=True)
        os.symlink(cif_target, sym_cif_path)
        await _seed_cm_db(session_factory, request_id=sym_req_id, job_id=sym_job_id, output_dir=sym_dir)
        async with session_factory() as session:
            with pytest.raises(StartingStructureError) as sym_exc:
                await resolve_source(
                    StartingStructureSourceRef(
                        kind="cm_candidate", id=sym_req_id, cm_candidate_id="cand_sym"
                    ),
                    session,
                )
            assert sym_exc.value.status_code == 409
            assert sym_exc.value.code == "MD_STARTING_STRUCTURE_UNSAFE"
    finally:
        await engine.dispose()


@pytest.mark.asyncio
async def test_http_inspect_content_and_preview_routes_for_cm_candidate(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    engine = create_async_engine(f"sqlite+aiosqlite:///{tmp_path / 'cm_http.db'}")
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    session_factory = async_sessionmaker(engine, expire_on_commit=False)

    req_id = str(uuid.uuid4())
    job_id = str(uuid.uuid4())
    result_dir = tmp_path / "cm_http_result"
    cif_path, expected_sha = _write_cm_result_dir(
        result_dir, request_id=req_id, candidate_id="x0_s7_r0_f2"
    )
    await _seed_cm_db(session_factory, request_id=req_id, job_id=job_id, output_dir=result_dir)

    cat = _catalog()
    monkeypatch.setenv("BMS_FEATURE_MOLECULAR_DYNAMICS", "1")
    monkeypatch.setattr(md_router, "get_chemistry_catalog", lambda: cat)
    monkeypatch.setattr(native_launch, "get_chemistry_catalog", lambda: cat)

    async def _override_session():
        async with session_factory() as session:
            yield session

    main.app.dependency_overrides[get_session] = _override_session
    client = TestClient(main.app)
    try:
        # 1. Inspect valid CM candidate.
        inspect_res = client.post(
            "/api/molecular-dynamics/starting-structures/inspect",
            json={
                "source_ref": {
                    "kind": "cm_candidate",
                    "id": req_id,
                    "cm_candidate_id": "x0_s7_r0_f2",
                },
                "chemistry_profile_id": "amber_ff19sb_opc_protein_v1",
            },
        )
        assert inspect_res.status_code == 200, inspect_res.text
        body = inspect_res.json()
        assert body["source_ref"] == {
            "kind": "cm_candidate",
            "id": req_id,
            "cm_candidate_id": "x0_s7_r0_f2",
        }
        assert body["identity"]["format"] == "cif"
        assert body["identity"]["sha256"] == expected_sha
        assert body["identity"]["producer_job_id"] == job_id
        assert body["admission"]["state"] == "admitted"

        # 2. Content download via returned viewer URL (selection query param).
        content_res = client.get(body["viewer"]["url"])
        assert content_res.status_code == 200, content_res.text
        assert content_res.content == SAMPLE_MMCIF
        assert content_res.headers["etag"] == f'"sha256:{expected_sha}"'
        assert "chemical/x-mmcif" in content_res.headers["content-type"]

        # 3. Content download via direct cm_candidate_id query param.
        direct_res = client.get(
            f"/api/molecular-dynamics/starting-structures/cm_candidate/{req_id}/content",
            params={"expected_sha256": expected_sha, "cm_candidate_id": "x0_s7_r0_f2"},
        )
        assert direct_res.status_code == 200
        assert direct_res.content == SAMPLE_MMCIF

        # 4. Launch preview accepts cm_candidate source_ref cleanly.
        view = cat.view()
        profile = view.get_profile("amber_ff19sb_opc_protein_v1")
        assert profile is not None
        preview_res = client.post(
            "/api/molecular-dynamics/launch-preview",
            json={
                "schema_version": "bms.md.launch-preview-request.v1",
                "intent": {
                    "schema_version": "bms.md.launch-intent.v1",
                    "name": "MD - x0_s7_r0_f2",
                    "source_ref": {
                        "kind": "cm_candidate",
                        "id": req_id,
                        "cm_candidate_id": "x0_s7_r0_f2",
                    },
                    "expected_source_sha256": expected_sha,
                    "chemistry_profile_id": profile["id"],
                    "chemistry_profile_sha256": profile["profile_sha256"],
                    "catalog_digest": view.catalog_digest,
                    "requested_settings": _settings(),
                    "launch_context_id": None,
                    "return_to": f"/designs/{job_id}?cm_candidate_id=x0_s7_r0_f2",
                },
            },
        )
        assert preview_res.status_code == 200, preview_res.text
        preview = preview_res.json()
        assert preview["blockers"] == []
        assert preview["source"]["source_ref"]["kind"] == "cm_candidate"
        assert preview["source"]["source_ref"]["cm_candidate_id"] == "x0_s7_r0_f2"
        assert preview["source"]["sha256"] == expected_sha

        # 5. Missing candidate -> 404, missing cm_candidate_id -> 422.
        missing_res = client.post(
            "/api/molecular-dynamics/starting-structures/inspect",
            json={
                "source_ref": {
                    "kind": "cm_candidate",
                    "id": req_id,
                    "cm_candidate_id": "missing_candidate",
                }
            },
        )
        assert missing_res.status_code == 404

        invalid_res = client.post(
            "/api/molecular-dynamics/starting-structures/inspect",
            json={"source_ref": {"kind": "cm_candidate", "id": req_id}},
        )
        assert invalid_res.status_code == 422

        # 6. Tampered CIF on disk -> 409 MD_STARTING_STRUCTURE_CHANGED.
        cif_path.write_bytes(SAMPLE_MMCIF + b"# drift\n")
        drift_res = client.post(
            "/api/molecular-dynamics/starting-structures/inspect",
            json={
                "source_ref": {
                    "kind": "cm_candidate",
                    "id": req_id,
                    "cm_candidate_id": "x0_s7_r0_f2",
                }
            },
        )
        assert drift_res.status_code == 409
        assert drift_res.json()["detail"]["code"] == "MD_STARTING_STRUCTURE_CHANGED"
    finally:
        client.close()
        main.app.dependency_overrides.pop(get_session, None)
        await engine.dispose()


@pytest.mark.asyncio
async def test_cm_candidate_nested_bioemu2_canonical_result_layout(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Verify _resolve_cm_candidate resolves real nested final/conformational_mapping/canonical_bioemu2/canonical_result layouts."""
    req_id = str(uuid.uuid4())
    cand_id = "cm_be2_1ubq_nested_001"
    job_dir = tmp_path / f"conformational_mapping_{req_id}"
    canonical_dir = job_dir / "final" / "conformational_mapping" / "canonical_bioemu2" / "canonical_result"
    cif_path = canonical_dir / "native" / "conformers" / f"{cand_id}.cif"
    cif_path.parent.mkdir(parents=True, exist_ok=True)
    cif_path.write_bytes(SAMPLE_MMCIF)
    cif_sha = hashlib.sha256(SAMPLE_MMCIF).hexdigest()

    native_manifest = {
        "schema_name": "cm_native_artifacts",
        "schema_version": 1,
        "request_id": req_id,
        "backend": "bioemu2_ensemble",
        "settings_sha256": "a" * 64,
        "files": [{
            "relative_path": f"native/conformers/{cand_id}.cif",
            "semantic_role": "authoritative_cif",
            "candidate_id": cand_id,
            "sha256": cif_sha,
            "bytes": len(SAMPLE_MMCIF),
            "media_type": "chemical/x-mmcif",
        }],
    }
    (canonical_dir / "cm_native_artifacts_v1.json").write_text(json.dumps(native_manifest), encoding="utf-8")
    ensemble_manifest = {
        "schema_name": "cm_ensemble",
        "schema_version": 1,
        "request_id": req_id,
        "backend": "bioemu2_ensemble",
        "native_manifest_sha256": canonical_sha256(native_manifest),
        "candidates": [{
            "candidate_id": cand_id,
            "authoritative_structure_path": f"native/conformers/{cand_id}.cif",
            "authoritative_structure_sha256": cif_sha,
            "backend_coordinates": {"backend": "bioemu2_ensemble", "target_id": "1UBQ", "ordered_seed": 42, "sample_index": 0},
        }],
    }
    (canonical_dir / "cm_ensemble_v1.json").write_text(json.dumps(ensemble_manifest), encoding="utf-8")

    class _FakeRecord:
        job_id = req_id
        backend = "bioemu2_ensemble"

    class _FakeJob:
        id = req_id
        name = "BioEmu2 Rollout"
        output_dir = str(job_dir)

    class _FakeSession:
        async def get(self, _model: Any, _pk: Any) -> Any:
            return _FakeJob()

    async def _fake_get_request(_session: Any, requested_id: str) -> Any:
        return _FakeRecord() if requested_id == req_id else None

    import services.conformational_mapping.persistence as cm_persistence
    monkeypatch.setattr(cm_persistence, "get_request", _fake_get_request)

    resolved = await starting_structures.resolve_source(
        StartingStructureSourceRef(kind="cm_candidate", id=req_id, cm_candidate_id=cand_id),
        _FakeSession(),
    )
    try:
        assert resolved.format == "cif"
        assert resolved.path == cif_path.resolve()
        assert resolved.source_provenance is not None
        assert resolved.source_provenance["cm_candidate_id"] == cand_id
        assert resolved.source_provenance["authoritative_structure_sha256"] == cif_sha
    finally:
        resolved.close()
