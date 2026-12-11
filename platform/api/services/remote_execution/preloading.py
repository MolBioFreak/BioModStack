"""Saved-Job cache prewarm and independent image/weight downloads.

No queue insertion, Job updates, input transfers, inference or automatic resume.
"""
from __future__ import annotations

import asyncio
from copy import deepcopy
from datetime import datetime, timedelta
from dataclasses import dataclass, field, replace
import hashlib
import json
from types import SimpleNamespace
import uuid

from sqlalchemy import func, select, update
from database import ExecutionTarget, Job
from .bundle import current_source_identity
from .contracts import (REGISTERED_PROVIDERS, PreloadProgress, ProvisionRequest, ProvisionSelection, CachedArtifactReceipt,
    WorkflowProvisionRequest, WorkflowProvisionSelection, WorkflowPackRequest, WorkflowPackSelection)
from .progress import PRELOAD_ACTIVE_PHASES, preload_idle_clause
from . import manifest_store

_PRELOAD_COMPACT_KEYS = (
    'artifacts_sha256', 'artifact_progress_sha256',
    'artifacts_count', 'artifact_progress_count',
)


def compact_preload_dict(progress: PreloadProgress | dict) -> dict:
    """Keep preload JSON compact in SQLite by externalizing large artifact rosters."""
    raw = progress.model_dump(mode='json') if hasattr(progress, 'model_dump') else dict(progress)
    limit = manifest_store.COMPACT_ARTIFACT_INLINE_LIMIT
    artifacts = raw.get('artifacts')
    if isinstance(artifacts, list) and len(artifacts) > limit:
        sha, _ = manifest_store.put_json(artifacts)
        raw.pop('artifacts', None)
        raw['artifacts_sha256'] = sha
        raw['artifacts_count'] = len(artifacts)
    artifact_progress = raw.get('artifact_progress')
    if isinstance(artifact_progress, list) and len(artifact_progress) > limit:
        sha, _ = manifest_store.put_json(artifact_progress)
        raw.pop('artifact_progress', None)
        raw['artifact_progress_sha256'] = sha
        raw['artifact_progress_count'] = len(artifact_progress)
    return raw


def compact_preload_json(progress: PreloadProgress) -> str:
    """Serialize preload JSON, keeping small inline rosters on model_dump_json()."""
    limit = manifest_store.COMPACT_ARTIFACT_INLINE_LIMIT
    if len(progress.artifacts) <= limit and len(progress.artifact_progress) <= limit:
        return progress.model_dump_json()
    return json.dumps(compact_preload_dict(progress))


def hydrate_preload_dict(raw: dict) -> dict:
    """Hydrate a compact or legacy preload dict into the strict PreloadProgress wire shape."""
    data = dict(raw)
    artifacts_sha = data.pop('artifacts_sha256', None)
    data.pop('artifacts_count', None)
    if 'artifacts' not in data:
        loaded = manifest_store.get_json(artifacts_sha) if isinstance(artifacts_sha, str) else None
        data['artifacts'] = loaded if isinstance(loaded, list) else []
    progress_sha = data.pop('artifact_progress_sha256', None)
    data.pop('artifact_progress_count', None)
    if 'artifact_progress' not in data:
        loaded = manifest_store.get_json(progress_sha) if isinstance(progress_sha, str) else None
        data['artifact_progress'] = loaded if isinstance(loaded, list) else []
    return data


def compact_artifact_inventory_dict(observed: dict) -> dict:
    """Keep artifact_inventory compact in SQLite by externalizing large artifact rosters."""
    data = dict(observed)
    artifacts = data.get('artifacts')
    if isinstance(artifacts, list):
        data['artifact_count'] = len(artifacts)
        if len(artifacts) > manifest_store.COMPACT_ARTIFACT_INLINE_LIMIT:
            sha, _ = manifest_store.put_json(artifacts)
            data.pop('artifacts', None)
            data['artifacts_sha256'] = sha
    return data
from .claims import has_target_claims, target_idle_clause
from .targets import (ExecutionTargetError, INVENTORY_MAX_AGE_SECONDS, get_target,
    inventory_fresh, _target_response, target_status, artifact_summary, _has_preparation_conflicts)
from . import hf_assets
from .transport import RemoteConnection, RemoteHelperError


SAFE_FAILURE_REASONS = frozenset({
    "Worker identity or activity changed during preload",
    "Saved recipe changed during preload",
    "Source identity changed during preload",
    "Cache source verification failed",
    "Remote transport timed out",
    "Remote SSH host key changed",
    "Prewarm source identity does not match current committed source",
    *hf_assets.ERROR_MESSAGES.values(),
})


def failure_message(exc, phase):
    if isinstance(exc, asyncio.CancelledError):
        return "Preload interrupted; explicitly retry"
    if isinstance(exc, RemoteHelperError):
        return exc.user_message
    reason = str(exc)
    if reason in SAFE_FAILURE_REASONS:
        return f"{reason}; explicitly retry"
    return f"Preload failed during {phase}; verify worker and recipe, then explicitly retry"


