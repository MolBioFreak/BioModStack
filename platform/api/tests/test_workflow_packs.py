"""Consolidated offline workflow-pack provisioning, ownership, and layout tests."""
from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
from types import SimpleNamespace
from typing import get_args

import pytest

import model_registry
from model_registry import (
    model_runtime_dependencies,
    native_checkpoint_dependencies,
    workflow_pack_dependencies,
    workflow_pack_weight_groups,
)
from services.remote_execution import cache
from services.remote_execution.bundle import CacheTransferArtifact
from services.remote_execution.contracts import WorkflowPackRequest, WorkflowPackSelection
from _remote_fixtures import independent_assets as assets
from test_remote_cache_integration import local_transport
from test_remote_preloading import settle, store

BINDER_SELECTION = WorkflowPackSelection(kind="workflow_pack", workflow_id="antibody_denovo")
TARGET = SimpleNamespace(
    id="one", host="worker", port=22, username="root", remote_root="/worker", host_key_sha256="c" * 64
)


@pytest.fixture
def binder_assets(assets, monkeypatch):
    containers, weights = assets
    import paths
    from services.remote_execution import images

    monkeypatch.setattr(paths, "get_container_dir", lambda *args, **kwargs: containers)
    monkeypatch.setattr(paths, "get_weights_root", lambda *args, **kwargs: weights)
    original = images.image_reference

    def image_reference(name, root, params=None):
        return (root / name, None) if name == "pytorch_frustratometer.sif" else original(name, root, params)

    monkeypatch.setattr(cache, "image_reference", image_reference)
    monkeypatch.setattr(images, "image_reference", image_reference)
    data_root = containers.parent / "data"
    monkeypatch.setattr(paths, "get_data_root", lambda *args, **kwargs: data_root)
    for ref in workflow_pack_dependencies("antibody_denovo"):
        root = containers if ref.kind == "image" else (data_root if ref.kind == "runtime_data" else weights)
        path = root / ref.relative_path
        if ref.relative_path in {"antifold", "boltz", "esmfold2"}:
            path /= "fixture.bin"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(("inert: " + ref.relative_path).encode())
    return containers, weights


@pytest.fixture(params=["antibody_denovo", "structure_prediction"])
def pack(request, assets, monkeypatch):
    selection = WorkflowPackSelection(kind="workflow_pack", workflow_id=request.param)
    containers, weights = assets
    monkeypatch.setenv("BMS_CONTAINER_DIR", str(containers))
    monkeypatch.setenv("BMS_WEIGHTS", str(weights))
    data_root = containers.parent / "data"
    monkeypatch.setenv("BMS_DATA", str(data_root))
    import paths

    monkeypatch.setattr(paths, "get_data_root", lambda *args, **kwargs: data_root)
    refs = model_registry.workflow_pack_dependencies(selection.workflow_id)
    for ref in refs:
        root = containers if ref.kind == "image" else (data_root if ref.kind == "runtime_data" else weights)
        path = root / ref.relative_path
        if ref.relative_path in {"boltz", "esmfold2", "antifold", "protenix/mmcif", "alphafold/params"}:
            path /= "fixture.bin"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(("inert " + ref.relative_path).encode())

    # Optional template/search corpora on disk must not be swept into input-free workflow packs.
    corpus = weights / "protenix/mmcif/unselected.cif"
    corpus.parent.mkdir(parents=True, exist_ok=True)
    corpus.write_text("inert unselected template")
    seqres = weights / "protenix/search_database/pdb_seqres_2022_09_28.fasta"
    seqres.parent.mkdir(parents=True, exist_ok=True)
    seqres.write_text(">unselected\nAAAA\n")

    # Install an immutable acquisition layout owned by boltz2 to verify leaf-owner retention.
    payload = b"owner-pinned Boltz bytes"
    sha = hashlib.sha256(payload).hexdigest()
    dependency = {"kind": "weights", "relative_path": "boltz"}
    members = [{"member_path": "native.ckpt", "manifest": {"sha256": sha, "size_bytes": len(payload)}}]
    digest = hashlib.sha256(
        json.dumps({"dependency": dependency, "members": members}, sort_keys=True, separators=(",", ":")).encode()
    ).hexdigest()
    obj = weights / "objects/sha256" / sha / "runtime.sif"
    obj.parent.mkdir(parents=True)
    obj.write_bytes(payload)
    obj.chmod(0o400)
    obj.parent.chmod(0o500)
    layout = weights / "layouts/boltz" / digest
    layout.mkdir(parents=True)
    (layout / "native.ckpt").symlink_to(os.path.relpath(obj, layout))
    layout.chmod(0o500)
    (weights / "boltz/fixture.bin").unlink()
    (weights / "boltz").rmdir()
    (weights / "boltz").symlink_to(layout)
    original = model_registry.model_acquisition_plan
    monkeypatch.setattr(
        model_registry,
        "model_acquisition_plan",
        lambda model_id, *, include_optional=False: (
            {"artifacts": [dict(dependency=dependency, **entry) for entry in members]}
            if model_id == "boltz2"
            else original(model_id, include_optional=include_optional)
        ),
    )
    return selection, refs, obj


