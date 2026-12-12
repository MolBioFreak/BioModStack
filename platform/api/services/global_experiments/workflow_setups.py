"""Project-owned workflow setup contexts preceding immutable launch authority."""

from __future__ import annotations

import copy
import json
import uuid
from datetime import datetime, timezone
from typing import Any, Literal
from urllib.parse import quote

from jsonschema import Draft202012Validator
from jsonschema.exceptions import SchemaError, ValidationError as JsonSchemaValidationError
from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession

from experiment_models import (
    ExperimentAggregateHead,
    ExperimentIdempotencyClaim,
    ExperimentResource,
    ExperimentRevision,
    ExperimentWorkflowSetupContext,
)
from experiment_services import (
    IdempotencyConflict,
    NotFound,
    RevisionConflict,
    ValidationFailure,
    canonical_json,
    create_domain_experiment,
    create_global_experiment,
    create_workflow,
    dump_compact_experiment_json,
    load_experiment_json,
    sha256_text,
    verify_experiment_json_digest,
)
from services.global_experiments.launch_contexts import create_prepared_launch_context
from services.family_msa_project_capabilities import family_msa_capability
from services.protein_project_capabilities import (
    ProteinProjectCapabilityError,
    protein_capability_record,
    protein_parameter_schema,
    protein_setup_parameter_schema,
)

RelationshipKind = Literal["primary", "follow_up"]


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _request_digest(payload: dict[str, Any]) -> str:
    return sha256_text(canonical_json(payload))


def _return_uri(row: ExperimentWorkflowSetupContext) -> str:
    selected = quote(f"domain_experiment:{row.domain_experiment_id}", safe="")
    return f"/projects/{row.project_id}?focus={row.global_experiment_id}&selected={selected}"


def _document(row: ExperimentWorkflowSetupContext) -> dict[str, Any]:
    document: dict[str, Any] = {
        "schema": "bms.project-workflow-setup.create-response.v1",
        "setup_context_id": row.setup_context_id,
        "project_id": row.project_id,
        "global_experiment_id": row.global_experiment_id,
        "domain_experiment_id": row.domain_experiment_id,

        "relationship_kind": row.relationship_kind,
        "capability_id": row.capability_id,
        "state": row.lifecycle_state,
        "validation_state": row.validation_state,
        "generation": row.generation,
        "setup_destination": row.setup_destination,
        "return_uri": _return_uri(row),
    }
    return document


async def _detailed_document(
    session: AsyncSession, row: ExperimentWorkflowSetupContext
) -> dict[str, Any]:
    project = await session.get(ExperimentAggregateHead, row.project_id)
    experiment = await session.get(ExperimentAggregateHead, row.global_experiment_id)
    contract = load_experiment_json(row.capability_contract_json)
    capability = contract["capability"]
    draft = load_experiment_json(row.draft_json)
    if contract["parameter_schema"].get("x-bms-native-editor-draft") or (
        "editor_state" in draft and protein_setup_parameter_schema(row.capability_id).get("x-bms-native-editor-draft")
    ):
        draft = {**draft.get("editor_state", {}), **{
            key: draft[key] for key in ("native_job_request",) if key in draft
        }}
    return {
        **_document(row),
        "schema": "bms.project-workflow-setup.detail.v1",
        "project_label": project.display_name if project is not None else row.project_id,
        "experiment_label": experiment.display_name if experiment is not None else row.global_experiment_id,
        "workflow_label": capability["label"],
        "draft": draft,
        "field_errors": {},
        "diagnostics": {
            "workflow_id": row.workflow_id,
            "draft_sha256": row.draft_sha256,
            "capability_contract_sha256": row.capability_contract_sha256,
            "created_at": row.created_at,
            "updated_at": row.updated_at,
            "submitted_at": row.submitted_at,
            "deleted_at": row.deleted_at,
        },
    }


