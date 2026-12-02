"""Source-free method facade over UserTemplate and the canonical protocol relay."""
from __future__ import annotations

from copy import deepcopy
from hashlib import sha256
import json
from typing import Annotated, Any, Literal

from fastapi import APIRouter, Depends, HTTPException, Query, Request, Response
from pydantic import BaseModel, ConfigDict, Field, JsonValue, StrictBool, StrictInt, TypeAdapter, field_validator
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession
from starlette.concurrency import run_in_threadpool

from database import UserTemplate, UserTemplateRevision, get_session
from routers import user_templates
from services.user_template_revisions import exact_revision, snapshot as template_snapshot
from services.bioxp.protocol_models import (
    ProtocolSubmission, ProtocolControlRequest, ProtocolReviewRequest, ProtocolJob,
    ProtocolJobObservation, ProtocolControlResponse, RequestedRecovery,
)
from services.bioxp.method_report import occurrence_outcomes, application_report, duration_report
from services.bioxp.method_recovery import resolve_occurrence, original_occurrences
from . import protocols
from .dependencies import get_bioxp_runtime, require_bioxp_mutation_access

router = APIRouter(prefix="/methods")
Collection = Literal["library", "liquid-classes", "presets", "plate-profiles"]
SCHEMAS = {"library": "bms.bioxp-method.v1", "liquid-classes": "bms.bioxp-liquid-class.v1",
           "presets": "bms.bioxp-method-preset.v1", "plate-profiles": "bms.bioxp-plate-profile.v1"}
LEGACY = {"bms.bioxp-workflow-draft.v1", "bms.bioxp-workflow-draft.v2"}
Revision = Annotated[StrictInt, Field(ge=0)]


class Wire(BaseModel):
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)


class DraftCreate(Wire):
    method: dict[str, JsonValue]
    name: str | None = Field(None, min_length=1, max_length=255)
    description: str | None = Field(None, max_length=500)


class DraftUpdate(DraftCreate):
    expected_base_revision: Revision


class DraftImport(DraftCreate):
    # Export identities are provenance only. Import always allocates a new head.
    id: str | None = None
    revision: Revision | None = None


class DraftRecord(Wire):
    id: str
    revision: Revision
    name: str
    description: str | None
    method: dict[str, JsonValue]


class Compilation(BaseModel):
    # Compiler additions remain lossless; this is the published shared envelope.
    model_config = ConfigDict(extra="allow", allow_inf_nan=False)
    document: dict[str, JsonValue] | None
    issues: list[dict[str, JsonValue]]
    digest: str | None = None
    resolved: dict[str, JsonValue] = Field(default_factory=dict)
    dependencies: dict[str, JsonValue] = Field(default_factory=dict)
    water_substitutions: list[dict[str, JsonValue]] = Field(default_factory=list)
    provenance: list[dict[str, JsonValue]] = Field(default_factory=list)
    simulation: dict[str, JsonValue] = Field(default_factory=dict)


class MethodRunResponse(ProtocolJob):
    method_snapshot: dict[str, JsonValue]


class Duplicate(Wire):
    name: str = Field(min_length=1, max_length=255)
    revision: Revision | None = None


class CompileRequest(Wire):
    method: dict[str, JsonValue]
    bindings: dict[str, JsonValue] = Field(default_factory=dict)
    dependencies: dict[str, JsonValue] = Field(default_factory=dict)
    initial_state: dict[str, JsonValue] | None = None


class RunRequest(Wire):
    bindings: dict[str, JsonValue] = Field(default_factory=dict)
    dependencies: dict[str, JsonValue] = Field(default_factory=dict)
    initial_state: dict[str, JsonValue] | None = None
    idempotency_key: str = Field(min_length=1, max_length=256)
    expected_generation: Annotated[StrictInt, Field(ge=0)]
    acknowledge_live: StrictBool
    recovery: dict[str, JsonValue] | None = None

    @field_validator("idempotency_key")
    @classmethod
    def nonblank(cls, value):
        if not value.strip():
            raise ValueError("idempotency_key must not be blank")
        return value


class SavedRun(RunRequest):
    revision: Revision


class QuickRun(RunRequest):
    """Run the current draft, saved or not. The exact method is frozen on the run."""
    method: dict[str, JsonValue]
    # Optional record of the library entry this draft was opened from; it does
    # not select what runs (the submitted method body does).
    based_on: dict[str, JsonValue] | None = None


class Recovery(Wire):
    occurrence: dict[str, JsonValue] | None = None
    initial_state: dict[str, JsonValue] | None = None