def test_workflow_pack_structural_invariants_and_no_optional_templates():
    # Dynamic invariants (never lock an exact hardcoded SIF count or exhaustive model list).
    for workflow_id in ("antibody_denovo", "structure_prediction"):
        deps = workflow_pack_dependencies(workflow_id)
        refs = {(ref.kind, ref.relative_path) for ref in deps}
        assert len(refs) == len(deps), f"Duplicate dependency in {workflow_id}"
        assert any(k == "image" for k, _ in refs)
        groups = workflow_pack_weight_groups(workflow_id)
        assert groups and not any("template" in name for name in groups)
        members = {member for group in groups.values() for member in group}
        assert "protenix/mmcif" not in members
        assert not any(member.startswith("protenix/search_database/") for member in members)
        weight_refs = {p for k, p in refs if k == "weights"}
        if workflow_id == "antibody_denovo":
            assert weight_refs == members
        else:
            assert all(m in weight_refs or any(m.startswith(r + "/") for r in weight_refs) for m in members)
            assert all(r in members or any(m.startswith(r + "/") for m in members) for r in weight_refs)
        owners = model_registry.workflow_pack_weight_owners(workflow_id)
        assert all(owners[m] == "protenix" for m in members if m.startswith("protenix/"))
        if workflow_id == "structure_prediction":
            assert {"protenix/common/obsolete_to_successor.json", "protenix/common/release_date_cache.json"} <= members

    # Binder pack includes bindcraft2 runtime dependencies & dynamically aligns boltzgen checkpoints.
    assert {(r.kind, r.relative_path) for r in model_runtime_dependencies("bindcraft2")} == {
        ("image", "bindcraft2.sif"),
        ("weights", "alphafold/params"),
    }
    selected, blockers = native_checkpoint_dependencies(
        "RunBoltzGen", {"boltzgen_protocol": "protein-small_molecule", "boltzgen_checkpoint_mode": "both"}
    )
    assert not blockers
    assert workflow_pack_weight_groups("antibody_denovo")["boltzgen"] == tuple(item.relative_path for item in selected)

    # De novo design pack exposes disco/laproteina groups and includes rfd4-proteina/complexa weights.
    denovo_refs = {(r.kind, r.relative_path) for r in model_registry._denovo_runtime_dependencies()}
    assert ("weights", "rfd4-proteina") in denovo_refs
    assert any(p.startswith("complexa") for k, p in denovo_refs if k == "weights")
    denovo_groups = workflow_pack_weight_groups("de_novo_design")
    assert {"disco", "laproteina"} <= set(denovo_groups)

    # BoltzGen prepared generation source fields cover all modes.
    from scripts.lib import portable_inputs

    for mode in ("ligand_binder", "ntp_binder", "scaffold_around_ligand", "antibody_binder", "protein_binder"):
        fields = portable_inputs.prepared_generation_source_fields(
            "boltzgen", mode, {"boltzgen_yaml_config": "/tmp/spec.yaml"}
        )
        assert {"boltzgen_target_pdb_path", "ligand_pdb"} <= set(fields)


def test_denovo_union_keeps_native_declared_owner_resolution(monkeypatch):
    monkeypatch.setattr(
        model_registry,
        "workflow_pack_weight_groups",
        lambda *_: pytest.fail("native union leaves already have acquisition ownership"),
    )
    assert model_registry.workflow_pack_weight_owners("de_novo_design") == {}