async def _project(session: AsyncSession, project_id: str) -> ExperimentAggregateHead:
    project = await session.get(ExperimentAggregateHead, project_id)
    if project is None or project.aggregate_kind != "workspace":
        raise NotFound("Project not found")
    return project


async def _owned_setup(
    session: AsyncSession, project_id: str, setup_context_id: str
) -> ExperimentWorkflowSetupContext:
    row = await session.get(ExperimentWorkflowSetupContext, setup_context_id)
    if row is None:
        raise NotFound("Workflow setup context not found")
    if row.project_id != project_id:
        raise ValidationFailure("Workflow setup context is not owned by this Project")
    return row


async def _replay(
    session: AsyncSession,
    *,
    scope: str,
    key: str,
    request_sha256: str,
) -> dict[str, Any] | None:
    claim = await session.get(ExperimentIdempotencyClaim, (scope, key))
    if claim is None:
        return None
    if claim.request_sha256 != request_sha256:
        raise IdempotencyConflict("idempotency key was already used with a different request")
    return load_experiment_json(claim.response_json)


async def _claim(
    session: AsyncSession,
    *,
    scope: str,
    key: str,
    request_sha256: str,
    result_resource_id: str,
    response: dict[str, Any],
) -> None:
    session.add(
        ExperimentIdempotencyClaim(
            scope=scope,
            idempotency_key=key,
            request_sha256=request_sha256,
            result_resource_id=result_resource_id,
            response_json=dump_compact_experiment_json(response),
            created_at=_now(),
        )
    )
    await session.flush()


def _capability_contract(capability_id: str) -> tuple[dict[str, Any], str, str]:
    alignment = family_msa_capability(capability_id)
    if alignment is not None:
        capability, parameter_schema = alignment
        return ({"schema": "bms.project-workflow-setup-capability.v1", "capability": capability,
                 "parameter_schema": parameter_schema}, capability["project_setup_adapter_id"],
                capability["safe_setup_destination"])
    try:
        capability = protein_capability_record(capability_id)
        parameter_schema = protein_parameter_schema(capability_id)
    except ProteinProjectCapabilityError as exc:
        raise ValidationFailure(str(exc)) from exc
    if capability.get("project_setup_state") != "ready":
        raise ValidationFailure("Protein capability is not ready for Project workflow setup")
    adapter_id = capability.get("project_setup_adapter_id")
    destination = capability.get("safe_setup_destination")
    if not isinstance(adapter_id, str) or not adapter_id or not isinstance(destination, str):
        raise ValidationFailure("Project workflow setup adapter authority is incomplete")
    contract = {
        "schema": "bms.project-workflow-setup-capability.v1",
        "capability": capability,
        "parameter_schema": parameter_schema,
    }
    return contract, adapter_id, destination


def _global_payload(name: str, objective: str, domain_kind: str = "protein_in_silico") -> dict[str, Any]:
    return {
        "schema": "bms.global-experiment.v1",
        "name": name,
        "objective": objective,
        "scientific_question": objective,
        "description": objective,
        "status": "active",
        "priority": "normal",
        "success_criteria": ["Complete the configured primary workflow" if domain_kind == "ngs_molbio" else "Complete the configured primary Protein workflow"],
    }


def _domain_payload(
    name: str, objective: str, capability_id: str, experiment_mode: str, domain_kind: str
) -> dict[str, Any]:
    if domain_kind == "ngs_molbio":
        return {"schema": "bms.domain-experiment.v1", "domain_kind": domain_kind,
                "domain_contract_version": "1", "name": name, "objective": objective,
                "status": "active", "source_receipt_ids": [], "dataset_ids": [],
                "domain_payload": {"schema": "bms.ngs-molbio-experiment.v1"}}
    return {
        "schema": "bms.domain-experiment.v1",
        "domain_kind": "protein_in_silico",
        "domain_contract_version": "1",
        "name": name,
        "objective": objective,
        "status": "active",
        "source_receipt_ids": [],
        "dataset_ids": [],
        "domain_payload": {
            "schema": "bms.protein-in-silico-experiment.v1",
            "experiment_mode": experiment_mode,
            "targets": [],
            "scientific_objective": objective,
            "design_constraints": [],
            "planned_capabilities": [capability_id],
            "comparison_groups": [],
            "validation_strategy": [],
        },
    }


