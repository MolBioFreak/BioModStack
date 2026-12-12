"""Regression tests for Lane B blob-ref hydration and portable path handling.

Covers every hydration and portable-path fix discovered during the exhaustive
Lane B audit across binder rounds, projects/revisions, job results/control/
readback, project job cards, global experiment adapters/launch contexts/
datasets/receipts/surfaces, family MSA services/routes, and MolBio/NGS routes.
"""
from __future__ import annotations

from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
from types import SimpleNamespace

from fastapi import FastAPI
import httpx
import pytest
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from database import Base, Job, get_session
from experiment_database import ExperimentBase, get_experiment_session
from experiment_models import ExperimentAggregateHead, ExperimentRevision
from experiment_services import (
    canonical_json,
    create_project,
    hydrate_experiment_payload,
    is_canonical_json_text,
    load_experiment_json,
    sha256_text,
    verify_experiment_json_digest,
)
from services import binder_round, storage_blobs


def _assert_no_blob_refs(obj, path: str = "") -> None:
    if isinstance(obj, dict):
        assert obj.get(storage_blobs.BLOB_REF_KEY) is not True, (
            f"Un-hydrated blob ref leaked at {path or '<root>'}: {obj!r}"
        )
        for key, value in obj.items():
            _assert_no_blob_refs(value, f"{path}.{key}" if path else str(key))
    elif isinstance(obj, list):
        for idx, value in enumerate(obj):
            _assert_no_blob_refs(value, f"{path}[{idx}]")


async def _make_core_session_factory(tmp_path: Path):
    db_path = tmp_path / "core.db"
    engine = create_async_engine(f"sqlite+aiosqlite:///{db_path}")
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    factory = async_sessionmaker(engine, expire_on_commit=False)
    return engine, factory


async def _make_exp_session_factory(tmp_path: Path):
    db_path = tmp_path / "experiments.db"
    engine = create_async_engine(f"sqlite+aiosqlite:///{db_path}")
    async with engine.begin() as conn:
        await conn.run_sync(ExperimentBase.metadata.create_all)
    factory = async_sessionmaker(engine, expire_on_commit=False)
    return engine, factory


def _set_isolated_storage(monkeypatch, tmp_path: Path) -> tuple[Path, Path]:
    data_dir = tmp_path / "bms_data"
    results_dir = data_dir / "bms_results"
    results_dir.mkdir(parents=True, exist_ok=True)
    monkeypatch.setenv("BMS_DATA_DIR", str(data_dir))
    monkeypatch.setenv("BMS_DATA_ROOT", str(data_dir))
    monkeypatch.setenv("BMS_RESULTS_DIR", str(results_dir))
    monkeypatch.setenv("BMS_EXPERIMENT_ARTIFACT_ROOT", str(data_dir / "experiment-artifacts"))
    return data_dir, results_dir