def compile_method(request):
    # Lazy import keeps raw Save/Open independent of compiler availability.
    from bioxp_method_compiler import compile_method as compile_owned
    return compile_owned(request)


@router.get("/catalog")
def catalog():
    from bioxp_method_model import method_catalog
    return method_catalog()


@router.get("/openapi.json", include_in_schema=False)
def methods_openapi(request: Request):
    """The application schema at a route already forwarded by the API proxy."""
    return request.app.openapi()


@router.get("/schema")
def schema():
    from bioxp_method_model import method_schema
    return {"method": method_schema(), "requests": {
        **{cls.__name__: cls.model_json_schema() for cls in (
            DraftCreate, DraftUpdate, DraftImport, CompileRequest, SavedRun, QuickRun, Recovery, ProtocolReviewRequest)},
        "ProtocolControlRequest": TypeAdapter(ProtocolControlRequest).json_schema(),
    }, "results": {cls.__name__: cls.model_json_schema() for cls in (
        DraftRecord, Compilation, MethodRunResponse, ProtocolJobObservation, ProtocolControlResponse)},
        "openapi": "/api/bioxp/methods/openapi.json"}


@router.get("/examples")
def examples():
    from bioxp_method_model import method_examples
    return method_examples()


@router.post("/check", response_model=Compilation, response_model_exclude_unset=True)
@router.post("/compile", response_model=Compilation, response_model_exclude_unset=True)
def compile_draft(request: CompileRequest):
    return compile_method(deepcopy(request.model_dump(mode="json", exclude_unset=True)))


@router.post("/migrate")
def migrate_draft(request: DraftCreate):
    from bioxp_method_model import migrate_legacy
    return migrate_legacy(deepcopy(request.method))


@router.get("/liquid-classes/starters")
def starter_classes():
    from bioxp_method_liquids import starter_entries
    return starter_entries()


@router.get("/plates")
async def plate_library(session: AsyncSession = Depends(get_session)):
    """Built-in plate profiles, with measured ones saved from Pipettes > Calibration replacing them by id."""
    import json
    from pathlib import Path
    library = json.loads((Path(__file__).resolve().parents[2] / 'schemas' / 'bioxp_plate_library.json').read_text(encoding='utf-8'))
    rows = (await session.scalars(select(UserTemplate).where(UserTemplate.mode == "bioxp_workflow",
        UserTemplate.params["schema"].as_string() == SCHEMAS["plate-profiles"]).order_by(UserTemplate.created_at))).all()
    saved = {}
    for row in rows:
        profile = (row.params or {}).get("profile")
        if isinstance(profile, dict) and isinstance(profile.get("id"), str):
            saved[profile["id"]] = {**profile, "saved_record_id": row.id}
    merged = [saved.pop(p["id"], p) for p in library["profiles"]] + list(saved.values())
    return {**library, "profiles": merged}


@router.get("/liquid-classes/source")
def liquid_source():
    from bioxp_method_liquids import source_catalog_text
    return Response(source_catalog_text(), media_type="application/json")


async def _template(session, collection, template_id):
    template = await user_templates.get_user_template(template_id, session)
    schemas = {SCHEMAS[collection]} | (LEGACY if collection == "library" else set())
    if template.mode != "bioxp_workflow" or template.params.get("schema") not in schemas:
        raise HTTPException(404, "Template not found in this collection")
    return template


def _check_schema(collection, method):
    if method.get("schema") != SCHEMAS[collection]:
        raise HTTPException(422, {"code": "draft_schema", "category": "representation",
                                  "path": "/method/schema", "message": f"Expected {SCHEMAS[collection]}"})


async def _create(collection, data, session):
    _check_schema(collection, data.method)
    name = data.name if data.name is not None else data.method.get("name")
    if not isinstance(name, str) or not name.strip() or len(name) > 255:
        raise HTTPException(422, "An explicit draft name of 1–255 characters is required")
    template = await user_templates.create_user_template(user_templates.UserTemplateCreate(
        name=name, description=data.description, mode="bioxp_workflow",
        model_id=None, base_template_id=None, params=deepcopy(data.method)), session)
    return await exact_revision(session, template, 1)


_PIPETTING_REQUIRING_INIT_KINDS = frozenset({
    "pipette_aspirate",
    "pipette_dispense",
    "pipette_mix",
    "pipette_manual_physical",
})