def _materialize_draft(schema: dict[str, Any], supplied: dict[str, Any]) -> tuple[dict[str, Any], str]:
    if not isinstance(supplied, dict):
        raise ValidationFailure("workflow setup draft must be an object")
    if schema.get("x-bms-native-editor-draft"):
        # UI/source metadata is durable editor state, never native parameters.
        request_key = "native_job_request"
        if "editor_state" not in supplied:
            editor = {key: value for key, value in supplied.items() if key != request_key}
            if not supplied:
                editor = copy.deepcopy(schema["properties"]["editor_state"].get("default", {}))
            supplied = {"editor_state": editor,
                        **({request_key: supplied[request_key]} if request_key in supplied else {})}
        if supplied.get("native_job_request") is not None:
            from schemas import JobCreate
            try:
                JobCreate.model_validate(supplied["native_job_request"])
            except ValueError as exc:
                raise ValidationFailure(str(exc)) from exc
    properties = schema.get("properties")
    if not isinstance(properties, dict):
        raise ValidationFailure("workflow setup parameter schema is unavailable")
    unknown = sorted(set(supplied) - set(properties))
    if unknown:
        raise ValidationFailure(f"workflow setup draft contains unknown fields: {', '.join(unknown)}")
    materialized: dict[str, Any] = {}
    for name, field_schema in properties.items():
        if not isinstance(field_schema, dict):
            raise ValidationFailure("workflow setup parameter schema is malformed")
        if "const" in field_schema:
            materialized[name] = copy.deepcopy(field_schema["const"])
        elif name in supplied:
            materialized[name] = copy.deepcopy(supplied[name])
        elif "default" in field_schema:
            materialized[name] = copy.deepcopy(field_schema["default"])
    for name, value in supplied.items():
        field_schema = properties[name]
        if "const" in field_schema and value != field_schema["const"]:
            raise ValidationFailure(f"workflow setup field {name} is server-owned")
        materialized[name] = copy.deepcopy(value)
    required = schema.get("required") or []
    missing = [name for name in required if name not in materialized
               or (schema.get("x-bms-native-editor-draft") and name == "native_job_request"
                   and materialized[name] is None)]
    if missing:
        return materialized, "incomplete"
    try:
        Draft202012Validator(schema).validate(materialized)
    except (JsonSchemaValidationError, SchemaError) as exc:
        raise ValidationFailure(f"workflow setup draft is invalid: {exc.message}") from exc
    if schema.get("x-bms-executable-authority") == "dedicated_conformational_mapping_api":
        from experiment_services import _cm_submission_source_ids
        from services.conformational_mapping.bioemu2_contract import (
            BIOEMU2_BACKEND,
            BioEmu2ContractError,
            normalize_cm_bioemu2_settings,
        )
        from services.conformational_mapping.submission import SubmitRequest
        req = materialized.get("request")
        if not isinstance(req, dict):
            raise ValidationFailure("workflow setup draft request must be an object")
        try:
            validated = SubmitRequest.model_validate(req)
        except ValueError as exc:
            raise ValidationFailure(f"workflow setup draft is invalid: {exc}") from exc
        if validated.backend != materialized.get("backend"):
            raise ValidationFailure("workflow setup draft backend disagrees with request backend")
        if validated.backend == BIOEMU2_BACKEND:
            raw_bioemu2 = req.get("bioemu2")
            raw_prop = raw_bioemu2.get("propagation") if isinstance(raw_bioemu2, dict) else None
            if isinstance(raw_prop, dict) and raw_prop.get("x0_sources") not in (None, []):
                raise ValidationFailure(
                    "bioemu2.propagation.x0_sources is server-owned; supply registered_x0_artifact_ids instead"
                )
            try:
                normalize_cm_bioemu2_settings(raw_bioemu2, require_x0_sources=False)
            except BioEmu2ContractError as exc:
                raise ValidationFailure(f"workflow setup draft is invalid: {exc}") from exc
        _cm_submission_source_ids(req)
    return materialized, "ready"


