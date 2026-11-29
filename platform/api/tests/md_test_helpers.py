"""Shared helpers for MD API tests and cross-domain integration tests."""
from __future__ import annotations

import asyncio
import hashlib
import json
import sys
from contextlib import asynccontextmanager
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from fastapi.testclient import TestClient

API_ROOT = Path(__file__).resolve().parents[1]
REPO_ROOT = API_ROOT.parent.parent
for _p in (str(API_ROOT), str(REPO_ROOT)):
    if _p not in sys.path:
        sys.path.insert(0, _p)

from component_runtime import SourceIdentity, canonical_bytes
from services import nextflow
from services.md import launch_contract
from services.md.chemistry_catalog import ChemistryCatalog, RuntimeProbeResult
from services.md.starting_structures import MdNativeLaunchIntent, compile_native_job_intent
from services.remote_execution.targets import selected_plan_target_resources
from scripts.lib.component_adapter import runtime_from_environment

CATALOG_DIR = API_ROOT / "config" / "md_chemistry_profiles"
ONE_AKI_FIXTURE = API_ROOT / "assets" / "md" / "admitted_structures" / "1AKI.pdb"
ONE_AKI_SHA256 = "c75d7a689617248cdd92dc6633531d2506fb9bef1e6e21e26c8f579ae6955abb"
GROMACS_SIF_SHA256 = "f997f2f11c695d417a0ee3256c65be01bdc58c371e89a3d2539a22e6c27fec95"
PREP_SIF_SHA256 = "5c0fdfcbb324a6df2f2c091d47f93606d2390075f12c902842fc73c16747bde1"
PROFILE_SHA256 = "a" * 64
CATALOG_DIGEST = "b" * 64


def ensemble() -> bytes:
    """Two-model minimal PDB ensemble fixture."""
    atom = "ATOM      7  CA AGLY A  12B      1.000   2.000   3.000  0.50 20.00           C  \n"
    second = atom.replace("   1.000", "   9.000")
    return ("MODEL        1\n" + atom + "ENDMDL\nMODEL        2\n" + second + "ENDMDL\nEND\n").encode()


def _request() -> dict[str, Any]:
    return {
        "schema": "bms.md.job.v3",
        "engine": "gromacs",
        "chemistry": {
            "profile_id": "amber_ff19sb_opc_protein_v1",
            "profile_sha256": "a" * 64,
            "assurance": "curated_profile",
        },
    }


def _catalog() -> ChemistryCatalog:
    return ChemistryCatalog(
        config_dir=CATALOG_DIR,
        probe=lambda: (
            RuntimeProbeResult(
                runtime_id="gromacs-2026.2",
                runtime_version="2026.2",
                available=True,
                asset_ids=frozenset({"amber19sb.ff", "amber99sb-ildn.ff"}),
                checked_at="2026-11-28T00:00:00Z",
                sif_sha256=GROMACS_SIF_SHA256,
            ),
            RuntimeProbeResult(
                runtime_id="md-preparation-v2",
                runtime_version="2",
                available=True,
                asset_ids=frozenset({
                    "amber/ff19SB",
                    "amber/OL15",
                    "water/opc",
                    "ions/opc-monovalent-pinned",
                }),
                checked_at="2026-11-28T00:00:00Z",
                sif_sha256=PREP_SIF_SHA256,
            ),
        ),
    )


def _settings() -> dict[str, Any]:
    return {
        "replicas": 1,
        "random_seed": 20260825,
        "padding_nm": 1.0,
        "salt_molar": 0.15,
        "neutralize": True,
        "temperature_k": 300.0,
        "pressure_bar": 1.0,
        "timestep_fs": 2.0,
        "minimization_steps": 50000,
        "nvt_ps": 100.0,
        "npt_ps": 100.0,
        "production_ns": 0.01,
        "trajectory_interval_ps": 1.0,
        "energy_interval_ps": 0.2,
        "checkpoint_interval_minutes": 15.0,
        "ntomp": 8,
    }