def _document_requires_initialized_pipettes(document: dict[str, Any]) -> bool:
    """Return True when the compiled document contains pipetting/tip-pickup actions.

    Tip ejection (tip_eject) and pure gantry/thermal/review steps are deliberately
    excluded so mounted tips can still be ejected before reinitializing pumps.
    """
    for stage in document.get("stages", []):
        if not isinstance(stage, dict):
            continue
        for action in stage.get("actions", []):
            if isinstance(action, dict) and action.get("kind") in _PIPETTING_REQUIRING_INIT_KINDS:
                return True
    return False


_MAX_RECENT_RUN_METHOD_NAMES = 500
_RECENT_RUN_METHOD_NAMES: dict[str, str] = {}


def _resolve_submitted_method_name(method: Any, saved: Any = None, based_on: Any = None) -> str | None:
    for candidate in (
        method.get("name") if isinstance(method, dict) else None,
        saved.get("name") if isinstance(saved, dict) else None,
        based_on.get("name") if isinstance(based_on, dict) else None,
    ):
        if isinstance(candidate, str) and candidate.strip():
            return candidate.strip()
    return None


def _remember_run_method_name(job_id: str, name: str | None) -> None:
    if not isinstance(job_id, str) or not job_id or not isinstance(name, str) or not name.strip():
        return
    clean = name.strip()
    _RECENT_RUN_METHOD_NAMES.pop(job_id, None)
    _RECENT_RUN_METHOD_NAMES[job_id] = clean
    while len(_RECENT_RUN_METHOD_NAMES) > _MAX_RECENT_RUN_METHOD_NAMES:
        del _RECENT_RUN_METHOD_NAMES[next(iter(_RECENT_RUN_METHOD_NAMES))]


def _extract_run_method_name(row: dict[str, Any]) -> str | None:
    candidates: list[Any] = [row.get("method_name")]
    snapshot = row.get("method_snapshot")
    if isinstance(snapshot, dict):
        snap_method = snapshot.get("method")
        if isinstance(snap_method, dict):
            candidates.append(snap_method.get("name"))
        snap_saved = snapshot.get("saved")
        if isinstance(snap_saved, dict):
            candidates.append(snap_saved.get("name"))
    protocol = row.get("protocol")
    if isinstance(protocol, dict):
        doc = protocol.get("document")
        if isinstance(doc, dict):
            meta = doc.get("metadata")
            if isinstance(meta, dict):
                bms_run = meta.get("bms_method_run")
                if isinstance(bms_run, dict):
                    run_method = bms_run.get("method")
                    if isinstance(run_method, dict):
                        candidates.append(run_method.get("name"))
                    run_saved = bms_run.get("saved")
                    if isinstance(run_saved, dict):
                        candidates.append(run_saved.get("name"))
    candidates.extend((row.get("protocol_name"), row.get("label")))
    job_id = row.get("job_id")
    if isinstance(job_id, str):
        candidates.append(_RECENT_RUN_METHOD_NAMES.get(job_id))
    for value in candidates:
        if isinstance(value, str) and value.strip():
            return value.strip()
    return None