def _cm_expected_cardinality(cm_request: dict[str, Any]) -> int:
    from services.conformational_mapping.bioemu2_contract import (
        BIOEMU2_BACKEND,
        is_bioemu2_propagation_settings,
    )
    backend = str(cm_request.get("backend") or "")
    seeds = max(1, len(cm_request.get("ordered_seeds") or []))
    samples = max(1, int(cm_request.get("samples_per_seed") or 1))
    if backend == BIOEMU2_BACKEND:
        bioemu2 = cm_request.get("bioemu2")
        if isinstance(bioemu2, dict) and is_bioemu2_propagation_settings(bioemu2):
            x0_count = max(1, len(cm_request.get("registered_x0_artifact_ids") or []))
            prop = bioemu2.get("propagation") if isinstance(bioemu2.get("propagation"), dict) else {}
            steps_mult = (int(prop.get("rollout_steps") or 1) + 1) if prop.get("propagation_mode") == "rollout" else 1
            return max(1, x0_count * seeds * samples * steps_mult)
        return max(1, seeds * samples)
    if backend == "confornets":
        cn = cm_request.get("confornets") if isinstance(cm_request.get("confornets"), dict) else {}
        task = cn.get("task")
        if task == "diversity" and cn.get("output_count"):
            return max(1, int(cn["output_count"]))
        runs = 1 if task == "transfer" else max(1, int(cn.get("runs") or 1))
        saved_steps = max(1, len(cn.get("saved_steps") or [])) if task == "diversity" else 1
        networks = max(1, int(cn.get("confornet_count") or 1)) if task == "diversity" else 1
        refs = max(1, len(cm_request.get("registered_reference_ids") or [])) if task == "mse" else 1
        cn_samples = max(1, int(cn.get("samples") or samples))
        return max(1, refs * runs * saved_steps * networks * cn_samples)
    return max(1, seeds * samples)