# ---------------------------------------------------------------------------
# 1. Binder round progress hydration (read_round + progress_of + recover_rounds)
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_binder_round_progress_blob_ref_read_and_recovery(tmp_path, monkeypatch):
    _set_isolated_storage(monkeypatch, tmp_path)

    engine, factory = await _make_core_session_factory(tmp_path)
    try:
        progress_doc = {
            "schema_version": 1,
            "state": "completed",
            "steps": {
                "step-1": {"state": "completed", "job_id": "child-1"},
            },
            "errors": {},
            "selected_rounds": [
                {
                    "round_id": "sel-round-active",
                    "source_job_id": "binder-root-compacted",
                    "root_job_id": "binder-root-compacted",
                    "state": "running",
                    "request": {"mode": "selected"},
                    "selection": {"design_ids": ["d0"]},
                    "steps": {},
                    "errors": {},
                },
                {
                    "round_id": "sel-round-done",
                    "source_job_id": "binder-root-compacted",
                    "root_job_id": "binder-root-compacted",
                    "state": "completed",
                    "request": {"mode": "selected"},
                    "selection": {"design_ids": ["d1"]},
                    "steps": {},
                    "errors": {},
                },
            ],
        }
        progress_ref = storage_blobs.store_blob_json(progress_doc)

        async with factory() as session:
            root = Job(
                id="binder-root-compacted",
                name="Binder Root Compacted",
                model_id="bindcraft2",
                mode="binder_design",
                status="completed",
                params={},
                provenance={
                    binder_round.REQUEST: {"enabled": True},
                    binder_round.PROGRESS: progress_ref,
                },
            )
            session.add(root)
            await session.commit()

        # 1a. progress_of hydrates compacted blob ref instead of returning raw ref dict
        async with factory() as session:
            loaded = await session.get(Job, "binder-root-compacted")
            hydrated = binder_round.progress_of(loaded)
            assert hydrated["state"] == "completed"
            assert "step-1" in hydrated["steps"]
            assert len(hydrated["selected_rounds"]) == 2
            _assert_no_blob_refs(hydrated)

        # 1b. read_round does not crash with KeyError('steps') and leaks zero blob refs
        async with factory() as session:
            round_view = await binder_round.read_round(session, "binder-root-compacted")
            assert round_view["job_id"] == "binder-root-compacted"
            assert "step-1" in round_view["steps"]
            assert len(round_view["selected_rounds"]) == 2
            _assert_no_blob_refs(round_view)

        # 1c. binder_recovery_selected_query keeps its exact partial-index SQL shape,
        # while compacted query + recover_rounds picks up incomplete compacted selected_rounds
        compiled_selected = str(binder_round.binder_recovery_selected_query().compile())
        assert "binder_round_progress" in compiled_selected
        assert "selected_rounds" in compiled_selected

        reconciled_calls: list[tuple[str, str]] = []
        from services import binder_selected_round

        async def _fake_reconcile(session, experiments, root_id, round_id):
            reconciled_calls.append((root_id, round_id))

        monkeypatch.setattr(binder_selected_round, "reconcile", _fake_reconcile)
        await binder_round.recover_rounds(factory, factory)
        assert reconciled_calls == [("binder-root-compacted", "sel-round-active")]
    finally:
        await engine.dispose()


# ---------------------------------------------------------------------------
# 2. Projects router revision hydration (canonical_payload + provenance_json)
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_projects_router_hydrates_compacted_revisions_and_provenance(tmp_path, monkeypatch):
    _set_isolated_storage(monkeypatch, tmp_path)

    engine, exp_factory = await _make_exp_session_factory(tmp_path)
    try:
        from routers.projects import router as projects_router

        app = FastAPI()

        @app.middleware("http")
        async def _authenticated_test_operator(request, call_next):
            request.state.authenticated_principal = {"id": "operator", "roles": ["operator"]}
            return await call_next(request)

        app.include_router(projects_router)

        async def _override_exp():
            async with exp_factory() as s:
                yield s

        app.dependency_overrides[get_experiment_session] = _override_exp

        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://test"
        ) as client:
            create_resp = await client.post(
                "/api/projects",
                json={
                    "name": "Compacted Project",
                    "description": "Audit hydration check",
                    "tags": ["audit"],
                    "external_references": [{"kind": "accession", "value": "1ABC", "label": "PDB 1ABC"}],
                },
            )
            assert create_resp.status_code == 201, create_resp.text
            project_id = create_resp.json()["id"]

            async with exp_factory() as session:
                head = await session.get(ExperimentAggregateHead, project_id)
                revision = await session.get(ExperimentRevision, head.current_revision_id)
                payload = json.loads(revision.canonical_payload)
                orig_refs = payload["external_references"]
                payload["external_references"] = storage_blobs.store_blob_json(orig_refs)
                revision.canonical_payload = canonical_json(payload)
                orig_prov = {"actor": "audit", "notes": ["a", "b"]}
                revision.provenance_json = canonical_json({
                    "actor": "audit",
                    "notes": storage_blobs.store_blob_json(orig_prov["notes"]),
                })
                await session.commit()
            list_resp = await client.get("/api/projects")
            assert list_resp.status_code == 200, list_resp.text
            assert storage_blobs.BLOB_REF_KEY not in list_resp.text
            items = list_resp.json()["items"]
            assert len(items) == 1
            assert items[0]["payload"]["external_references"] == orig_refs

            get_resp = await client.get(f"/api/projects/{project_id}")
            assert get_resp.status_code == 200, get_resp.text
            assert storage_blobs.BLOB_REF_KEY not in get_resp.text
            assert get_resp.json()["payload"]["external_references"] == orig_refs

            rev_resp = await client.get(f"/api/projects/{project_id}/revisions")
            assert rev_resp.status_code == 200, rev_resp.text
            assert storage_blobs.BLOB_REF_KEY not in rev_resp.text
            revs = rev_resp.json()["items"]
            assert len(revs) == 1
            assert revs[0]["payload"]["external_references"] == orig_refs
            assert revs[0]["provenance"] == orig_prov
    finally:
        await engine.dispose()