def _intent_payload(catalog: ChemistryCatalog | None = None, profile_id: str = "gmx_amber99sb_ildn_tip3p_smoke_v1") -> dict[str, Any]:
    cat = catalog or _catalog()
    view = cat.view()
    profile = view.get_profile(profile_id)
    assert profile is not None, f"missing profile {profile_id}"
    return {
        "schema_version": "bms.md.launch-intent.v1",
        "name": "Typed MD launch",
        "source_ref": {"kind": "managed_fixture", "id": "1aki-admitted-v1"},
        "expected_source_sha256": ONE_AKI_SHA256,
        "chemistry_profile_id": profile["id"],
        "chemistry_profile_sha256": profile["profile_sha256"],
        "catalog_digest": view.catalog_digest,
        "requested_settings": _settings(),
        "launch_context_id": None,
    }


def _native_files(root: Path) -> Path:
    root.mkdir(parents=True, exist_ok=True)
    for name, data in {
        "system.gro": b"inert non-protein coordinates with existing box\n",
        "system.top": b'#include "parts/surface.itp"\n[ system ]\nmixture\n',
        "parts/surface.itp": b"[ moleculetype ]\nSURF 3\n",
        "system.ndx": b"[ SURF ]\n1 2\n[ DNA ]\n3 4\n",
        "reference.gro": b"inert restraint reference\n",
        "system.tpr": b"inert compiled TPR bytes\x00\xff",
        "state.cpt": b"inert checkpoint bytes\x00\xff",
    }.items():
        path = root / name
        path.parent.mkdir(exist_ok=True)
        path.write_bytes(data)
    return root


def _native_intent(root: Path, *, compiled: bool = False) -> dict[str, Any]:
    return {
        "schema_version": "bms.md.launch-intent.v2",
        "name": "Native-system",
        "input": (
            {"kind": "compiled", "tpr": str(root / "system.tpr"), "checkpoint": str(root / "state.cpt")}
            if compiled
            else {
                "kind": "prepared",
                "coordinates": str(root / "system.gro"),
                "topology": str(root / "system.top"),
                "index": str(root / "system.ndx"),
                "restraint_reference": str(root / "reference.gro"),
            }
        ),
        "replicas": 12,
        "stages": [] if compiled else [{
            "name": "adsorption",
            "mdp": {
                "integrator": "md",
                "dt": 0.001,
                "nsteps": 500_000_001,
                "tcoupl": "v-rescale",
                "ref-t": "310 295",
                "tc-grps": "DNA SOL",
                "pcoupl": "no",
                "pbc": "xy",
                "constraints": "h-bonds",
                "define": "-DPOSRES",
                "freezegrps": "SURF",
                "freezedim": "Y Y Y",
                "pull": "yes",
                "pull-ncoords": 2,
                "pull-coord1-type": "umbrella",
                "pull-coord1-geometry": "distance",
                "pull-coord1-k": 1000,
                "pull-coord2-type": "constraint",
                "pull-coord2-k": 0,
                "userint1": 41,
                "nstxout-compressed": 0,
            },
        }],
        "analysis": {"selections": {"surface": "resname SURF"}},
    }


def _native(roots: dict[str, Path], monkeypatch: pytest.MonkeyPatch) -> tuple[Path, dict[str, Any]]:
    import model_registry

    monkeypatch.setattr(model_registry, "molecular_dynamics_feature_enabled", lambda: True)
    monkeypatch.setattr(
        launch_contract,
        "_bound_engine_runtime_identity",
        lambda: {"image_name": "gromacs-md-2026.2.sif", "sif_sha256": GROMACS_SIF_SHA256},
    )
    source = _native_files(roots["inputs"] / "system")
    second = source / "second.gro"
    second.write_bytes(b"inert second window start\n")
    intent = _native_intent(source)
    intent.update(
        replicas=2,
        windows=[
            {"id": "near", "mdp": {"adsorption": {"pull-coord1-init": 0, "gen-seed": 71}}},
            {"id": "far", "coordinates": str(second), "mdp": {"adsorption": {"pull-coord1-init": 2.5, "pull-coord2-k": 450, "gen-seed": 73}}},
        ],
    )
    spec = compile_native_job_intent(MdNativeLaunchIntent.model_validate(intent))
    identity = launch_contract.native_input_identity(spec)
    out = roots["results"] / "parent"
    params = launch_contract.materialize_md_job_spec(
        params={"md_job_spec": spec, "md_source_provenance": {"native_input_identity": identity}},
        job_id="parent",
        output_dir=out,
        resolve_runtime_path=lambda p: p,
    )
    return out, params