def recipe_snapshot(job):
    return SimpleNamespace(**{column.key: deepcopy(getattr(job, column.key))
        for column in Job.__table__.columns})


def recipe_digest(job):
    # Digest only, never expose or transfer biological values/provenance.
    values = {key: getattr(job, key, None) for key in (
        "id", "model_id", "mode", "params", "provenance", "output_dir", "child_output_dir",
        "execution_source_revision", "execution_source_tree")}
    # The executor refreshes these observations while the same recipe runs.
    # Neither is consumed by compile_recipe; retain all other provenance,
    # including requested parameters, scientific revisions and MSA authority.
    values["provenance"] = {key: value for key, value in (values["provenance"] or {}).items()
        if key not in {"remote_execution_assignment", "remote_execution_receipt"}}
    return hashlib.sha256(json.dumps(values, sort_keys=True, separators=(",", ":"), default=str).encode()).hexdigest()


def compile_recipe(job, *, native_invocations=None) -> list[str]:
    from services.nextflow import build_job_nextflow_command
    output = job.child_output_dir or job.output_dir
    if not output:
        raise ExecutionTargetError("Saved Job has no authoritative output identity")
    return build_job_nextflow_command(job, deepcopy(job.params), output,
        materialize_inputs=False, native_invocations=native_invocations)


def endpoint(target):
    return (target.host, target.port, target.username, target.remote_root, target.host_key_sha256)


def _resolve_target_provider(
    target_id,
    provider=None,
    provider_instance_id=None,
    *,
    fallback_provider: str | None = None,
) -> tuple[str, str | None]:
    raw_provider = str(provider or "").strip().lower()
    raw_id = str(target_id or "").strip()
    raw_instance = str(provider_instance_id or "").strip() or None
    if not raw_provider and ":" in raw_id:
        prefix, _, suffix = raw_id.partition(":")
        candidate = prefix.strip().lower()
        if candidate in REGISTERED_PROVIDERS:
            raw_provider = candidate
            if raw_instance is None and suffix:
                raw_instance = suffix
    if not raw_provider:
        raw_provider = str(fallback_provider or "").strip().lower() or "vast"
    if raw_instance is None and raw_id.startswith(f"{raw_provider}:"):
        suffix = raw_id.removeprefix(f"{raw_provider}:")
        if suffix:
            raw_instance = suffix
    return raw_provider, raw_instance


@dataclass(frozen=True)
class TargetSnapshot:
    """Only immutable authority needed by planning, transport and admission."""
    id: str
    host: str
    port: int
    username: str
    remote_root: str
    host_key_sha256: str
    capabilities: dict = field(default_factory=dict)
    managed_inventory: object | None = None
    provider: str = ""
    provider_instance_id: str | None = None

    def __post_init__(self):
        resolved_provider, resolved_instance = _resolve_target_provider(
            self.id,
            self.provider,
            self.provider_instance_id,
        )
        if self.provider != resolved_provider:
            object.__setattr__(self, "provider", resolved_provider)
        if self.provider_instance_id is None and resolved_instance is not None:
            object.__setattr__(self, "provider_instance_id", resolved_instance)

    @classmethod
    def capture(cls, target):
        from .managed_inventory import project_inventory
        resolved_provider, resolved_instance = _resolve_target_provider(
            target.id,
            getattr(target, "provider", None),
            getattr(target, "provider_instance_id", None),
        )
        return cls(
            target.id,
            *endpoint(target),
            deepcopy(target.capabilities or {}),
            deepcopy(project_inventory(target)),
            provider=resolved_provider,
            provider_instance_id=resolved_instance,
        )


def admission_clause(target):
    now = datetime.utcnow()
    return (
        (ExecutionTarget.id == target.id) & ExecutionTarget.active.is_(True)
        & (ExecutionTarget.state == "ready")
        & preload_idle_clause()
        & (ExecutionTarget.host == target.host) & (ExecutionTarget.port == target.port)
        & (ExecutionTarget.username == target.username) & (ExecutionTarget.remote_root == target.remote_root)
        & (ExecutionTarget.host_key_sha256 == target.host_key_sha256)
        & (ExecutionTarget.provider_metadata["inventory"]["status"].as_string() == "complete")
        & ExecutionTarget.provider_metadata["inventory"]["present"].as_boolean().is_(True)
        & ExecutionTarget.provider_metadata["inventory"]["running"].as_boolean().is_(True)
        & (ExecutionTarget.provider_metadata["inventory"]["checked_at"].as_string() >=
            (now - timedelta(seconds=INVENTORY_MAX_AGE_SECONDS)).isoformat())
        & (ExecutionTarget.provider_metadata["inventory"]["checked_at"].as_string() <= now.isoformat())
    )