async def _submit(method, data, response, runtime, *, saved=None, based_on=None):
    # Freeze before any network await. Compiler failures never emit a prefix.
    request = deepcopy({"method": method, "bindings": data.bindings, "dependencies": data.dependencies})
    if "initial_state" in data.model_fields_set:
        request["initial_state"] = deepcopy(data.initial_state)
    compiled = await run_in_threadpool(compile_method, deepcopy(request))
    if compiled.get("document") is None:
        raise HTTPException(422, {"code": "method_not_representable", "category": "representation",
                                  "path": "/method", "message": "No complete native document was emitted",
                                  "compilation": compiled, "delivery": "not_submitted"})
    snapshot = deepcopy({"schema": "bms.bioxp-method-run.v1", **request,
                         "saved": saved, "compilation": compiled})
    if "recovery" in data.model_fields_set:
        snapshot["recovery"] = deepcopy(data.recovery)
    if based_on is not None:
        snapshot["based_on"] = deepcopy(based_on)
    document = deepcopy(compiled["document"])
    document.setdefault("metadata", {})["bms_method_run"] = snapshot
    if _document_requires_initialized_pipettes(document):
        checker = getattr(getattr(runtime, "connection", None), "check_pipettes_initialized", None)
        if callable(checker):
            uninitialized = await checker(expected_generation=data.expected_generation)
            if uninitialized:
                channels_label = ", ".join(f"P{ch + 1}" for ch in uninitialized)
                raise HTTPException(409, {
                    "code": "pipettes_not_initialized",
                    "category": "precondition",
                    "path": "/runs",
                    "message": (
                        f"Pipettes are not software-initialized ({channels_label}). "
                        "Reinitialize pipettes via POST /api/bioxp/pipette/reinitialize "
                        "before running a pipetting method."
                    ),
                    "uninitialized_channels": uninitialized,
                    "remediation": "POST /api/bioxp/pipette/reinitialize",
                    "delivery": "not_submitted",
                    "dispatch_state": "not_dispatched",
                    "method_snapshot": snapshot,
                })
    submission = ProtocolSubmission(
        expected_connection_generation=data.expected_generation, source_type="native",
        document=document, dry_run=False, idempotency_key=data.idempotency_key,
        live_execution_ack=data.acknowledge_live,
        # Record-only annotation of the authored starting deck; the robot keeps it
        # out of the idempotency fingerprint so interactive deck edits stay legal.
        deck_manifest=deepcopy(method["deck_plan"]) if isinstance(method.get("deck_plan"), dict) else None,
    )
    job_id = "protocol-live-" + sha256(data.idempotency_key.strip().encode("utf-8")).hexdigest()
    submitted_method_name = _resolve_submitted_method_name(method, saved=saved, based_on=based_on)
    _remember_run_method_name(job_id, submitted_method_name)
    try:
        job = await protocols.submit_bioxp_protocol(submission, response, runtime)
        if job.job_id != job_id:
            raise HTTPException(502, "BioXP returned a different canonical submission identity")
    except HTTPException as exc:
        # HTTP code does not prove lack of admission. Preserve upstream evidence
        # and the original identity even when response parsing/readback failed.
        not_submitted = getattr(exc, "bioxp_dispatch_started", None) is False or (
            isinstance(exc.detail, dict) and exc.detail.get("dispatch_state") == "not_dispatched")
        delivery = "not_submitted" if not_submitted else "uncertain"
        raise HTTPException(exc.status_code, {
            "code": "method_submission_error", "category": "delivery",
            "message": "This attempt was not dispatched" if not_submitted else "Observe the original job; do not automatically resubmit",
            "path": "/runs", "native_reason": exc.detail, "delivery": delivery,
            "job_id": job_id, "idempotency_key": data.idempotency_key,
            "expected_generation": data.expected_generation, "method_snapshot": snapshot,
        }, headers=exc.headers) from exc
    _remember_run_method_name(job.job_id, submitted_method_name)
    return {**job.model_dump(mode="json", exclude_unset=True), "method_snapshot": snapshot}


@router.post("/quick-runs", response_model=MethodRunResponse, response_model_exclude_unset=True,
             dependencies=[Depends(require_bioxp_mutation_access)])
async def quick_run(data: QuickRun, response: Response, runtime=Depends(get_bioxp_runtime)):
    # Saved or unsaved draft: the exact submitted method is retained in the
    # native document metadata (bms_method_run), which clone/report read back.
    return await _submit(data.method, data, response, runtime, based_on=data.based_on)


@router.get("/runs")
async def runs(limit: int = Query(20, ge=1, le=100), offset: int = Query(0, ge=0, le=99),
               search: str | None = None,
               expected_connection_generation: int | None = Query(None, ge=0),
               runtime=Depends(get_bioxp_runtime)):
    native_limit = 100 if search else min(100, offset + limit)
    page = await protocols.list_protocol_jobs(native_limit, expected_connection_generation, runtime)
    rows = page.model_dump(mode="json", exclude_unset=True)["rows"]
    enriched_rows = []
    for row in rows:
        if isinstance(row, dict):
            method_name = _extract_run_method_name(row)
            if method_name is not None and "method_name" not in row:
                row = {**row, "method_name": method_name}
        enriched_rows.append(row)
    rows = enriched_rows
    if search:
        rows = [row for row in rows if search.casefold() in json.dumps(row, ensure_ascii=False).casefold()]
    return {"rows": rows[offset:offset + limit],
            "window": {"native_limit": native_limit, "offset": offset, "limit": limit,
                       "scope": "latest_native_jobs", "complete_history": False}}


@router.get("/runs/{job_id}", response_model=ProtocolJob | ProtocolJobObservation, response_model_exclude_unset=True)
async def run(job_id: str, expected_connection_generation: int | None = Query(None, ge=0),
              observation: bool = False, runtime=Depends(get_bioxp_runtime)):
    return await protocols.get_protocol_job(job_id, expected_connection_generation, observation, runtime)


@router.post("/runs/{job_id}/control", response_model=ProtocolControlResponse, response_model_exclude_unset=True,
             dependencies=[Depends(require_bioxp_mutation_access)])