def _context(out: Path, params: dict[str, Any], monkeypatch: pytest.MonkeyPatch):
    invocation = nextflow.compile_nextflow_invocation(
        "molecular_dynamics",
        "simulate",
        params,
        str(out),
        job_id="parent",
        source_identity=SourceIdentity("a" * 40, "b" * 40),
        execution_context=nextflow.NativeCompilerExecutionContext(
            gpu_id=0, gpu_ids=(0,), anarcii_execution_mode="cpu"
        ),
    )
    invocation.materialize_inputs(out)
    assert invocation.execution_plan.complete
    resources = selected_plan_target_resources(
        SimpleNamespace(id="local"), invocation.execution_plan, gpu_ids=[0], scratch_bytes=0
    )
    resources.update(gpu_id=0, admission_required=False)
    job = SimpleNamespace(
        id="parent",
        root_job_id=None,
        model_id="molecular_dynamics",
        mode="simulate",
        params=params,
        provenance={},
        status="running",
        assigned_gpu=0,
        execution_target_id=None,
        child_output_dir=None,
    )
    path = out / "context.json"
    context = nextflow.component_launch_context(
        invocation,
        job,
        command=invocation.command,
        context_path=path,
        artifact_root=out,
        working_directory=out,
        attempt_id="fixture-attempt",
        target_id="local",
        lease_id="fixture-lease",
        resources=resources,
    )
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(canonical_bytes(context))
    monkeypatch.setenv("BMS_COMPONENT_CONTEXT", str(path))
    return invocation, context, runtime_from_environment(path)