def inventory_observation_clause(target, operation, previous, activated_at):
    """Fence the exact observation, not the eligibility to start new work.

    A failed read must invalidate its predecessor even when provider inventory
    expires or work starts meanwhile. It must not invalidate a newer observation,
    attachment generation, endpoint or provisioning operation. SQLite JSON
    normalization removes whitespace only; it does not weaken identity checks.
    """
    return (
        (ExecutionTarget.id == target.id)
        & (ExecutionTarget.host == target.host) & (ExecutionTarget.port == target.port)
        & (ExecutionTarget.username == target.username)
        & (ExecutionTarget.remote_root == target.remote_root)
        & (ExecutionTarget.host_key_sha256 == target.host_key_sha256)
        & ExecutionTarget.activated_at.is_(activated_at)
        & ExecutionTarget.provider_metadata['preload']['operation_id'].as_string().is_(operation)
        & (func.coalesce(func.json_extract(ExecutionTarget.provider_metadata,
                '$.managed_inventory'), '{}') == func.json(json.dumps(previous)))
    )


class PreloadController:
    def __init__(self, session_factory, *, prewarm=None, quiesce=None):
        self.session_factory = session_factory
        self.prewarm = prewarm
        self.quiesce = quiesce
        self.tasks = {}
        self.lock = asyncio.Lock()
        self.closed = False
        self.preview_slots = asyncio.Semaphore(2)

    async def _compile_native(self, selection, http_request, session):
        from schemas import JobCreate
        if selection.kind != "workflow" or isinstance(selection.workflow_request, JobCreate):
            return None
        from services.nextflow import compile_native_workflow_provision_request
        try:
            return await compile_native_workflow_provision_request(selection.workflow_request, http_request, session)
        except ValueError as exc:
            raise ExecutionTargetError("Native runtime preview unavailable; preview again with valid controls") from exc

    async def preview(self, session, target_id, selection, *, http_request=None):
        compiled_plan = await self._compile_native(selection, http_request, session)
        target = TargetSnapshot.capture(await get_target(session, target_id))
        await session.rollback()
        try:
            preview, _ = await self._preview(selection, target, compiled_plan=compiled_plan)
            return preview
        except Exception as exc:
            raise ExecutionTargetError("Runtime preview unavailable; verify reviewed model and managed assets") from exc

    async def _preview(self, selection, target, *, compiled_plan=None):
        from .cache import independent_preview
        # Cancellation must not release a slot while its planning thread runs.
        async with self.preview_slots:
            kwargs = {'compiled_plan': compiled_plan} if compiled_plan is not None else {}
            task = asyncio.create_task(asyncio.to_thread(independent_preview, selection, target, **kwargs))
            try:
                return await asyncio.shield(task)
            except asyncio.CancelledError:
                while not task.done():
                    try:
                        await asyncio.shield(task)
                    except asyncio.CancelledError:
                        continue
                    except Exception:
                        break
                if not task.cancelled():
                    task.exception()
                raise
            except Exception as exc:
                raise ExecutionTargetError("Runtime preview unavailable; verify reviewed model and managed assets") from exc

    async def start(self, session, target_id, request, *, retry_operation_id=None, http_request=None):
        async with self.lock:
            if self.closed:
                raise ExecutionTargetError("Preload service is stopping")
            target = await get_target(session, target_id)
            previous = (target.provider_metadata or {}).get("preload", {})
            if retry_operation_id is not None:
                if (previous.get("operation_id") != retry_operation_id
                        or previous.get("phase") not in {"failed", "cancelled"}
                        or previous.get("recovery_required")):
                    raise ExecutionTargetError("Provision recovery requires confirmed remote quiescence before retry")
            if not target.active or target.state != "ready" or not inventory_fresh(target):
                raise ExecutionTargetError("Preload requires an attached ready worker with current inventory")
            target = TargetSnapshot.capture(target)
            independent = isinstance(request, (ProvisionRequest, WorkflowProvisionRequest, WorkflowPackRequest))
            selection = (WorkflowPackSelection(kind="workflow_pack", workflow_id=request.workflow_id, component_ids=request.component_ids)
                if isinstance(request, WorkflowPackRequest) else
                WorkflowProvisionSelection(kind="workflow", workflow_request=request.workflow_request)
                if isinstance(request, WorkflowProvisionRequest) else
                ProvisionSelection(kind=request.kind, model_id=request.model_id)
                if isinstance(request, ProvisionRequest) else None)
            admitted_plan = None
            snapshot, command = None, None
            native_invocation = None
            compiled_plan = None
            if independent:
                compiled_plan = await self._compile_native(selection, http_request, session)
                await session.rollback()
                revision, tree = await asyncio.to_thread(current_source_identity)
                preview, entries = await self._preview(selection, target, compiled_plan=compiled_plan)
                if preview.preview_sha256 != request.preview_sha256:
                    raise ExecutionTargetError("Provision preview changed; preview again")
                if preview.blockers:
                    raise ExecutionTargetError("Provision preview has unresolved dependency blockers")
                digest = preview.preview_sha256
                if await asyncio.to_thread(current_source_identity) != (revision, tree):
                    raise ExecutionTargetError("Source identity changed during preload")
                # Bind the exact published declarations. Actual acquisition
                # checks received bytes; metadata touches do not rescan assets.
                admitted_plan = (digest, tuple(entries))
            else:
                job = await session.get(Job, request.job_id)
                if job is None:
                    raise ExecutionTargetError("Saved recipe Job does not exist")
                snapshot = recipe_snapshot(job)
                digest = recipe_digest(snapshot)
                await session.rollback()
                try:
                    revision, tree = await asyncio.to_thread(current_source_identity)
                    if snapshot.execution_source_revision and (snapshot.execution_source_revision,
                            snapshot.execution_source_tree) != (revision, tree):
                        raise ExecutionTargetError("Saved Job source differs from current source; choose a current recipe")
                    native_invocations = []
                    command = await asyncio.to_thread(compile_recipe, snapshot,
                        native_invocations=native_invocations)
                    if len(native_invocations) != 1:
                        raise ExecutionTargetError("Saved Job did not compile one native invocation")
                    native_invocation = native_invocations[0]
                    identity = native_invocation.source_identity
                    if identity is None or (identity.revision, identity.tree) != (revision, tree):
                        raise ExecutionTargetError("Prewarm source identity does not match current committed source")
                except ExecutionTargetError:
                    raise
                except Exception as exc:
                    raise ExecutionTargetError("Saved Job cannot compile a cache recipe on this source") from exc
            operation_id = str(uuid.uuid4())
            now = datetime.utcnow()
            progress = PreloadProgress(operation_id=operation_id, job_id=None if independent else request.job_id, selection=selection,
                source_revision=revision, source_tree=tree, request_sha256=digest,
                phase="checking", message="Planning selected downloads", started_at=now, updated_at=now,
                endpoint_sha256=hashlib.sha256(json.dumps(endpoint(target)).encode()).hexdigest(),
                artifact_progress=[dict(r.model_dump(), state="pending") for r in preview.artifacts] if independent else [])
            retry_fence = ([ExecutionTarget.provider_metadata["preload"]["operation_id"].as_string() == retry_operation_id]
                           if retry_operation_id is not None else [])
            admitted = await session.execute(update(ExecutionTarget).where(admission_clause(target), *retry_fence).values(
                provider_metadata=func.json_set(ExecutionTarget.provider_metadata, "$.preload",
                    func.json(compact_preload_json(progress)),
                    "$.preload_artifact_summary", func.json(json.dumps(artifact_summary(progress))),
                    "$.preload_cached_artifact_count", len(progress.artifacts))).execution_options(synchronize_session=False))
            if admitted.rowcount != 1:
                await session.rollback()
                raise ExecutionTargetError("Worker inventory, endpoint, or activity changed; refresh and retry")
            await session.commit()
            connection = RemoteConnection.from_target(target)
            expected_endpoint = endpoint(target)
            self.tasks[operation_id] = asyncio.create_task(self._run(target_id, progress, snapshot,
                command, connection, expected_endpoint,
                native_invocation=native_invocation, compiled_plan=compiled_plan,
                admitted_plan=admitted_plan), name=f"preload-{operation_id}")
            response = await target_status(session, target_id)
            await session.rollback()
            return response

    async def _publish(self, session, target_id, progress, expected_endpoint=None, *, delta=None,
                       summary=None, reset=False):
        fence = []
        if expected_endpoint is not None:
            host, port, username, root, key = expected_endpoint
            fence = [ExecutionTarget.host == host, ExecutionTarget.port == port,
                ExecutionTarget.username == username, ExecutionTarget.remote_root == root,
                ExecutionTarget.host_key_sha256 == key, ExecutionTarget.active.is_(True),
                ExecutionTarget.state == "ready"]
        if not progress.cancel_requested:
            fence.append(func.coalesce(ExecutionTarget.provider_metadata["preload"]["cancel_requested"].as_boolean(), False).is_(False))
        if delta is None:
            metadata = func.json_set(ExecutionTarget.provider_metadata, "$.preload", func.json(compact_preload_json(progress)))
        else:
            metadata = ExecutionTarget.provider_metadata
            if len(progress.artifact_progress) > manifest_store.COMPACT_ARTIFACT_INLINE_LIMIT:
                prog_sha, _ = manifest_store.put_json([row.model_dump(mode='json') for row in progress.artifact_progress])
                metadata = func.json_set(
                    func.json_remove(metadata, '$.preload.artifact_progress'),
                    '$.preload.artifact_progress_sha256', prog_sha,
                    '$.preload.artifact_progress_count', len(progress.artifact_progress),
                )
            else:
                if reset:
                    metadata = func.json_set(
                        func.json_remove(metadata, '$.preload.artifact_progress_sha256', '$.preload.artifact_progress_count'),
                        '$.preload.artifact_progress',
                        func.json(json.dumps([row.model_dump() for row in progress.artifact_progress])),
                    )
                # Bounded JSON row writes; no full-array bind/read/validation on events.
                for offset in range(0, len(delta), 40):
                    args = []
                    for index, row in delta[offset:offset + 40]:
                        args.extend((f'$.preload.artifact_progress[{index}]', func.json(row.model_dump_json())))
                    metadata = func.json_set(metadata, *args)
                    changed = await session.execute(update(ExecutionTarget).where(
                        ExecutionTarget.id == target_id,
                        ExecutionTarget.provider_metadata['preload']['operation_id'].as_string() == progress.operation_id,
                        *fence,
                    ).values(provider_metadata=metadata).execution_options(synchronize_session=False))
                    if changed.rowcount != 1:
                        await session.rollback()
                        raise ExecutionTargetError('Preload operation was superseded')
                    metadata = ExecutionTarget.provider_metadata
            metadata = func.json_set(metadata, '$.preload.phase', progress.phase,
                '$.preload.artifact', progress.artifact, '$.preload.message', progress.message,
                '$.preload.updated_at', progress.updated_at.isoformat())
        metadata = func.json_set(metadata,
            "$.preload.sequence", func.coalesce(ExecutionTarget.provider_metadata["preload"]["sequence"].as_integer(), 0) + 1,
            "$.preload_artifact_summary", func.json(json.dumps(summary if summary is not None else artifact_summary(progress))),
            "$.preload_cached_artifact_count", len(progress.artifacts))
        if progress.selection is not None and progress.phase == "source_download_ready":
            if expected_endpoint is None:
                raise ExecutionTargetError("Worker identity or activity changed during preload")
            observed = compact_artifact_inventory_dict(dict(operation_id=progress.operation_id,
                selection=progress.selection.model_dump(mode="json"), observed_at=progress.updated_at.isoformat(),
                artifacts=[r.model_dump() for r in progress.artifacts],
                endpoint_sha256=hashlib.sha256(json.dumps(expected_endpoint).encode()).hexdigest()))
            metadata = func.json_set(metadata, "$.artifact_inventory", func.json(json.dumps(observed)))
        changed = await session.execute(update(ExecutionTarget).where(
            *fence, ExecutionTarget.id == target_id,
            ExecutionTarget.provider_metadata["preload"]["operation_id"].as_string() == progress.operation_id,
            ExecutionTarget.provider_metadata["preload"]["phase"].as_string().in_(PRELOAD_ACTIVE_PHASES),
        ).values(provider_metadata=metadata).execution_options(synchronize_session=False))
        if changed.rowcount != 1:
            await session.rollback()
            raise ExecutionTargetError("Preload operation was superseded")
        await session.commit()
        # Compact committed readback, including the SQL-owned operation sequence.
        status = await target_status(session, target_id)
        progress.sequence = status.preload.sequence
        return status.preload

    async def _run(self, target_id, progress, snapshot, command, connection, expected_endpoint,
                   *, native_invocation=None, compiled_plan=None, admitted_plan=None):
        remote_started = False
        try:
            connection = replace(connection, provision_operation_id=progress.operation_id)
            async def check_fence(*, source=True):
                async with self.session_factory() as session:
                    # Do not load inventories, capabilities or artifact rosters
                    # at the repeated transport fence.
                    columns = ('id', 'host', 'port', 'username', 'remote_root',
                               'host_key_sha256', 'active', 'state')
                    from db_dialect import json_text

                    row = (await session.execute(select(
                        *(getattr(ExecutionTarget, key) for key in columns),
                        json_text(ExecutionTarget.provider_metadata, 'inventory'),
                        json_text(ExecutionTarget.provider_metadata, 'preload', 'operation_id'),
                        json_text(ExecutionTarget.provider_metadata, 'preload', 'phase'),
                        json_text(ExecutionTarget.provider_metadata, 'preload', 'cancel_requested'),
                    ).where(ExecutionTarget.id == target_id))).one_or_none()
                    if row is None:
                        raise ExecutionTargetError("Worker identity or activity changed during preload")
                    target = SimpleNamespace(**dict(zip(columns, row[:len(columns)])),
                        provider_metadata={'inventory': json.loads(row[len(columns)] or '{}')})
                    inventory = target.provider_metadata['inventory']
                    raw_cancel = row[-1]
                    cancel_requested = raw_cancel not in (None, False, 0, "", "0", "false", "False")
                    current = dict(operation_id=row[-3], phase=row[-2], cancel_requested=cancel_requested)
                    if current.get("cancel_requested"):
                        raise asyncio.CancelledError()
                    if (not target.active or target.state != "ready" or not inventory_fresh(target)
                            or inventory.get("present") is not True or inventory.get("running") is not True
                            or endpoint(target) != expected_endpoint
                            or current.get("operation_id") != progress.operation_id
                            or current.get("phase") not in PRELOAD_ACTIVE_PHASES):
                        raise ExecutionTargetError("Worker identity or activity changed during preload")
                    if snapshot is not None:
                        job = await session.get(Job, snapshot.id, populate_existing=True)
                        if job is None or recipe_digest(job) != progress.request_sha256:
                            raise ExecutionTargetError("Saved recipe changed during preload")
                if source and await asyncio.to_thread(current_source_identity) != (progress.source_revision, progress.source_tree):
                    raise ExecutionTargetError("Source identity changed during preload")

            progress_lock = asyncio.Lock()
            summary = artifact_summary(progress)

            async def publish(event):
                async with progress_lock:
                    return await publish_locked(event)

            async def publish_locked(event):
                nonlocal summary
                # Pure display progress retains the operation/recipe/worker
                # fence. Source is checked at acquisition and final publication.
                await check_fence(source=False)
                # Validate the closed projection; raw stderr/path/command never enters UI.
                from .contracts import ProvisionArtifactProgress, ArtifactSummary
                event = dict(event)
                roster = event.pop('artifact_progress', None)
                supplied_summary = event.pop('artifact_summary', None)
                changes = event.pop('artifact_delta', [])
                # Validate scalars without visiting the retained roster.
                scalars = {key: value for key, value in progress.__dict__.items()
                           if key not in {'artifact_progress', 'artifacts'}}
                validated = PreloadProgress.model_validate({**scalars, **event, 'updated_at': datetime.utcnow()})
                if validated.phase not in {"checking", "transferring", "verifying"}:
                    raise ExecutionTargetError("Cache callback supplied a terminal phase")
                if roster is not None:
                    if changes:
                        raise ValueError('Progress cannot reset and change a roster together')
                    rows = [ProvisionArtifactProgress.model_validate(row) for row in roster]
                    candidate_summary = artifact_summary({'artifact_progress': rows})
                else:
                    rows = progress.artifact_progress
                    candidate_summary = dict(summary)
                delta, seen = [], set()
                for index, raw in changes:
                    if type(index) is not int or not 0 <= index < len(rows) or index in seen:
                        raise ValueError('Invalid artifact progress index')
                    seen.add(index)
                    row = ProvisionArtifactProgress.model_validate(raw)
                    previous = rows[index]
                    if (row.name, row.sha256, row.size_bytes) != (previous.name, previous.sha256, previous.size_bytes):
                        raise ValueError('Artifact progress declaration changed')
                    candidate_summary['verified_count'] += int(row.state == 'verified') - int(previous.state == 'verified')
                    candidate_summary['verified_bytes'] += row.size_bytes * (int(row.state == 'verified') - int(previous.state == 'verified'))
                    delta.append((index, row))
                if supplied_summary is not None:
                    checked = ArtifactSummary.model_validate(supplied_summary).model_dump()
                    if checked != candidate_summary:
                        raise ValueError('Artifact progress aggregate mismatch')
                progress.phase, progress.artifact, progress.message = validated.phase, validated.artifact, validated.message
                progress.updated_at = validated.updated_at
                if roster is not None:
                    progress.artifact_progress = rows
                for index, row in delta:
                    rows[index] = row
                summary = candidate_summary
                async with self.session_factory() as session:
                    return await self._publish(session, target_id, progress, expected_endpoint=expected_endpoint,
                                               delta=delta, summary=summary, reset=roster is not None)

            await check_fence()
            if progress.selection is not None:
                from .cache import provision_cache
                async with self.session_factory() as session:
                    if admitted_plan is None:
                        target = TargetSnapshot.capture(await get_target(session, target_id))
                    else:
                        from db_dialect import json_text

                        row = (await session.execute(select(
                            ExecutionTarget.provider,
                            ExecutionTarget.provider_instance_id,
                            json_text(ExecutionTarget.capabilities, 'critical_runtime_binding'),
                        ).where(ExecutionTarget.id == target_id))).one_or_none()
                        provider_name, instance_id = _resolve_target_provider(
                            target_id,
                            row[0] if row else None,
                            row[1] if row else (connection.colab_endpoint if connection.provider == "colab" else None),
                            fallback_provider=connection.provider,
                        )
                        binding = row[2] if row else None
                        target = TargetSnapshot(
                            target_id,
                            *expected_endpoint,
                            capabilities={'critical_runtime_binding': json.loads(binding or '{}')},
                            provider=provider_name,
                            provider_instance_id=instance_id,
                        )
                if admitted_plan is None:
                    preview, entries = await self._preview(progress.selection, target, compiled_plan=compiled_plan)
                    digest = preview.preview_sha256
                else:
                    digest, entries = admitted_plan
                if digest != progress.request_sha256:
                    raise ExecutionTargetError("Provision preview changed; preview again")
                remote_started = True
                download_options = dict(selection=progress.selection,
                    source_identity=(progress.source_revision, progress.source_tree),
                    backend=(target.capabilities or {}).get('critical_runtime_binding', {})
                        .get('environment', {}).get('BMS_CONTAINER_BACKEND'))
                prepared = await provision_cache(connection=connection, entries=entries,
                    operation_id=progress.operation_id, progress=publish, check_fence=check_fence,
                    **download_options)
                receipt = dict(source_revision=progress.source_revision, source_tree=progress.source_tree,
                    artifacts=prepared['artifacts'] if isinstance(prepared, dict) else prepared)
                if isinstance(prepared, dict):
                    if 'preparation' in prepared:
                        receipt['preparation'] = prepared['preparation']
                    if 'source_artifact' in prepared:
                        receipt['source_artifact'] = prepared['source_artifact']
            else:
                prewarm = self.prewarm
                if prewarm is None:
                    from .cache import prewarm_cache
                    prewarm = prewarm_cache
                remote_started = True
                receipt = await prewarm(connection=connection, job=snapshot, command=command,
                    native_invocation=native_invocation,
                    source_revision=progress.source_revision, source_tree=progress.source_tree,
                    operation_id=progress.operation_id, progress=publish, check_fence=check_fence)
            await check_fence()
            if (receipt.get("source_revision"), receipt.get("source_tree")) != (progress.source_revision, progress.source_tree):
                raise ExecutionTargetError("Cache source verification failed")
            progress.artifacts = [CachedArtifactReceipt.model_validate(row) for row in receipt.get("artifacts", [])]
            from .contracts import ProvisionArtifactProgress
            progress.artifact_progress = [ProvisionArtifactProgress(**r.model_dump(), state="verified") for r in progress.artifacts]
            progress.phase = "source_download_ready"
            progress.artifact = None
            progress.message = "Downloads complete"
            if preparation := receipt.get('preparation'):
                progress.message = (f"Downloads complete; source cached and {preparation['weight_layouts']} "
                    "shared weight layouts prepared")
            progress.updated_at = datetime.utcnow()
            async with self.session_factory() as session:
                await self._publish(session, target_id, progress, expected_endpoint=expected_endpoint)
        except BaseException as exc:
            quiet = not remote_started or await self._quiescent(connection, progress.operation_id)
            async with self.session_factory() as session:
                current = (await get_target(session, target_id)).provider_metadata.get("preload", {})
                if current.get("operation_id") == progress.operation_id:
                    progress.cancel_requested = bool(current.get("cancel_requested")) or isinstance(exc, asyncio.CancelledError)
                progress.message = failure_message(exc, progress.phase)
                progress.phase = ("cancelled" if progress.cancel_requested else "failed") if quiet else "recovery_blocked"
                progress.recovery_required = not quiet
                if not quiet:
                    progress.message = "Remote provisioning quiescence unconfirmed; ownership retained, explicit recovery required"
                for row in progress.artifact_progress:
                    if row.state != "verified":
                        row.state = "interrupted"
                progress.artifact = None
                progress.updated_at = datetime.utcnow()
                try:
                    await self._publish(session, target_id, progress)
                except ExecutionTargetError:
                    pass
            if isinstance(exc, asyncio.CancelledError):
                raise
        finally:
            self.tasks.pop(progress.operation_id, None)

    async def _quiescent(self, connection, operation_id):
        # The transport owner may supply bounded remote-process/boot evidence.
        # Missing support is a retained ownership fence, not successful cancel.
        hook = self.quiesce
        if hook is None:
            from . import transport
            hook = getattr(transport, "quiesce_provision", None)
        if hook is None:
            return False
        try:
            return await asyncio.wait_for(hook(connection, operation_id), timeout=30) is True
        except (Exception, asyncio.CancelledError):
            return False

    async def cancel(self, session, target_id, operation_id):
        async with self.lock:
            target = await get_target(session, target_id)
            raw = (target.provider_metadata or {}).get("preload", {})
            if raw.get("operation_id") != operation_id:
                raise ExecutionTargetError("Provision operation was superseded")
            progress = PreloadProgress.model_validate(hydrate_preload_dict(raw))
            if progress.phase not in PRELOAD_ACTIVE_PHASES:
                return _target_response(target)
            connection = RemoteConnection.from_target(target)
            original_endpoint = progress.endpoint_sha256
            current_endpoint = hashlib.sha256(json.dumps(endpoint(target)).encode()).hexdigest()
            progress.cancel_requested = True
            progress.phase = "cancelling"
            progress.message = "Cancellation requested; awaiting remote provisioning quiescence"
            progress.updated_at = datetime.utcnow()
            await self._publish(session, target_id, progress)
            task = self.tasks.get(operation_id)
            if task is not None:
                task.cancel()
                await asyncio.gather(task, return_exceptions=True)
            # The run task normally publishes its own result. After a restart
            # there is no local task; the same explicit action reconciles it.
            await session.rollback()
            target = await get_target(session, target_id)
            latest = (target.provider_metadata or {}).get("preload", {})
            if latest.get("operation_id") != operation_id:
                raise ExecutionTargetError("Provision operation was superseded")
            progress = PreloadProgress.model_validate(hydrate_preload_dict(latest))
            await session.rollback()
            if progress.phase in PRELOAD_ACTIVE_PHASES:
                quiet = (original_endpoint is not None and original_endpoint == current_endpoint
                         and await self._quiescent(connection, operation_id))
                progress.phase = "cancelled" if quiet else "recovery_blocked"
                progress.recovery_required = not quiet
                progress.message = ("Remote provisioning stopped; verified cache objects retained for explicit retry" if quiet else
                    "Remote provisioning quiescence unconfirmed; ownership retained, explicit recovery required")
                for artifact in progress.artifact_progress:
                    if artifact.state != "verified":
                        artifact.state = "interrupted"
                progress.artifact = None
                progress.updated_at = datetime.utcnow()
                await self._publish(session, target_id, progress)
            response = await target_status(session, target_id)
            await session.rollback()
            return response

    async def refresh_inventory(self, session, target_id, *, summary=False):
        from .managed_inventory import (
            observe_releases, endpoint_digest, project_inventory, saved_manifests,
            compact_managed_inventory_payload,
        )
        async with self.lock:
            if self.closed:
                raise ExecutionTargetError('Preload service is stopping')
            target = await get_target(session, target_id)
            activated_at = target.activated_at
            previous = deepcopy((target.provider_metadata or {}).get('managed_inventory', {}))
            manifests = deepcopy(saved_manifests(target))
            operation = (target.provider_metadata or {}).get('preload', {}).get('operation_id')
            if (not target.active or target.state != 'ready' or not inventory_fresh(target)
                    or await has_target_claims(session, target_id) or await _has_preparation_conflicts(session, target_id)
                    or (target.provider_metadata or {}).get('preload', {}).get('phase') in PRELOAD_ACTIVE_PHASES):
                raise ExecutionTargetError('Inventory refresh requires an idle attached worker with current provider inventory')
            target = TargetSnapshot.capture(target)
            await session.rollback()
            if not isinstance(previous, dict):
                raise ExecutionTargetError('Managed inventory metadata is invalid; provision again')
            if previous.get('manifests') and previous.get('endpoint_sha256') != endpoint_digest(target):
                raise ExecutionTargetError('Managed inventory belongs to a different worker identity; provision again')

            observation_fence = inventory_observation_clause(target, operation, previous, activated_at)

            async def fence():
                async with self.session_factory() as check:
                    row = await get_target(check, target_id)
                    if (endpoint(row) != endpoint(target) or not inventory_fresh(row)
                            or row.activated_at != activated_at
                            or (row.provider_metadata or {}).get('managed_inventory', {}) != previous
                            or not row.active or row.state != 'ready' or await has_target_claims(check, target_id)
                            or (row.provider_metadata or {}).get('preload', {}).get('operation_id') != operation
                            or (row.provider_metadata or {}).get('preload', {}).get('phase') in PRELOAD_ACTIVE_PHASES):
                        raise ExecutionTargetError('Worker identity or activity changed during inventory observation')
            try:
                observed = await observe_releases(RemoteConnection.from_target(target), manifests, fence)
                payload = compact_managed_inventory_payload(manifests, observed, endpoint_digest(target))
                value = func.json_set(ExecutionTarget.provider_metadata,
                    '$.managed_inventory', func.json(json.dumps(payload)), '$.managed_boot_id', str(observed.boot_id))
                changed = await session.execute(update(ExecutionTarget).where(
                    admission_clause(target), target_idle_clause(), observation_fence)
                    .values(provider_metadata=value).execution_options(synchronize_session=False))
                if changed.rowcount != 1:
                    await session.rollback()
                    raise ExecutionTargetError('Worker identity or activity changed during inventory observation')
                await session.commit()
                if summary:
                    from .managed_inventory import read_inventory_summary
                    result = await read_inventory_summary(session, target_id)
                else:
                    result = project_inventory(await get_target(session, target_id))
                await session.rollback()
                return result
            except BaseException as exc:
                await session.rollback()
                # Preserve evidence, but never leave this failed observation fresh.
                # New-work admission is irrelevant to invalidating old evidence.
                invalidated = await session.execute(update(ExecutionTarget).where(observation_fence)
                    .values(provider_metadata=func.json_set(ExecutionTarget.provider_metadata,
                        '$.managed_inventory.refresh_failed', func.json('true')))
                    .execution_options(synchronize_session=False))
                await session.commit()
                if isinstance(exc, asyncio.CancelledError):
                    raise
                if invalidated.rowcount != 1:
                    raise ExecutionTargetError('Managed inventory readback superseded; current observation preserved') from exc
                raise ExecutionTargetError('Managed inventory readback failed; prior observation is stale, explicitly retry') from exc

    async def recover(self):
        async with self.session_factory() as session:
            rows = (await session.scalars(select(ExecutionTarget).where(
                ExecutionTarget.provider_metadata["preload"]["phase"].as_string().in_(PRELOAD_ACTIVE_PHASES)))).all()
            for row in rows:
                progress = PreloadProgress.model_validate(hydrate_preload_dict(row.provider_metadata["preload"]))
                # No remote process observation is inferred from API restart.
                progress.phase = "recovery_blocked"
                progress.recovery_required = True
                for artifact in progress.artifact_progress:
                    if artifact.state != "verified":
                        artifact.state = "interrupted"
                progress.message = "Preload interrupted by service restart; remote quiescence unconfirmed, explicit recovery required"
                progress.updated_at = datetime.utcnow()
                try:
                    await self._publish(session, row.id, progress)
                except ExecutionTargetError:
                    # Another owner already finalized/superseded this operation.
                    continue

    async def close(self):
        self.closed = True
        tasks = list(self.tasks.values())
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