async def control(job_id: str, data: ProtocolControlRequest, runtime=Depends(get_bioxp_runtime)):
    return await protocols.control_protocol_job(job_id, data, runtime)


@router.post("/runs/{job_id}/review", response_model=ProtocolJob, response_model_exclude_unset=True,
             dependencies=[Depends(require_bioxp_mutation_access)])
async def review(job_id: str, data: ProtocolReviewRequest, runtime=Depends(get_bioxp_runtime)):
    return await protocols.review_protocol_job(job_id, data, runtime)


def _snapshot(job):
    from services.bioxp.method_snapshot import method_snapshot
    return method_snapshot(job.protocol.document)


def _evidence(job, snapshot):
    from services.bioxp.method_snapshot import snapshot_evidence
    return snapshot_evidence(job.protocol.document, snapshot)


@router.get("/runs/{job_id}/context")
async def run_context(job_id: str, expected_connection_generation: int | None = Query(None, ge=0),
                      runtime=Depends(get_bioxp_runtime)):
    job = await protocols.get_protocol_job(job_id, expected_connection_generation, False, runtime)
    snapshot = _snapshot(job)
    # Only frozen target fields for the read-only run deck (not live pose).
    targets = {}
    for stage in job.protocol.document.get('stages', []):
        for action in stage.get('actions', []):
            params = action.get('params', {})
            recipe = params.get('recipe') or {}
            positions = [step.get('positioning', {}) for phase in ('before_leading_air', 'before_liquid', 'before_dispense')
                         for step in recipe.get(phase, []) if step.get('operation') == 'position']
            if recipe.get('multi'):
                positions.extend(step.get('positioning', {}) for aliquot in recipe['multi'].get('aliquots', [])
                                 for step in aliquot.get('before', []) if step.get('operation') == 'position')
            positions = params.get('targets') or positions or [params]
            targets[action['action_id']] = [{k: p[k] for k in ('target_location', 'location_id', 'destination_location_id', 'target', 'destination', 'operation', 'tray', 'well', 'reference_well') if k in p}
                                            for p in positions if isinstance(p, dict)]

    return {"job_id": job.job_id, "action_targets": targets, "method": snapshot.get("method") if snapshot else None,
            "provenance": snapshot.get("compilation", {}).get("provenance", []) if snapshot else []}


@router.get("/runs/{job_id}/report")
async def report(job_id: str, expected_connection_generation: int | None = Query(None, ge=0),
                 runtime=Depends(get_bioxp_runtime)):
    job = await protocols.get_protocol_job(job_id, expected_connection_generation, False, runtime)
    snapshot = _snapshot(job)
    state = job.execution.runtime_state
    return {"job_id": job.job_id, "status": job.status, "command": job.command,
            "method_snapshot": snapshot, "snapshot_available": snapshot is not None,
            "snapshot_evidence": _evidence(job, snapshot),
            "created_at": job.created_at, "updated_at": job.updated_at,
            "duration": duration_report(state),
            "workflow": state.workflow, "stage_states": state.stage_states,
            "occurrences": occurrence_outcomes(snapshot, state),
            "recovery": snapshot.get("recovery") if snapshot else None,
            "action_results": state.action_results, "events": state.events,
            "reported_applied": application_report(state),
            "operator": job.operator}


@router.post("/runs/{job_id}/clone")
async def clone_run(job_id: str, expected_connection_generation: int | None = Query(None, ge=0),
                    runtime=Depends(get_bioxp_runtime)):
    job = await protocols.get_protocol_job(job_id, expected_connection_generation, False, runtime)
    snapshot = _snapshot(job)
    if not isinstance(snapshot, dict) or not isinstance(snapshot.get("method"), dict):
        raise HTTPException(422, {"code": "lossless_reconstruction_unavailable", "category": "representation",
                                  "path": "/protocol/document/metadata/bms_method_run",
                                  "message": "Original raw method snapshot is unavailable"})
    result = {key: deepcopy(snapshot[key]) for key in ("method", "bindings", "dependencies", "initial_state") if key in snapshot}
    return {**result, "original_job_id": job_id, "submitted": False,
            "snapshot_evidence": _evidence(job, snapshot)}


@router.post("/runs/{job_id}/recovery-preview")
async def recovery_preview(job_id: str, data: RequestedRecovery,
                           expected_connection_generation: int | None = Query(None, ge=0),
                           runtime=Depends(get_bioxp_runtime)):
    from services.bioxp.method_recovery import preview_recovery
    job = await protocols.get_protocol_job(job_id, expected_connection_generation, False, runtime)
    try:
        return await run_in_threadpool(preview_recovery, job, _snapshot(job), data)
    except ValueError as exc:
        raise HTTPException(422, detail=str(exc)) from exc