def test_workflow_pack_weight_layouts_preserves_boltz_native_with_component_subset(monkeypatch):
    selection = WorkflowPackSelection(
        kind="workflow_pack", workflow_id="structure_prediction", component_ids=["boltz2"]
    )
    monkeypatch.setattr(
        model_registry,
        "workflow_pack_weight_groups",
        lambda _wf: {
            "boltz": ("boltz",),
            "boltz_native": ("boltz/boltz2_conf.ckpt",),
            "protenix": ("protenix/model.pt",),
        },
    )
    monkeypatch.setattr(
        cache,
        "_independent_dependencies",
        lambda _sel: (model_registry.RuntimeDependencyRef(kind="weights", relative_path="boltz"),),
    )
    entries = [
        CacheTransferArtifact(Path("/tmp/a"), "weights/boltz/boltz2_conf.ckpt", "a" * 64, 10, 0o444, "runtime"),
        CacheTransferArtifact(Path("/tmp/b"), "weights/protenix/model.pt", "b" * 64, 10, 0o444, "runtime"),
    ]
    layouts = cache.workflow_pack_weight_layouts(selection, entries)
    assert "boltz" in layouts and "boltz_native" in layouts and "protenix" not in layouts


def test_shared_bytes_inventoried_once_and_missing_member_blocks_without_subset(binder_assets, monkeypatch):
    counts: dict[str, int] = {}
    original = cache._records_for_source

    def counted(path, prefix, role):
        counts[prefix] = counts.get(prefix, 0) + 1
        return original(path, prefix, role)

    monkeypatch.setattr(cache, "_records_for_source", counted)
    preview, entries = cache.independent_preview(BINDER_SELECTION, TARGET)
    assert preview.blockers == [] and preview.estimates_complete
    assert len(entries) == len({entry.remote_destination for entry in entries})
    assert all(count == 1 for count in counts.values())
    assert not any("protenix/mmcif" in row.name for row in preview.artifacts)

    groups = cache.workflow_pack_weight_layouts(BINDER_SELECTION, entries)
    assert set(groups) == set(workflow_pack_weight_groups("antibody_denovo"))
    for name, members in workflow_pack_weight_groups("antibody_denovo").items():
        assert {entry.remote_destination.removeprefix("weights/") for entry in groups[name]}
        assert all(
            any(
                entry.remote_destination == "weights/" + member
                or entry.remote_destination.startswith("weights/" + member + "/")
                for member in members
            )
            for entry in groups[name]
        )

    # Deleting a real member produces host_asset_unavailable blocker and never substitutes a subset.
    (binder_assets[1] / "protenix/checkpoint/protenix-v2.pt").unlink()
    missing_preview, _ = cache.independent_preview(BINDER_SELECTION, TARGET)
    assert not missing_preview.estimates_complete and missing_preview.artifacts == []
    assert missing_preview.blockers[0].startswith("host_asset_unavailable:")
    assert "weights/protenix/checkpoint/protenix-v2.pt" in {d.name for d in missing_preview.dependencies}


def test_full_pack_records_keep_leaf_owners_and_pinned_bytes(pack, monkeypatch):
    selection, refs, obj = pack
    observed: dict[str, object] = {}
    original = cache._declared_runtime_records

    def records(path, prefix, publication, **kwargs):
        observed[prefix] = kwargs["model_id"]
        return original(path, prefix, publication, **kwargs)

    monkeypatch.setattr(cache, "_declared_runtime_records", records)
    entries = cache.independent_plan(selection, publication={})
    assert set(observed) == {
        ("containers/" if ref.kind == "image" else "data/" if ref.kind == "runtime_data" else "weights/")
        + ref.relative_path
        for ref in refs
    }
    assert observed["weights/boltz"] == "boltz2" and observed["weights/esmfold2"] == "esmfold2"
    assert all(owner == "protenix" for name, owner in observed.items() if name.startswith("weights/protenix/"))
    if selection.workflow_id == "antibody_denovo":
        assert observed["weights/alphafold/params"] == "bindcraft2"
        assert observed["weights/antifold"] == "antifold"
        assert observed["weights/caliby/model_params/caliby/soluble_caliby_v1.ckpt"] == "caliby_binder"
        assert observed["weights/ppiflow/binder.ckpt"] == "ppiflow"
    pinned = next(row for row in entries if row.remote_destination == "weights/boltz/native.ckpt")
    assert pinned.source == obj and pinned.sha256 == obj.parent.name and pinned.link_target is None
    assert len(entries) == len({row.remote_destination for row in entries})