async def create_workflow_setup(
    session: AsyncSession,
    *,
    project_id: str,
    relationship_kind: RelationshipKind,
    global_experiment_id: str | None,
    experiment_name: str | None,
    experiment_objective: str | None,
    domain_kind: str,
    capability_id: str,
    idempotency_key: str,
) -> dict[str, Any]:
    request = {
        "schema": "bms.project-workflow-setup.create.v1",
        "project_id": project_id,
        "relationship_kind": relationship_kind,
        "global_experiment_id": global_experiment_id,
        "experiment_name": experiment_name,
        "experiment_objective": experiment_objective,
        "domain_kind": domain_kind,
        "capability_id": capability_id,
    }
    request_sha256 = _request_digest(request)
    scope = f"workflow-setup:create:{project_id}"
    replay = await _replay(session, scope=scope, key=idempotency_key, request_sha256=request_sha256)
    if replay is not None:
        return replay
    await _project(session, project_id)
    if relationship_kind not in {"primary", "follow_up"}:
        raise ValidationFailure("relationship_kind must be primary or follow_up")
    contract, _adapter_id, destination = _capability_contract(capability_id)
    if domain_kind != contract["capability"].get("domain_kind", "protein_in_silico"):
        raise ValidationFailure("Project workflow setup capability does not belong to this domain")
    if relationship_kind == "primary":
        if global_experiment_id is not None:
            raise ValidationFailure("primary workflow setup cannot select an existing Global Experiment")
        if not str(experiment_name or "").strip() or not str(experiment_objective or "").strip():
            raise ValidationFailure("primary workflow setup requires experiment name and objective")
        global_head = await create_global_experiment(
            session, project_id, _global_payload(str(experiment_name).strip(), str(experiment_objective).strip(), domain_kind)
        )
    else:
        if experiment_name is not None or experiment_objective is not None:
            raise ValidationFailure("follow-up workflow setup reuses its Global Experiment metadata")
        global_head = await session.get(ExperimentAggregateHead, global_experiment_id or "")
        if (
            global_head is None
            or global_head.aggregate_kind != "experiment"
            or global_head.workspace_id != project_id
            or global_head.parent_id != project_id
        ):
            raise ValidationFailure("Global Experiment is not owned by this Project")
    objective = str(experiment_objective or global_head.description or global_head.display_name)
    capability = contract["capability"]
    family = (capability.get("product_taxonomy") or {}).get("family")
    experiment_mode = (
        "prediction"
        if family == "structure_prediction"
        else "exploration"
    )
    domain = await create_domain_experiment(
        session,
        project_id,
        global_head.aggregate_id,
        _domain_payload(
            f"{global_head.display_name} — {capability_id}",
            objective,
            capability_id,
            experiment_mode,
            domain_kind,
        ),
    )
    workflow = await create_workflow(
        session,
        project_id,
        f"{global_head.display_name} — {capability['label']}",
        capability_id,
        experiment_id=domain.aggregate_id,
    )
    setup_context_id = f"workflow-setup:{uuid.uuid4()}"
    timestamp = _now()
    contract_json = dump_compact_experiment_json(contract)
    initial_draft, initial_validation_state = _materialize_draft(contract["parameter_schema"], {})
    initial_draft_json = dump_compact_experiment_json(initial_draft)
    session.add(
        ExperimentResource(
            id=setup_context_id,
            kind="workflow_setup_context",
            workspace_id=project_id,
            lifecycle_owner_id=workflow.aggregate_id,
            created_at=timestamp,
        )
    )
    await session.flush()
    row = ExperimentWorkflowSetupContext(
        setup_context_id=setup_context_id,
        project_id=project_id,
        global_experiment_id=global_head.aggregate_id,
        domain_experiment_id=domain.aggregate_id,
        workflow_id=workflow.aggregate_id,
        relationship_kind=relationship_kind,
        capability_id=capability_id,
        capability_contract_json=contract_json,
        capability_contract_sha256=sha256_text(contract_json),
        setup_destination=destination,
        draft_json=initial_draft_json,
        draft_sha256=sha256_text(initial_draft_json),
        generation=0,
        validation_state=initial_validation_state,
        lifecycle_state="open",
        created_at=timestamp,
        updated_at=timestamp,
    )
    session.add(row)
    await session.flush()
    response = _document(row)
    await _claim(
        session,
        scope=scope,
        key=idempotency_key,
        request_sha256=request_sha256,
        result_resource_id=setup_context_id,
        response=response,
    )
    return response


async def get_workflow_setup(
    session: AsyncSession,
    *,
    project_id: str,
    setup_context_id: str,
) -> dict[str, Any]:
    await _project(session, project_id)
    return await _detailed_document(
        session, await _owned_setup(session, project_id, setup_context_id)
    )