@router.post("/runs/{job_id}/recovery-draft")
async def recovery(job_id: str, data: Recovery,
                   expected_connection_generation: int | None = Query(None, ge=0),
                   runtime=Depends(get_bioxp_runtime)):
    job = await protocols.get_protocol_job(job_id, expected_connection_generation, False, runtime)
    snapshot = _snapshot(job)
    if not isinstance(snapshot, dict) or not isinstance(snapshot.get("method"), dict):
        raise HTTPException(422, {"code": "lossless_reconstruction_unavailable", "category": "representation",
                                  "path": "/protocol/document/metadata/bms_method_run",
                                  "message": "Original raw method snapshot is unavailable"})
    assumptions = ({"initial_state": deepcopy(data.initial_state)} if "initial_state" in data.model_fields_set
                   else {"initial_state": deepcopy(snapshot["initial_state"])} if "initial_state" in snapshot else {})
    return {"method": deepcopy(snapshot["method"]), "bindings": deepcopy(snapshot.get("bindings", {})),
            "dependencies": deepcopy(snapshot.get("dependencies", {})),
            **assumptions,
            "recovery": {"original_job_id": job_id, "occurrence": data.occurrence,
                         "occurrence_resolution": resolve_occurrence(snapshot, data.occurrence),
                         "original_assumptions": {"initial_state": deepcopy(snapshot["initial_state"])} if "initial_state" in snapshot else {},
                         "snapshot_evidence": _evidence(job, snapshot),
                         "assumptions_overridden": "initial_state" in data.model_fields_set,
                         "included_occurrences": original_occurrences(snapshot),
                         "automatic_setup": [], "excluded_actions": [], "submitted": False,
                         "strategy": "whole_original_draft_for_explicit_editing"},
            "issues": [{"code": "recovery_requires_authoring", "category": "advisory", "path": "/method",
                        "message": "Original actions retained, not replayed. Author intended recovery actions and starting assumptions; partial operations are not self-contained."}]}


# Compact reads and small edits for API/LLM callers. Same stored document, same
# revision rules as PUT; nothing here touches the robot.
class OutlineRequest(Wire):
    method: dict[str, JsonValue]
    check: StrictBool = False
    bindings: dict[str, JsonValue] = Field(default_factory=dict)
    dependencies: dict[str, JsonValue] = Field(default_factory=dict)


class EditRequest(Wire):
    method: dict[str, JsonValue]
    edits: list[dict[str, JsonValue]] = Field(min_length=1)


class SavedEditRequest(Wire):
    expected_base_revision: Revision
    edits: list[dict[str, JsonValue]] = Field(min_length=1)


class RecipeBuild(Wire):
    answers: dict[str, JsonValue] = Field(default_factory=dict)
    name: str | None = Field(None, min_length=1, max_length=255)
    save: StrictBool = False


def _edited(method, edits):
    from bioxp_method_outline import apply_edits, EditError
    try:
        return apply_edits(method, edits)
    except EditError as error:
        raise HTTPException(422, {"code": "edit_rejected", "category": "representation", "edit_index": error.index,
                                  "message": error.detail, "applied": False})


def _recipe(recipe_id):
    from bioxp_method_model import method_examples
    entries = method_examples()
    entries = entries if isinstance(entries, list) else entries.get("examples", [])
    for entry in entries:
        if entry.get("id") == recipe_id:
            return entry
    raise HTTPException(404, f"No recipe {recipe_id!r}")


@router.post("/outline")
async def outline_draft(data: OutlineRequest):
    from bioxp_method_outline import outline
    compiled = None
    if data.check:
        compiled = await run_in_threadpool(compile_method, deepcopy({"method": data.method, "bindings": data.bindings,
                                                                     "dependencies": data.dependencies}))
    return outline(deepcopy(data.method), compiled)


@router.get("/library/{template_id}/outline")
async def outline_saved(template_id: str, revision: int | None = Query(None, ge=0), check: bool = False,
                        session: AsyncSession = Depends(get_session)):
    from bioxp_method_outline import outline
    saved = await exact_revision(session, await _template(session, "library", template_id), revision)
    compiled = await run_in_threadpool(compile_method, {"method": deepcopy(saved["method"])}) if check else None
    return {"id": saved["id"], "revision": saved["revision"], **outline(deepcopy(saved["method"]), compiled)}