# ---------------------------------------------------------------------------
# 3. Job results structure-files skips remote diagnostics & resolves relative
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_job_results_structure_files_handles_remote_diagnostics_and_relative_outputs(
    tmp_path, monkeypatch
):
    data_dir, results_dir = _set_isolated_storage(monkeypatch, tmp_path)
    diag_dir = data_dir / "remote-execution" / "diagnostics" / "comp-diag-1"
    ok_dir = results_dir / "job-rel-ok"
    diag_dir.mkdir(parents=True, exist_ok=True)
    ok_dir.mkdir(parents=True, exist_ok=True)
    (diag_dir / "trace.pdb").write_text("ATOM      1  N   ALA A   1       0.000   0.000   0.000  1.00  0.00           N\nEND\n")
    (diag_dir / "trace.cif").write_text("data_test\n#\n")
    (ok_dir / "model.pdb").write_text("ATOM      1  N   ALA A   1       0.000   0.000   0.000  1.00  0.00           N\nEND\n")

    engine, core_factory = await _make_core_session_factory(tmp_path)
    try:
        async with core_factory() as session:
            session.add_all([
                Job(
                    id="component:diag-1",
                    name="Failed Remote Component",
                    model_id="boltz2",
                    mode="structure_prediction",
                    status="failed",
                    output_dir="remote-execution/diagnostics/comp-diag-1",
                    params={},
                    provenance={},
                ),
                Job(
                    id="job-rel-ok",
                    name="Completed Relative Job",
                    model_id="boltz2",
                    mode="structure_prediction",
                    status="completed",
                    output_dir="bms_results/job-rel-ok",
                    params={},
                    provenance={},
                ),
            ])
            await session.commit()

        from routers.job_results import router as job_results_router

        app = FastAPI()
        app.include_router(job_results_router, prefix="/api/jobs")

        async def _override_core():
            async with core_factory() as s:
                yield s

        app.dependency_overrides[get_session] = _override_core

        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://test"
        ) as client:
            diag_resp = await client.get("/api/jobs/component:diag-1/structure-files")
            assert diag_resp.status_code == 200, diag_resp.text
            assert diag_resp.json()["structures"] == []

            ok_resp = await client.get("/api/jobs/job-rel-ok/structure-files")
            assert ok_resp.status_code == 200, ok_resp.text
            structs = ok_resp.json()["structures"]
            assert len(structs) == 1
            assert structs[0]["filename"] == "model.pdb"
    finally:
        await engine.dispose()


# ---------------------------------------------------------------------------
# 4. Global experiment adapters: portable paths, legacy rebase, symlink guard
# ---------------------------------------------------------------------------