async def save_workflow_setup_draft(
    session: AsyncSession,
    *,
    project_id: str,
    setup_context_id: str,
    draft: dict[str, Any],
    expected_generation: int,
    idempotency_key: str,
) -> dict[str, Any]:
    request = {"draft": draft, "expected_generation": expected_generation}
    request_sha256 = _request_digest(request)
    scope = f"workflow-setup:save:{project_id}:{setup_context_id}"
    replay = await _replay(session, scope=scope, key=idempotency_key, request_sha256=request_sha256)
    if replay is not None:
        return replay
    row = await _owned_setup(session, project_id, setup_context_id)
    if row.lifecycle_state == "deleted":
        raise ValidationFailure("a deleted workflow setup cannot be edited")
    if row.generation != expected_generation:
        raise RevisionConflict(
            f"workflow setup generation conflict: expected {expected_generation}, current {row.generation}"
        )
    if not verify_experiment_json_digest(row.capability_contract_json, row.capability_contract_sha256):
        raise ValidationFailure("workflow setup capability contract digest mismatch")
    contract = load_experiment_json(row.capability_contract_json)
    # Editor storage is separate from the immutable scientific capability
    # contract. Legacy flat drafts still use their original strict schema.
    draft_schema = contract['parameter_schema']
    if 'editor_state' in draft and not draft_schema.get('x-bms-native-editor-draft'):
        draft_schema = protein_setup_parameter_schema(row.capability_id)
    materialized, validation_state = _materialize_draft(draft_schema, draft)
    row.draft_json = dump_compact_experiment_json(materialized)
    row.draft_sha256 = sha256_text(row.draft_json)
    row.generation += 1
    row.validation_state = validation_state
    row.updated_at = _now()
    await session.flush()
    response = await _detailed_document(session, row)
    await _claim(
        session, scope=scope, key=idempotency_key, request_sha256=request_sha256,
        result_resource_id=row.setup_context_id, response=response,
    )
    return response