@router.post("/edit")
def edit_draft(data: EditRequest):
    """Apply addressed edits to a draft body and return it; nothing is saved."""
    method, changes = _edited(data.method, data.edits)
    return {"method": method, "changes": changes}


@router.post("/library/{template_id}/edits", response_model=dict[str, JsonValue])
async def edit_saved(template_id: str, data: SavedEditRequest, session: AsyncSession = Depends(get_session)):
    """Apply edits to the saved head and store them as the next revision (stale base is refused like PUT)."""
    template = await _template(session, "library", template_id)
    head = await exact_revision(session, template, data.expected_base_revision)
    method, changes = _edited(head["method"], data.edits)
    _check_schema("library", method)
    updated = await user_templates.update_user_template(template_id, user_templates.UserTemplateUpdate(
        params=method, expected_base_revision=data.expected_base_revision), session)
    record = await exact_revision(session, updated, data.expected_base_revision + 1)
    return {**record, "changes": changes}


@router.get("/recipes")
def list_recipes():
    """Starting points and the questions each one asks. Values are never invented here."""
    from bioxp_method_model import method_examples
    from bioxp_method_outline import recipes
    entries = method_examples()
    return recipes(entries if isinstance(entries, list) else entries.get("examples", []))


@router.post("/recipes/{recipe_id}/build")
async def build_recipe(recipe_id: str, data: RecipeBuild, session: AsyncSession = Depends(get_session)):
    """Method plus bindings from the caller's answers. Optionally saved as a new library entry; never run."""
    from bioxp_method_outline import build_recipe as build
    try:
        built = build(_recipe(recipe_id), data.answers, data.name)
    except ValueError as error:
        raise HTTPException(422, {"code": "recipe_answers", "category": "representation", "message": str(error)})
    if data.save:
        built["saved"] = await _create("library", DraftCreate(method=built["method"], name=data.name), session)
    return built


# Static run/discovery routes precede collection parameter routes.
@router.get("/{collection}", response_model=list[DraftRecord])
async def library(collection: Collection, limit: int = Query(100, ge=1, le=500),
                  offset: int = Query(0, ge=0), search: str | None = None,
                  session: AsyncSession = Depends(get_session)):
    schemas = [SCHEMAS[collection]] + (list(LEGACY) if collection == "library" else [])
    query = select(UserTemplate).where(UserTemplate.mode == "bioxp_workflow",
        UserTemplate.params["schema"].as_string().in_(schemas))
    if search:
        query = query.where(UserTemplate.name.ilike(f"%{search}%") | UserTemplate.description.ilike(f"%{search}%"))
    rows = (await session.scalars(query.order_by(UserTemplate.created_at.desc(), UserTemplate.id).offset(offset).limit(limit))).all()
    if not rows:
        return []
    ids = [row.id for row in rows]
    latest_subq = (
        select(
            UserTemplateRevision.template_id,
            func.max(UserTemplateRevision.revision).label("max_revision"),
        )
        .where(UserTemplateRevision.template_id.in_(ids))
        .group_by(UserTemplateRevision.template_id)
        .subquery()
    )
    rev_rows = (
        await session.scalars(
            select(UserTemplateRevision).join(
                latest_subq,
                (UserTemplateRevision.template_id == latest_subq.c.template_id)
                & (UserTemplateRevision.revision == latest_subq.c.max_revision),
            )
        )
    ).all()
    latest_by_id = {rev.template_id: rev for rev in rev_rows}
    result = []
    for row in rows:
        rev = latest_by_id.get(row.id)
        if rev is None:
            result.append({**template_snapshot(row), "revision": 0})
        else:
            result.append({**deepcopy(rev.snapshot), "revision": rev.revision})
    return result


@router.post("/{collection}", status_code=201, response_model=DraftRecord)
async def create(collection: Collection, data: DraftCreate, session: AsyncSession = Depends(get_session)):
    return await _create(collection, data, session)


@router.post("/{collection}/import", status_code=201, response_model=DraftRecord)
async def import_draft(collection: Collection, data: DraftImport, session: AsyncSession = Depends(get_session)):
    # Import never overwrites an identity/name implicitly.
    return await _create(collection, data, session)


@router.get("/{collection}/{template_id}", response_model=DraftRecord)
async def get(collection: Collection, template_id: str, session: AsyncSession = Depends(get_session)):
    return await exact_revision(session, await _template(session, collection, template_id))