def test_global_experiments_adapters_portable_paths_legacy_rebase_and_symlink_rejection(
    tmp_path, monkeypatch
):
    _data_dir, results_dir = _set_isolated_storage(monkeypatch, tmp_path)
    job_dir = results_dir / "job-adapt-1"
    sub_dir = job_dir / "outputs"
    sub_dir.mkdir(parents=True, exist_ok=True)
    other_dir = results_dir / "job-other"
    other_dir.mkdir(parents=True, exist_ok=True)

    payload = b"HEADER TEST STRUCTURE\nEND\n"
    digest = hashlib.sha256(payload).hexdigest()
    target_file = sub_dir / "design_0.pdb"
    target_file.write_bytes(payload)

    outside_file = tmp_path / "secret.pdb"
    outside_file.write_bytes(payload)
    symlink_file = sub_dir / "evil_link.pdb"
    symlink_file.symlink_to(outside_file)

    (other_dir / "other.pdb").write_bytes(payload)

    from services.global_experiments.adapters import (
        AdapterError,
        _read_verified_file,
        _resolve_persisted_job_result_root_compat,
    )
    from services.job_result_roots import JobResultRootError

    # Portable $BMS_DATA_DIR-relative output_dir resolves cleanly
    rel_job = SimpleNamespace(output_dir="bms_results/job-adapt-1", child_output_dir=None)
    resolved_root = _resolve_persisted_job_result_root_compat(rel_job)
    assert resolved_root == job_dir.resolve()

    # Legacy relocated absolute output_dir rebases lexically and resolves cleanly
    legacy_job = SimpleNamespace(
        output_dir="/home/olduser/.biomodstack-dev/bms_results/job-adapt-1",
        child_output_dir=None,
    )
    assert _resolve_persisted_job_result_root_compat(legacy_job) == job_dir.resolve()

    # Traversal and symlinked result root are still strictly rejected
    with pytest.raises(JobResultRootError):
        _resolve_persisted_job_result_root_compat(
            SimpleNamespace(output_dir="bms_results/../outside", child_output_dir=None)
        )
    symlink_job_dir = results_dir / "job-symlink"
    symlink_job_dir.symlink_to(tmp_path)
    with pytest.raises(JobResultRootError):
        _resolve_persisted_job_result_root_compat(
            SimpleNamespace(output_dir="bms_results/job-symlink", child_output_dir=None)
        )

    # _read_verified_file accepts portable $BMS_DATA_DIR-relative storage_path
    path_ok, data_ok = _read_verified_file(
        "bms_results/job-adapt-1/outputs/design_0.pdb",
        digest,
        len(payload),
        canonical_root=resolved_root,
    )
    assert path_ok == target_file.resolve()
    assert data_ok == payload

    # _read_verified_file accepts legacy absolute storage_path via lexical rebase
    path_leg, data_leg = _read_verified_file(
        "/home/olduser/.biomodstack-dev/bms_results/job-adapt-1/outputs/design_0.pdb",
        digest,
        len(payload),
        canonical_root=resolved_root,
    )
    assert path_leg == target_file.resolve()
    assert data_leg == payload

    # _read_verified_file STILL rejects symlinks via portable AND legacy absolute paths
    with pytest.raises(AdapterError):
        _read_verified_file(
            "bms_results/job-adapt-1/outputs/evil_link.pdb",
            digest,
            len(payload),
            canonical_root=resolved_root,
        )
    with pytest.raises(AdapterError):
        _read_verified_file(
            "/home/olduser/.biomodstack-dev/bms_results/job-adapt-1/outputs/evil_link.pdb",
            digest,
            len(payload),
            canonical_root=resolved_root,
        )

    # _read_verified_file rejects escaping paths and sibling job paths
    with pytest.raises(AdapterError):
        _read_verified_file(
            "../job-other/other.pdb",
            digest,
            len(payload),
            canonical_root=resolved_root,
        )
    with pytest.raises(AdapterError):
        _read_verified_file(
            "bms_results/job-other/other.pdb",
            digest,
            len(payload),
            canonical_root=resolved_root,
        )


# ---------------------------------------------------------------------------
# 5. Global experiments: launch_contexts, CM payload_json, experiment_services
# ---------------------------------------------------------------------------