def build_project_context_preview_store(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    *,
    catalog: ChemistryCatalog | None = None,
    profile_id: str = "gmx_amber99sb_ildn_tip3p_smoke_v1",
):
    """Generator yielding an isolated SQLite core + experiment store with a valid MD Project context."""
    import main
    from database import Base, Design, Job, get_session
    from experiment_models import (
        ExperimentAggregateHead,
        ExperimentBase,
        ExperimentLaunchContext,
        ExperimentOperationalReceipt,
        ExperimentResource,
        ExperimentRevision,
        ExperimentRunAttempt,
        ExperimentRunGroup,
        ExperimentValidation,
        ExperimentWorkflowPreparation,
        ExperimentWorkflowRun,
    )
    from routers import molecular_dynamics
    from services.md import native_launch, starting_structures
    from services.resource_usage_evidence import build_resource_admission_handoff
    from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

    cat = catalog or _catalog()
    view = cat.view()
    profile = view.get_profile(profile_id)
    assert profile is not None

    core_engine = create_async_engine(f"sqlite+aiosqlite:///{tmp_path / 'core.db'}")
    experiment_engine = create_async_engine(f"sqlite+aiosqlite:///{tmp_path / 'experiments.db'}")
    core_sessions = async_sessionmaker(core_engine, expire_on_commit=False)
    experiment_sessions = async_sessionmaker(experiment_engine, expire_on_commit=False)
    results_root = tmp_path / "results"
    results_root.mkdir()
    for variable, root in {
        "BMS_DATA": tmp_path / "data",
        "BMS_RESULTS_DIR": results_root,
        "BMS_WORK": tmp_path / "work",
        "BMS_STATE_DIR": tmp_path / "state",
        "BMS_SCHEDULER_STATE_DIR": tmp_path / "scheduler",
        "BMS_MSA_CACHE": tmp_path / "cache" / "msa",
        "BMS_SABDAB_CACHE": tmp_path / "cache" / "sabdab",
    }.items():
        root.mkdir(parents=True, exist_ok=True)
        monkeypatch.setenv(variable, str(root))

    structure_path = results_root / "project-design.pdb"
    structure_path.write_bytes(ONE_AKI_FIXTURE.read_bytes())
    expected_design_id = "22222222-2222-4222-8222-222222222222"
    other_design_id = "33333333-3333-4333-8333-333333333333"
    producer_job_id = "11111111-1111-4111-8111-111111111111"
    ids = {
        "project": "project:md-preview",
        "global": "global-experiment:md-preview",
        "domain": "domain-experiment:md-preview",
        "domain_revision": "revision:md-domain",
        "workflow": "workflow:md-preview",
        "workflow_revision": "revision:md-workflow",
        "preparation": "preparation:md-preview",
        "validation": "validation:md-preview",
        "run_group": "run-group:md-preview",
        "run": "run:md-preview",
        "attempt": "attempt:md-preview",
        "plan": "plan:md-preview",
        "admission": "admission:md-preview",
        "context": "launch-context:md-preview",
    }
    prepared_md_authority = {
        "schema_version": "bms.md.launch-intent.v1",
        "source_ref": {"kind": "design", "id": expected_design_id},
        "expected_source_sha256": ONE_AKI_SHA256,
        "chemistry_profile_id": profile["id"],
        "chemistry_profile_sha256": profile["profile_sha256"],
        "catalog_digest": view.catalog_digest,
        "requested_settings": _settings(),
    }
    workflow_payload = {
        "schema": "bms.workflow.generic.v1",
        "workflow_family": "typed_core_job",
        "contract_version": "1",
        "adapter_id": "molecular-dynamics.v2",
        "nodes": [{"id": "main", "kind": "scheduler_job", "required": True}],
        "edges": [],
        "parameters": {},
        "scheduler": {
            "name": "Prepared MD",
            "model_id": "molecular_dynamics",
            "mode": "simulate",
            "params": prepared_md_authority,
        },
    }
    canonical = lambda value: json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=True)
    input_authority = {
        "schema": "bms.preparation-input-authority.v1",
        "workflow_revision_id": ids["workflow_revision"],
        "project_id": ids["project"],
        "global_experiment_id": ids["global"],
        "domain_id": ids["domain"],
        "dataset_inputs": [],
        "receipt_contracts": [],
        "receipt_contracts_sha256": hashlib.sha256(canonical([]).encode()).hexdigest(),
        "workflow_source_receipts": [],
    }
    normalized_request = {
        "workflow_revision_id": ids["workflow_revision"],
        "input_dataset_revision_ids": [],
        "input_authority": input_authority,
        "workflow": workflow_payload,
    }
    normalized_json = canonical(normalized_request)
    normalized_sha = hashlib.sha256(normalized_json.encode("utf-8")).hexdigest()
    validation_json = canonical({
        "schema": "bms.experiment.validation.v1",
        "status": "valid",
        "workflow_revision_id": ids["workflow_revision"],
        "normalized_request_sha256": normalized_sha,
        "input_authority_sha256": hashlib.sha256(canonical(input_authority).encode()).hexdigest(),
    })
    validation_sha = hashlib.sha256(validation_json.encode("utf-8")).hexdigest()
    issued_at = "2026-08-25T12:00:00Z"
    scheduler_job_id = "44444444-4444-5444-8444-444444444444"
    source_revision = "1" * 40
    source_tree = "2" * 40
    admission_handoff = build_resource_admission_handoff(
        admission_id=ids["admission"],
        run_attempt_id=ids["attempt"],
        canonical_job_id=scheduler_job_id,
        preparation_id=ids["preparation"],
        cpu_threads=1,
        dram_bytes=1024**3,
        gpu_index=None,
        gpu_uuid=None,
        policy_source="project-scheduler",
        policy_version="bms.resource-admission-policy.v1",
        owner="project-manager",
        lease_token="md-preview-admission-lease",
        source_revision=source_revision,
        source_tree=source_tree,
    )
    admission_receipt = canonical({
        "schema": "bms.resource-admission-authority.v1",
        "admission_id": ids["admission"],
        "run_attempt_id": ids["attempt"],
        "canonical_job_id": scheduler_job_id,
        "preparation_id": ids["preparation"],
        "source_revision": source_revision,
        "source_tree": source_tree,
        "handoff_sha256": admission_handoff["handoff_sha256"],
    })

    async def prepare() -> None:
        async with core_engine.begin() as connection:
            await connection.run_sync(Base.metadata.create_all)
        async with experiment_engine.begin() as connection:
            await connection.run_sync(ExperimentBase.metadata.create_all)
        async with core_sessions() as session:
            session.add(Job(
                id=producer_job_id, name="Project structure prediction", status="completed",
                queue_status="completed", model_id="boltz2", mode="predict", params={},
                output_dir=str(results_root),
            ))
            session.add_all([
                Design(id=expected_design_id, job_id=producer_job_id, name="prepared-design", pdb_path=str(structure_path)),
                Design(id=other_design_id, job_id=producer_job_id, name="other-design", pdb_path=str(structure_path)),
            ])
            await session.commit()
        async with experiment_sessions() as session:
            resource_kinds = {
                ids["project"]: "workspace", ids["global"]: "experiment", ids["domain"]: "domain_experiment",
                ids["domain_revision"]: "revision", ids["workflow"]: "workflow", ids["workflow_revision"]: "revision",
                ids["preparation"]: "preparation", ids["validation"]: "validation", ids["run_group"]: "run_group",
                ids["run"]: "workflow_run", ids["attempt"]: "run_attempt", ids["plan"]: "plan",
            }
            session.add_all([
                ExperimentResource(
                    id=rid, kind=kind,
                    workspace_id=None if rid == ids["project"] else ids["project"],
                    lifecycle_owner_id=None, created_at=issued_at,
                )
                for rid, kind in resource_kinds.items()
            ])
            session.add_all([
                ExperimentAggregateHead(aggregate_id=ids["project"], aggregate_kind="workspace", workspace_id=ids["project"], parent_id=None, current_revision_id=None, head_generation=1, lifecycle_state="active", display_name="MD project", description=""),
                ExperimentAggregateHead(aggregate_id=ids["global"], aggregate_kind="experiment", workspace_id=ids["project"], parent_id=ids["project"], current_revision_id=None, head_generation=1, lifecycle_state="active", display_name="MD global experiment", description=""),
                ExperimentAggregateHead(aggregate_id=ids["domain"], aggregate_kind="domain_experiment", workspace_id=ids["project"], parent_id=ids["global"], current_revision_id=ids["domain_revision"], head_generation=1, lifecycle_state="active", display_name="MD domain", description=""),
                ExperimentAggregateHead(aggregate_id=ids["workflow"], aggregate_kind="workflow", workspace_id=ids["project"], parent_id=ids["domain"], current_revision_id=ids["workflow_revision"], head_generation=1, lifecycle_state="active", display_name="MD workflow", description=""),
            ])
            session.add_all([
                ExperimentRevision(
                    resource_id=ids["domain_revision"], subject_id=ids["domain"], revision_number=1,
                    schema_name="bms.domain.in_silico.v1", schema_version="1",
                    canonical_payload=canonical({"domain_kind": "protein_in_silico"}),
                    payload_sha256=hashlib.sha256(canonical({"domain_kind": "protein_in_silico"}).encode()).hexdigest(),
                    dependency_graph_sha256="e" * 64,
                ),
                ExperimentRevision(
                    resource_id=ids["workflow_revision"], subject_id=ids["workflow"], revision_number=1,
                    schema_name="bms.workflow.generic.v1", schema_version="1",
                    canonical_payload=canonical(workflow_payload),
                    payload_sha256=hashlib.sha256(canonical(workflow_payload).encode()).hexdigest(),
                    dependency_graph_sha256="0" * 64,
                ),
            ])
            session.add(ExperimentWorkflowPreparation(
                resource_id=ids["preparation"], workspace_id=ids["project"],
                workflow_revision_id=ids["workflow_revision"], normalized_request_json=normalized_json,
                normalized_request_sha256=normalized_sha, scheduler_payload_json=canonical(workflow_payload["scheduler"]),
                validation_status="valid", validation_receipt_json=validation_json,
                validation_resource_id=ids["validation"], expected_cardinality=1,
                created_at=issued_at, prepared_at=issued_at,
            ))
            session.add(ExperimentValidation(
                resource_id=ids["validation"], subject_resource_id=ids["preparation"],
                validator_name="global-workflow-contract", validator_version="v2", outcome="valid",
                input_graph_sha256="0" * 64, receipt_json=validation_json, receipt_sha256=validation_sha,
                created_at=issued_at,
            ))
            session.add(ExperimentRunGroup(
                resource_id=ids["run_group"], workspace_id=ids["project"],
                launch_idempotency_key="md-preview", request_sha256=normalized_sha,
                state="dispatch_pending", generation=1, created_at=issued_at, updated_at=issued_at,
            ))
            session.add(ExperimentWorkflowRun(
                resource_id=ids["run"], workspace_id=ids["project"], run_group_id=ids["run_group"],
                preparation_id=ids["preparation"], node_id="main", requiredness="required",
                state="dispatch_pending", generation=1, created_at=issued_at,
            ))
            session.add(ExperimentRunAttempt(
                resource_id=ids["attempt"], workspace_id=ids["project"], workflow_run_id=ids["run"],
                preparation_id=ids["preparation"], attempt_number=1, scheduler_job_id=scheduler_job_id,
                state="pending", created_at=issued_at,
            ))
            session.add(ExperimentOperationalReceipt(
                receipt_id=f"resource-admission:{ids['admission']}", operation_kind="resource_admission",
                workspace_id=ids["project"], native_identity=scheduler_job_id, state="sealed",
                receipt_json=admission_receipt,
                receipt_sha256=hashlib.sha256(admission_receipt.encode()).hexdigest(),
                source_revision=source_revision, occurred_at=issued_at, verified_at=issued_at,
            ))
            session.add(ExperimentLaunchContext(
                launch_context_id=ids["context"], project_id=ids["project"],
                global_experiment_id=ids["global"], domain_experiment_id=ids["domain"],
                workflow_id=ids["workflow"], workflow_revision_id=ids["workflow_revision"],
                preparation_id=ids["preparation"], run_attempt_id=ids["attempt"],
                contract_version="2", normalized_request_sha256=normalized_sha,
                validation_receipt_id=ids["validation"], validation_receipt_sha256=validation_sha,
                source_receipt_id=ids["workflow_revision"],
                return_uri=f"/projects/{ids['project']}?focus={ids['global']}&selected=domain_experiment:{ids['domain']}",
                state="reserved", issued_at=issued_at, expires_at="2099-08-25T12:15:00Z",
            ))
            await session.commit()

    asyncio.run(prepare())

    async def override_core_session():
        async with core_sessions() as session:
            yield session

    @asynccontextmanager
    async def override_experiment_session():
        async with experiment_sessions() as session:
            yield session

    monkeypatch.setattr(molecular_dynamics, "get_chemistry_catalog", lambda: cat)
    monkeypatch.setattr(native_launch, "get_chemistry_catalog", lambda: cat)
    monkeypatch.setattr(launch_contract, "get_chemistry_catalog", lambda: cat)
    monkeypatch.setattr(molecular_dynamics, "experiment_session_factory", override_experiment_session, raising=False)
    monkeypatch.setattr(native_launch, "experiment_session_factory", override_experiment_session, raising=False)
    monkeypatch.setattr(starting_structures, "get_allowed_roots", lambda: {"results": results_root})
    main.app.dependency_overrides[get_session] = override_core_session
    test_client = TestClient(main.app)
    try:
        yield {
            "client": test_client,
            "experiment_sessions": experiment_sessions,
            "core_sessions": core_sessions,
            "ids": ids,
            "expected_design_id": expected_design_id,
            "other_design_id": other_design_id,
            "results_root": results_root,
            "scheduler_job_id": scheduler_job_id,
            "catalog": cat,
        }
    finally:
        test_client.close()
        main.app.dependency_overrides.pop(get_session, None)
        asyncio.run(core_engine.dispose())
        asyncio.run(experiment_engine.dispose())