@pytest.mark.asyncio
async def test_mounted_whole_pack_preview_and_catalog_match_contract(store, pack, monkeypatch):
    from fastapi import FastAPI
    from httpx import ASGITransport, AsyncClient
    from sqlalchemy import select
    from database import Job, get_session
    from routers.execution_targets import provision_catalog, router
    from services.remote_execution.preloading import PreloadController
    import services.nextflow

    packs = {item.workflow_id for item in await provision_catalog() if item.kind == "workflow_pack"}
    assert packs == set(get_args(WorkflowPackSelection.model_fields["workflow_id"].annotation))
    assert "de_novo_design" in packs and model_registry.workflow_pack_dependencies("de_novo_design")
    WorkflowPackRequest(kind="workflow_pack", workflow_id="de_novo_design", preview_sha256="a" * 64)

    selection, refs, obj = pack
    monkeypatch.setattr(
        services.nextflow,
        "compile_workflow_provision_request",
        lambda *a, **kw: pytest.fail("input-free pack must not compile science"),
    )
    app = FastAPI()
    app.include_router(router, prefix="/api/execution-targets")
    controller = PreloadController(store)
    app.state.preload_controller = controller

    async def sessions():
        async with store() as session:
            yield session

    app.dependency_overrides[get_session] = sessions
    async with store() as session:
        before_jobs = list(await session.scalars(select(Job.id)))
    try:
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            catalog = (await client.get("/api/execution-targets/provision/catalog")).json()
            assert any(row.get("workflow_id") == selection.workflow_id and row["kind"] == "workflow_pack" for row in catalog)
            response = await client.post("/api/execution-targets/vast:1/provision/preview", json=selection.model_dump())
        assert response.status_code == 200, response.text
        body = response.json()
        assert body["selection"] == selection.model_dump()
        assert body["blockers"] == [] and body["estimates_complete"] and body["scientific_ready"] is False
        assert body["effective_params"] is None
        names = {row["name"] for row in body["artifacts"]}
        assert not any("/mmcif/" in name or "/search_database/" in name for name in names)
        assert next(row for row in body["artifacts"] if row["name"] == "weights/boltz/native.ckpt")["sha256"] == obj.parent.name
        async with store() as session:
            assert list(await session.scalars(select(Job.id))) == before_jobs
        assert not controller.tasks
    finally:
        await controller.close()


@pytest.mark.asyncio
async def test_one_action_installs_whole_binder_pack_without_job(store, binder_assets, local_transport, tmp_path):
    from fastapi import FastAPI
    from httpx import ASGITransport, AsyncClient
    from sqlalchemy import func, select
    from database import ExecutionTarget, Job, get_session
    from routers.execution_targets import router
    from services.remote_execution.preloading import PreloadController

    async with store() as session:
        before_jobs = await session.scalar(select(func.count()).select_from(Job))
        target = await session.get(ExecutionTarget, "vast:1")
        target.remote_root = str(tmp_path / "worker")
        await session.commit()
    app = FastAPI()
    app.include_router(router, prefix="/execution-targets")

    async def sessions():
        async with store() as session:
            yield session

    app.dependency_overrides[get_session] = sessions
    controller = PreloadController(store)
    app.state.preload_controller = controller
    try:
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            prefix = "/execution-targets/vast:1"
            preview = (await client.post(prefix + "/provision/preview", json=BINDER_SELECTION.model_dump())).json()
            assert preview["blockers"] == []
            response = await client.post(
                prefix + "/provision",
                json={**BINDER_SELECTION.model_dump(), "preview_sha256": preview["preview_sha256"]},
            )
            assert response.status_code == 202, response.text
            await settle(controller)
            inventory = (await client.get(prefix + "/artifact-inventory")).json()
            assert inventory is not None and inventory["state"] == "download_verified"
            assert inventory["artifacts"] == preview["artifacts"]
            assert sum(Path(path).suffix == ".sif" for path in local_transport[1]) == sum(
                row["name"].startswith("containers/") for row in preview["artifacts"]
            )
        async with store() as session:
            assert await session.scalar(select(func.count()).select_from(Job)) == before_jobs
    finally:
        await controller.close()