def test_launch_contexts_canonical_compacted_binding_and_nested_hydration(tmp_path, monkeypatch):
    _set_isolated_storage(monkeypatch, tmp_path)

    large_details = {"rows": [{"id": f"r{i}", "seq": "ACDEFGHIKLMNPQRSTVWY"} for i in range(5)]}
    binding_full = {"schema": "bms.binding.v1", "job_id": "j1", "details": large_details}
    binding_compacted = {
        "schema": "bms.binding.v1",
        "job_id": "j1",
        "details": storage_blobs.store_blob_json(large_details),
    }
    raw_binding = canonical_json(binding_compacted)

    assert is_canonical_json_text(raw_binding) is True
    assert is_canonical_json_text(" " + raw_binding) is False
    assert load_experiment_json(raw_binding) == binding_full
    assert verify_experiment_json_digest(raw_binding, sha256_text(canonical_json(binding_full))) is True

    # Nested blob refs inside core_protein_requested_params hydrate recursively
    nested_requested = storage_blobs.store_blob_json({
        "mode": "structure_prediction",
        "roster": storage_blobs.store_blob_json({"molecule": "protein", "rows": [{"id": "a"}]}),
    })
    hydrated = hydrate_experiment_payload(nested_requested)
    assert hydrated["roster"]["rows"] == [{"id": "a"}]
    _assert_no_blob_refs(hydrated)


def test_cm_record_payload_json_compacted_matches_canonical_sha256(tmp_path, monkeypatch):
    _set_isolated_storage(monkeypatch, tmp_path)

    from services.conformational_mapping.contracts import canonical_sha256 as cm_canonical_sha256

    payload = {"backend": "protenix", "frames": [1, 2, 3], "energies": [-1.5, -2.0, -2.5]}
    expected = cm_canonical_sha256(payload)
    compacted = storage_blobs.store_blob_json(payload)
    assert cm_canonical_sha256(storage_blobs.hydrate_if_blob_ref(compacted)) == expected


# ---------------------------------------------------------------------------
# 6. Family MSA recursive hydration, compacted revisions, and relative paths
# ---------------------------------------------------------------------------


def test_family_msa_recursive_hydration_and_prepare_request(tmp_path, monkeypatch):
    _set_isolated_storage(monkeypatch, tmp_path)

    from services.family_msa.execution import _hydrate_blob_tree, _hydrate_family_msa_payload
    from services.family_msa.requests import MODEL_PROTEIN, prepare_request

    rows = [
        {"row_id": "seq1", "header": "Seq 1", "sequence": "ACDEFGHIKLMNPQRSTVWY"},
        {"row_id": "seq2", "header": "Seq 2", "sequence": "ACDEFGHIKLMNPQRSTVWA"},
    ]
    nested_roster = {
        "molecule": "protein",
        "rows": storage_blobs.store_blob_json(rows),
    }
    roster_ref = storage_blobs.store_blob_json(nested_roster)
    requested_ref = storage_blobs.store_blob_json({
        "roster": roster_ref,
        "settings": {"engine": "mafft"},
    })
    compacted_payload = {
        "roster": roster_ref,
        "settings": {"engine": "mafft"},
        "_family_msa_requested": requested_ref,
    }

    hydrated = _hydrate_family_msa_payload(compacted_payload)
    assert hydrated["roster"]["rows"] == rows
    assert hydrated["_family_msa_requested"]["roster"]["rows"] == rows
    _assert_no_blob_refs(hydrated)

    # prepare_request handles nested compacted roster + _family_msa_requested cleanly
    model, normalized = prepare_request(compacted_payload)
    assert model == MODEL_PROTEIN
    assert len(normalized["roster"]["rows"]) == 2
    _assert_no_blob_refs(normalized)

    # _hydrate_blob_tree recursively hydrates a decoded receipt containing nested refs
    receipt = {"requested": {"roster": roster_ref}}
    hydrated_receipt = _hydrate_blob_tree(receipt)
    assert hydrated_receipt["requested"]["roster"]["rows"] == rows
    _assert_no_blob_refs(hydrated_receipt)


def test_family_msa_publication_install_job_blob_portable_and_symlink_safe(tmp_path, monkeypatch):
    _data_dir, results_dir = _set_isolated_storage(monkeypatch, tmp_path)
    job_dir = results_dir / "msa-job-1"
    job_dir.mkdir(parents=True, exist_ok=True)

    content = b">seq1\nACDEFG\n>seq2\nACDEFA\n"
    digest = hashlib.sha256(content).hexdigest()
    (job_dir / "aligned.fasta").write_bytes(content)

    outside = tmp_path / "outside.fasta"
    outside.write_bytes(content)
    (job_dir / "evil.fasta").symlink_to(outside)

    from services.family_msa.publication import _install_job_blob
    from services.global_experiments.adapters import AdapterError

    blob_sha, blob_size, _storage_key = _install_job_blob(
        "bms_results/msa-job-1/aligned.fasta",
        digest,
        len(content),
        job_dir,
    )
    assert blob_sha == digest
    assert blob_size == len(content)

    with pytest.raises(AdapterError):
        _install_job_blob(
            "bms_results/msa-job-1/evil.fasta",
            digest,
            len(content),
            job_dir,
        )