async def prepare_workflow_setup_launch(
    session: AsyncSession,
    *,
    core_session: AsyncSession | None = None,
    project_id: str,
    setup_context_id: str,
    expected_generation: int,
    idempotency_key: str,
) -> dict[str, Any]:
    request = {"expected_generation": expected_generation}
    request_sha256 = _request_digest(request)
    scope = f"workflow-setup:prepare:{project_id}:{setup_context_id}"
    replay = await _replay(session, scope=scope, key=idempotency_key, request_sha256=request_sha256)
    if replay is not None:
        return replay
    row = await _owned_setup(session, project_id, setup_context_id)
    if row.lifecycle_state == "deleted" or row.validation_state != "ready":
        raise ValidationFailure("workflow setup must be active and ready before preparation")
    if row.generation != expected_generation:
        raise RevisionConflict(
            f"workflow setup generation conflict: expected {expected_generation}, current {row.generation}"
        )
    # Hold the existing setup generation through preparation. A cached ORM row
    # must not authorize freezing an older draft after another editor saved it.
    guarded = await session.execute(
        update(ExperimentWorkflowSetupContext).where(
            ExperimentWorkflowSetupContext.setup_context_id == setup_context_id,
            ExperimentWorkflowSetupContext.project_id == project_id,
            ExperimentWorkflowSetupContext.generation == expected_generation,
            ExperimentWorkflowSetupContext.lifecycle_state != "deleted",
            ExperimentWorkflowSetupContext.validation_state == "ready",
        ).values(generation=expected_generation).execution_options(synchronize_session=False)
    )
    if guarded.rowcount != 1:
        await session.refresh(row)
        raise RevisionConflict(
            f"workflow setup generation conflict: expected {expected_generation}, current {row.generation}"
        )
    workflow = await session.get(ExperimentAggregateHead, row.workflow_id)
    if workflow is None or workflow.workspace_id != project_id or workflow.parent_id != row.domain_experiment_id:
        raise ValidationFailure("workflow setup ownership authority is invalid")
    from experiment_services import (
        initial_workflow_plan_payload, persist_workflow_plan_authority,
        prepare_workflow, protein_setup_launch_authority,
        save_workflow_draft, save_workflow_revision,
    )
    from experiment_models import ExperimentWorkflowDraft

    domain = await session.get(ExperimentAggregateHead, row.domain_experiment_id)
    stored_draft = load_experiment_json(row.draft_json)
    native = load_experiment_json(row.capability_contract_json)["parameter_schema"].get("x-bms-native-editor-draft") or (
        "editor_state" in stored_draft and protein_setup_parameter_schema(row.capability_id).get("x-bms-native-editor-draft")
    )
    native_request = stored_draft.get("native_job_request") if native else None
    if native and core_session is not None and (native_request or {}).get("params", {}).get("native_sources"):
        # Freeze the same retained source projection that canonical Job creation
        # consumes; otherwise valid source materialization changes Plan params.
        # Unbound authoring drafts retain their existing Prepare behavior.
        from schemas import JobCreate
        from services.job_requests import normalize_job_request
        from services.native_generation_sources import prepare_native_sources
        staged = normalize_job_request(JobCreate.model_validate(native_request))
        # Use the immutable Plan's serialization before deriving closure paths.
        # Model normalization adds request defaults; their insertion order must
        # not make a second source preparation select a different directory.
        staged = JobCreate.model_validate(json.loads(canonical_json(staged.model_dump(mode="json"))))
        await prepare_native_sources(staged, core_session)
        native_request = staged.model_dump(mode="json")
    authority, plan_contract = await persist_workflow_plan_authority(
        session, workflow_id=row.workflow_id, workspace_id=project_id,
        domain_experiment_id=row.domain_experiment_id,
        expected_domain_revision_id=domain.current_revision_id,
        capability_id=row.capability_id,
        **({"normalized_job_request": native_request} if native else {}),
    )
    domain_revision = await session.get(ExperimentRevision, authority.expected_domain_revision_id)
    payload = initial_workflow_plan_payload(
        plan_name=workflow.display_name, capability_contract=plan_contract,
        domain_payload=load_experiment_json(domain_revision.canonical_payload),
    )
    is_cm = plan_contract["capability"].get("workflow_family") == "conformational_mapping"
    payload["parameters"] = (dict(plan_contract["capability"]["normalized_job_request"]["params"])
                             if native else copy.deepcopy(stored_draft))
    if native:
        native_job = plan_contract["capability"]["normalized_job_request"]
        payload["scheduler"]["name"] = native_job["name"]
        payload["scheduler"]["resources"] = {
            "pinned_gpu": native_job["pinned_gpu"],
        }
        # Placement is independent of native scientific parameters. In particular,
        # explicit Local must not disappear into an ambient remote selection.
        placement = native_request if isinstance(native_request, dict) else {}
        for key in ("execution_target_id", "execution_policy"):
            if key in placement:
                payload["scheduler"][key] = copy.deepcopy(placement[key])
        if "pinned_gpu" in placement:
            payload["scheduler"]["resources"]["pinned_gpu"] = placement["pinned_gpu"]
        if native_job.get("execution_target_id") is None:
            from biomodstack_local_resources import GIB, applied_local_policy
            from services.gpu_config import read_scheduler_config
            policy = applied_local_policy()
            cpu_share = read_scheduler_config().get("global", {}).get("cpu_threads_per_job")
            cpu_threads = (max(1, min(policy.cpu_threads, int(cpu_share)))
                           if cpu_share is not None else policy.cpu_threads)
            # Match the existing standalone local execution envelope, rather
            # than the generic Plan fallback of one thread and one GiB.
            payload["scheduler"]["resources"].update(
                cpu_threads=cpu_threads, dram_gib=policy.memory_bytes / GIB,
            )
    if is_cm:
        from experiment_services import _cm_submission_source_ids
        cm_request = copy.deepcopy(stored_draft.get("request") or {})
        source_ids = _cm_submission_source_ids(cm_request)
        payload["source_receipt_ids"] = list(source_ids)
        payload["expected_cardinality"] = _cm_expected_cardinality(cm_request)
        payload["scheduler"]["name"] = str(cm_request.get("name") or workflow.display_name).strip()
        for key in ("execution_target_id", "execution_policy"):
            if key in cm_request:
                payload["scheduler"][key] = copy.deepcopy(cm_request[key])
        payload["scheduler"]["params"] = {
            "workflow_adapter": payload["adapter_id"],
            "cm_submission": cm_request,
            "cm_source_receipt_ids": list(source_ids),
        }
    else:
        payload["scheduler"]["params"] = {
            **payload["parameters"], "workflow_adapter": payload["adapter_id"],
        }
    draft = await session.scalar(select(ExperimentWorkflowDraft).where(
        ExperimentWorkflowDraft.workflow_id == row.workflow_id))
    await save_workflow_draft(session, row.workflow_id, payload, expected_generation=draft.generation)
    revision = await save_workflow_revision(
        session, row.workflow_id, expected_head_generation=workflow.head_generation,
        change_summary="Prepared native workflow setup", reuse_current_revision=True,
    )
    preparation = await prepare_workflow(session, revision.resource_id, {
        "input_dataset_revision_ids": [],
        "launch_authority": await protein_setup_launch_authority(session, authority),
    }, core_session=core_session, normalize_native_job=(not native and not is_cm))  # Native/CM Plans already pin exact params.
    if preparation.validation_status != "valid":
        raise ValidationFailure(preparation.validation_receipt_json)
    preparation_id = preparation.resource_id
    capability = plan_contract["capability"]
    response = {
        **await _detailed_document(session, row),
        "preparation_id": preparation_id,
    }
    launch_mode = capability.get("launch_mode")
    if launch_mode == "typed_launcher_handoff":
        context = await create_prepared_launch_context(
            session,
            project_id=project_id,
            global_experiment_id=row.global_experiment_id,
            domain_experiment_id=row.domain_experiment_id,
            preparation_id=preparation_id,
            return_uri=_return_uri(row),
        )
        response["launch_context_id"] = context.launch_context_id
    elif launch_mode != "managed_materialization":
        raise ValidationFailure("workflow setup capability has no accepted launch mode")
    await _claim(
        session, scope=scope, key=idempotency_key, request_sha256=request_sha256,
        result_resource_id=row.setup_context_id, response=response,
    )
    return response