@router.put("/{collection}/{template_id}", response_model=DraftRecord)
async def update(collection: Collection, template_id: str, data: DraftUpdate,
                 session: AsyncSession = Depends(get_session)):
    await _template(session, collection, template_id)
    _check_schema(collection, data.method)
    fields = {"params": deepcopy(data.method), "expected_base_revision": data.expected_base_revision}
    for key in ("name", "description"):
        if key in data.model_fields_set:
            fields[key] = getattr(data, key)
    template = await user_templates.update_user_template(template_id, user_templates.UserTemplateUpdate(**fields), session)
    return await exact_revision(session, template, data.expected_base_revision + 1)


@router.get("/{collection}/{template_id}/revisions", response_model=list[DraftRecord])
async def revisions(collection: Collection, template_id: str, limit: int = Query(100, ge=1, le=500),
                    offset: int = Query(0, ge=0), session: AsyncSession = Depends(get_session)):
    template = await _template(session, collection, template_id)
    rows = (await session.scalars(select(UserTemplateRevision).where(UserTemplateRevision.template_id == template_id)
        .order_by(UserTemplateRevision.revision.desc()).offset(offset).limit(limit))).all()
    if not rows and offset == 0:
        current = await exact_revision(session, template)
        return [current] if current["revision"] == 0 else []
    return [{**deepcopy(row.snapshot), "revision": row.revision} for row in rows]


@router.get("/{collection}/{template_id}/revisions/{revision}", response_model=DraftRecord)
async def revision(collection: Collection, template_id: str, revision: int,
                   session: AsyncSession = Depends(get_session)):
    return await exact_revision(session, await _template(session, collection, template_id), revision)


@router.get("/{collection}/{template_id}/export", response_model=DraftRecord)
async def export(collection: Collection, template_id: str, revision: int | None = Query(None, ge=0),
                 session: AsyncSession = Depends(get_session)):
    return await exact_revision(session, await _template(session, collection, template_id), revision)


def raw_diff(before, after, path=""):
    """JSON Pointer edits, preserving absent/null/type distinctions; lists atomic."""
    if isinstance(before, dict) and isinstance(after, dict):
        changes = []
        for key in sorted(before.keys() | after.keys()):
            pointer = path + "/" + key.replace("~", "~0").replace("/", "~1")
            if key not in before:
                changes.append({"op": "add", "path": pointer, "value": after[key]})
            elif key not in after:
                changes.append({"op": "remove", "path": pointer, "before": before[key]})
            else:
                changes.extend(raw_diff(before[key], after[key], pointer))
        return changes
    if json.dumps(before, sort_keys=True, ensure_ascii=False) != json.dumps(after, sort_keys=True, ensure_ascii=False):
        return [{"op": "replace", "path": path, "before": before, "value": after}]
    return []


@router.get("/{collection}/{template_id}/diff")
async def diff(collection: Collection, template_id: str,
               from_revision: int = Query(..., ge=0), to_revision: int = Query(..., ge=0),
               session: AsyncSession = Depends(get_session)):
    template = await _template(session, collection, template_id)
    before = await exact_revision(session, template, from_revision)
    after = await exact_revision(session, template, to_revision)
    return {"from_revision": from_revision, "to_revision": to_revision, "kind": "raw",
            "changes": raw_diff(before["method"], after["method"])}


@router.post("/{collection}/{template_id}/duplicate", status_code=201, response_model=DraftRecord)
async def duplicate(collection: Collection, template_id: str, data: Duplicate,
                    session: AsyncSession = Depends(get_session)):
    original = await exact_revision(session, await _template(session, collection, template_id), data.revision)
    return await _create(collection, DraftCreate(method=original["method"], name=data.name,
                                                description=original["description"]), session)


@router.post("/library/{template_id}/runs", response_model=MethodRunResponse, response_model_exclude_unset=True,
             dependencies=[Depends(require_bioxp_mutation_access)])
async def saved_run(template_id: str, data: SavedRun, response: Response,
                    session: AsyncSession = Depends(get_session), runtime=Depends(get_bioxp_runtime)):
    try:
        saved = await exact_revision(session, await _template(session, "library", template_id), data.revision)
    except HTTPException as exc:
        if exc.status_code == 404:
            message = exc.detail if isinstance(exc.detail, str) else "Template or revision not found"
            raise HTTPException(
                404,
                {
                    "code": "saved_method_not_found",
                    "category": "persistence",
                    "path": "/runs",
                    "message": message,
                    "delivery": "not_submitted",
                    "dispatch_state": "not_dispatched",
                },
            ) from exc
        raise
    return await _submit(saved["method"], data, response, runtime,
                         saved={"id": saved["id"], "revision": saved["revision"], "name": saved["name"]})