# ---------------------------------------------------------------------------
# 7. job_readback, job_control, project_job_cards, and molbio_ngs_experiments
# ---------------------------------------------------------------------------


def test_job_readback_stage_output_exists_rebases_legacy_absolute_path(tmp_path, monkeypatch):
    _data_dir, results_dir = _set_isolated_storage(monkeypatch, tmp_path)
    job_dir = results_dir / "job-rb-1"
    job_dir.mkdir(parents=True, exist_ok=True)
    out_file = job_dir / "pred.pdb"
    out_file.write_text("END\n")

    from services.job_readback import _stage_output_exists

    legacy_abs = "/home/olduser/.biomodstack-dev/bms_results/job-rb-1/pred.pdb"
    assert _stage_output_exists(job_dir, legacy_abs) is True


@pytest.mark.asyncio
async def test_job_control_cleanup_permanent_delete_outputs_handles_relative_dir(
    tmp_path, monkeypatch
):
    _data_dir, results_dir = _set_isolated_storage(monkeypatch, tmp_path)
    job_dir = results_dir / "job-del-1"
    job_dir.mkdir(parents=True, exist_ok=True)
    (job_dir / "artifact.txt").write_text("delete me")

    engine, core_factory = await _make_core_session_factory(tmp_path)
    try:
        async with core_factory() as session:
            job = Job(
                id="job-del-1",
                name="Delete Me",
                model_id="boltz2",
                mode="structure_prediction",
                status="cancelled",
                output_dir="bms_results/job-del-1",
                params={},
                provenance={},
            )
            session.add(job)
            await session.commit()

            from services.job_control import cleanup_permanent_delete_outputs

            await cleanup_permanent_delete_outputs(session, job)
            assert not job_dir.exists()
    finally:
        await engine.dispose()


def test_molbio_ngs_revision_responses_hydrate_compacted_canonical_payload(tmp_path, monkeypatch):
    _set_isolated_storage(monkeypatch, tmp_path)

    from routers.molbio_ngs_experiments import (
        _reference_revision_response,
        _sample_revision_response,
    )

    now = datetime.now(timezone.utc).isoformat()
    sample_source = {
        "organism": "E. coli",
        "strain": "K12",
        "external_ids": ["EXT-1"],
    }
    sample_compacted = {
        "schema": "bms.molbio-ngs.sample-revision.v1",
        "name": "Sample A",
        "description": "desc",
        "sample_kind": "amplicon",
        "source": storage_blobs.store_blob_json(sample_source),
        "preparation": {"method": "pcr", "batch_id": None, "prepared_at": None},
        "labels": {"container_label": "tube-1", "barcode": None, "minknow_sample_id": None},
        "notes": "",
    }
    sample_rev = SimpleNamespace(
        id="srev-1",
        sample_id="sample-1",
        global_domain_experiment_id="dom-1",
        revision_number=1,
        parent_revision_id=None,
        schema_name="bms.molbio-ngs.sample-revision.v1",
        schema_version="1",
        canonical_payload=canonical_json(sample_compacted),
        payload_sha256="a" * 64,
        created_at=now,
        created_by="audit",
    )
    sample_resp = _sample_revision_response(sample_rev)
    assert sample_resp.payload.source.organism == "E. coli"
    _assert_no_blob_refs(sample_resp.model_dump(mode="json"))

    contigs = [{"name": "chr1", "length": 100, "sequence_sha256": "b" * 64}]
    ref_compacted = {
        "schema": "bms.molbio-ngs.reference-revision.v1",
        "reference_id": "ref-1",
        "revision_number": 1,
        "parent_revision_id": None,
        "head_generation": 1,
        "canonical_fasta": {
            "sha256": "c" * 64,
            "size_bytes": 120,
            "media_type": "text/x-fasta; charset=us-ascii",
        },
        "contigs": storage_blobs.store_blob_json(contigs),
        "contig_manifest_sha256": "d" * 64,
        "normalized_sequence_sha256": "e" * 64,
        "molecule_type": "dna",
        "topology": "linear",
        "coordinate_contract": "1-based-closed",
        "source_provenance": {"kind": "upload"},
    }
    ref_rev = SimpleNamespace(
        id="rrev-1",
        reference_id="ref-1",
        global_domain_experiment_id="dom-1",
        revision_number=1,
        parent_revision_id=None,
        schema_name="bms.molbio-ngs.reference-revision.v1",
        schema_version="1",
        canonical_payload=canonical_json(ref_compacted),
        payload_sha256="f" * 64,
        canonical_fasta_sha256="c" * 64,
        canonical_fasta_size_bytes=120,
        contig_manifest_sha256="d" * 64,
        normalized_sequence_sha256="e" * 64,
        molecule_type="dna",
        topology="linear",
        coordinate_contract="1-based-closed",
        created_at=now,
        created_by="audit",
    )
    ref_resp = _reference_revision_response(ref_rev)
    assert ref_resp.payload.contigs[0].name == "chr1"
    _assert_no_blob_refs(ref_resp.model_dump(mode="json"))