async def delete_workflow_setup(
    session: AsyncSession,
    *,
    project_id: str,
    setup_context_id: str,
    idempotency_key: str,
) -> dict[str, Any]:
    request_sha256 = _request_digest({"setup_context_id": setup_context_id})
    scope = f"workflow-setup:delete:{project_id}:{setup_context_id}"
    replay = await _replay(session, scope=scope, key=idempotency_key, request_sha256=request_sha256)
    if replay is not None:
        return replay
    row = await _owned_setup(session, project_id, setup_context_id)
    if row.lifecycle_state == "submitted":
        raise ValidationFailure("submitted workflow setup cannot be deleted")
    if row.lifecycle_state != "open":
        raise ValidationFailure("workflow setup is not open")
    timestamp = _now()
    row.lifecycle_state = "deleted"
    row.deleted_at = timestamp
    row.updated_at = timestamp
    resource = await session.get(ExperimentResource, row.setup_context_id)
    if resource is not None:
        resource.archived_at = timestamp
    await session.flush()
    response = await _detailed_document(session, row)
    await _claim(
        session, scope=scope, key=idempotency_key, request_sha256=request_sha256,
        result_resource_id=row.setup_context_id, response=response,
    )
    return response


async def mark_workflow_setup_submitted(
    session: AsyncSession,
    *,
    project_id: str,
    workflow_id: str,
) -> None:
    rows = list((await session.scalars(
        select(ExperimentWorkflowSetupContext).where(
            ExperimentWorkflowSetupContext.project_id == project_id,
            ExperimentWorkflowSetupContext.workflow_id == workflow_id,
            ExperimentWorkflowSetupContext.lifecycle_state != "deleted",
        ).limit(2)
    )).all())
    if not rows:
        return
    if len(rows) != 1:
        raise ValidationFailure("canonical Job binding resolves an ambiguous workflow setup")
    row = rows[0]
    if row.lifecycle_state == "submitted":
        return
    if row.lifecycle_state != "open":
        raise ValidationFailure("only an open workflow setup can be submitted")
    timestamp = _now()
    row.lifecycle_state = "submitted"
    row.submitted_at = timestamp
    row.updated_at = timestamp
    await session.flush()


__all__ = [
    "create_workflow_setup",
    "delete_workflow_setup",
    "get_workflow_setup",
    "mark_workflow_setup_submitted",
    "prepare_workflow_setup_launch",
    "save_workflow_setup_draft",
]