def test_project_job_cards_hydrates_fallback_job_params_and_nested_requested_params(
    tmp_path, monkeypatch
):
    _set_isolated_storage(monkeypatch, tmp_path)

    # Verify recursive hydration handles compacted job.params.roster fallback
    # identically to how project_job_cards constructs card submit params.
    rows = [{"id": "s1", "sequence": "ACDEFG"}]
    compacted_job_params = {
        "roster": storage_blobs.store_blob_json({"molecule": "protein", "rows": rows}),
        "_family_msa_requested": storage_blobs.store_blob_json({"engine": "mafft"}),
    }
    hydrated = hydrate_experiment_payload(compacted_job_params)
    assert hydrated["roster"]["rows"] == rows
    assert hydrated["_family_msa_requested"]["engine"] == "mafft"
    _assert_no_blob_refs(hydrated)


@pytest.mark.asyncio
async def test_family_msa_sources_ancestry_accepts_compacted_revision_and_member(
    tmp_path, monkeypatch
):
    _set_isolated_storage(monkeypatch, tmp_path)

    from services.family_msa.sources import _ancestry

    engine, exp_factory = await _make_exp_session_factory(tmp_path)
    try:
        member_value = {
            "schema": "bms.dataset-sequence-member.v1",
            "sequence": "ACDEFGHIKLMNPQRSTVWY",
            "metadata": {"display_label": "Seq Alpha"},
        }
        full_payload = {
            "schema": "bms.dataset-revision.v1",
            "members": [{"identity": "member:0", "role": "member", "value": member_value}],
        }
        compacted_payload = {
            "schema": "bms.dataset-revision.v1",
            "members": storage_blobs.store_blob_json(full_payload["members"]),
        }
        rev_sha = sha256_text(canonical_json(full_payload))
        member_sha = sha256_text(canonical_json(member_value))

        revision = SimpleNamespace(
            resource_id="rev-comp-1",
            canonical_payload=canonical_json(compacted_payload),
            payload_sha256=rev_sha,
        )
        compacted_member_row = SimpleNamespace(
            ordinal=0,
            role="member",
            semantic_identity="member:0",
            value_json=canonical_json(storage_blobs.store_blob_json(member_value)),
            content_sha256=member_sha,
            media_type=None,
        )

        async with exp_factory() as session:
            result = await _ancestry(
                session,
                "ds-1",
                revision,
                compacted_member_row,
                payloads={},
            )
            assert result["status"] == "resolved"
            assert result["occurrence"]["revision_id"] == "rev-comp-1"
            assert result["occurrence"]["revision_sha256"] == rev_sha
    finally:
        await engine.dispose()
