"""BioModStack standalone background worker entry point (R31).

Owns the background loops separated from the HTTP API process:
1. ExternalImportWorker, BoltzApiJobWorker
2. Vast inventory refresh and remote telemetry sampling
3. GPUOrchestrator (with workflow-adapter readiness wait) and MdReconcilerWorker
4. AnalysisWorker
"""

from __future__ import annotations

import asyncio
import fcntl
import logging
import os
import signal
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Optional

_API_ROOT = Path(__file__).resolve().parent
_REPO_ROOT = _API_ROOT.parent.parent
for _p in (str(_REPO_ROOT), str(_API_ROOT)):
    if _p not in sys.path:
        sys.path.insert(0, _p)

from biomodstack_runtime_profile import install_feature_enabled
from database import Job, async_session, engine as core_engine, init_db
from db_dialect import run_sqlite_maintenance
from experiment_database import experiment_engine, experiment_session_factory, init_experiment_db
from paths import get_data_root
from readiness import http_readiness
from runtime_policy import workflow_launch_block_detail, workflow_launches_allowed
from services.analysis_worker import AnalysisWorker
from services.boltz_api_jobs import BoltzApiJobWorker
from services.external_imports.worker import ExternalImportWorker
from services.gpu_orchestrator import GPUOrchestrator
from services.gpu_stats import get_gpu_stats
from services.md.reconcile import MdReconcilerWorker
from services.remote_execution import colab as colab_client
from services.remote_execution import gcp as gcp_client
from services.remote_execution.colab_proxy_bridge import colab_control_master
from services.remote_execution.targets import (
    invalidate_colab_inventory,
    invalidate_gcp_inventory,
    invalidate_vast_inventory,
    run_colab_inventory_refresh,
    run_gcp_inventory_refresh,
    run_vast_inventory_refresh,
)
from services.remote_execution.telemetry import remote_telemetry
from services.restriction_catalog import catalog_authority
from services.workflow_adapter import workflow_adapter_base_url

logging.basicConfig(level=logging.INFO)
for _noisy in ("httpx", "httpcore"):
    logging.getLogger(_noisy).setLevel(logging.WARNING)
logger = logging.getLogger(__name__)

_orchestrator: GPUOrchestrator | None = None
_analysis_worker: AnalysisWorker | None = None
_external_import_worker: ExternalImportWorker | None = None
_boltz_api_job_worker: BoltzApiJobWorker | None = None
_md_reconciler: MdReconcilerWorker | None = None
_adapter_wait_task: asyncio.Task[None] | None = None


async def _orchestrator_launch_job(job_id, model_id, mode, params, output_dir):
    """Delegate a scheduler-owned job whose durable state is already running."""
    from services.nextflow import launch_nextflow_job_detached

    logger.info("[ORCHESTRATOR] Launching job %s on GPU %s", job_id, params.get("gpu_id", 0))
    launch_nextflow_job_detached(
        job_id=job_id,
        model_id=model_id,
        mode=mode,
        params=params,
        output_dir=output_dir,
        allow_running_job=True,
    )


async def _start_workflow_orchestrator() -> None:
    global _orchestrator
    if _orchestrator is not None:
        return
    _orchestrator = GPUOrchestrator(
        db_session_factory=async_session,
        get_gpu_stats_fn=get_gpu_stats,
        launch_nextflow_job_fn=_orchestrator_launch_job,
        poll_interval=3.0,
    )
    await _orchestrator.start()
    logger.info("[WORKER] GPU Orchestrator started")


async def _wait_and_start_workflow_orchestrator(
    *,
    poll_interval_seconds: float = 0.5,
) -> None:
    """Wait until the workflow adapter answers, then start the scheduler once."""
    base_url = workflow_adapter_base_url()
    if not base_url:
        await _start_workflow_orchestrator()
        return
    health_url = f"{base_url}/api/workflow-adapter/health"
    while True:
        ready, _ = await http_readiness(health_url)
        if ready:
            await _start_workflow_orchestrator()
            return
        await asyncio.sleep(max(0.05, float(poll_interval_seconds)))


async def wait_for_workflow_adapter_admission(
    *,
    timeout_seconds: float = 30.0,
    poll_interval_seconds: float = 0.25,
) -> None:
    """Block scheduler admission until the configured adapter answers health probes."""
    base_url = workflow_adapter_base_url()
    if not base_url:
        return
    health_url = f"{base_url}/api/workflow-adapter/health"
    loop = asyncio.get_running_loop()
    deadline = loop.time() + max(0.0, float(timeout_seconds))
    last_status = "unavailable"
    while True:
        ready, last_status = await http_readiness(health_url)
        if ready:
            return
        if loop.time() >= deadline:
            raise RuntimeError(
                f"Configured workflow adapter is not ready for scheduler admission: {last_status}"
            )
        await asyncio.sleep(max(0.0, float(poll_interval_seconds)))


def _worker_lock_path() -> Path:
    return get_data_root() / ".biomodstack-worker.lock"


class WorkerRuntime:
    """Lifecycle owner for the standalone BioModStack background worker."""

    def __init__(self, *, acquire_lock: bool = True) -> None:
        self._acquire_lock = acquire_lock
        self._lock_fd: Optional[int] = None
        self._vast_inventory_stop: asyncio.Event | None = None
        self._vast_inventory_task: asyncio.Task[None] | None = None
        self._colab_inventory_stop: asyncio.Event | None = None
        self._colab_inventory_task: asyncio.Task[None] | None = None
        self._gcp_inventory_stop: asyncio.Event | None = None
        self._gcp_inventory_task: asyncio.Task[None] | None = None
        self._remote_telemetry_stop: asyncio.Event | None = None
        self._remote_telemetry_task: asyncio.Task[None] | None = None
        self._launch_context_stop: asyncio.Event | None = None
        self._launch_context_task: asyncio.Task[None] | None = None
        self._sqlite_maintenance_stop: asyncio.Event | None = None
        self._sqlite_maintenance_task: asyncio.Task[None] | None = None
        self._started = False

    def _claim_single_owner_lock(self) -> None:
        if not self._acquire_lock:
            return
        lock_path = _worker_lock_path()
        lock_path.parent.mkdir(parents=True, exist_ok=True)
        fd = os.open(str(lock_path), os.O_CREAT | os.O_RDWR, 0o600)
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError as exc:
            os.close(fd)
            raise RuntimeError(
                f"Another biomodstack-worker instance already holds {lock_path}"
            ) from exc
        os.ftruncate(fd, 0)
        os.write(fd, f"{os.getpid()}\n".encode("ascii"))
        self._lock_fd = fd

    def _release_single_owner_lock(self) -> None:
        fd = self._lock_fd
        self._lock_fd = None
        if fd is not None:
            try:
                fcntl.flock(fd, fcntl.LOCK_UN)
            except OSError:
                pass
            try:
                os.close(fd)
            except OSError:
                pass

    async def start(self) -> None:
        global _orchestrator
        global _analysis_worker
        global _external_import_worker
        global _boltz_api_job_worker
        global _md_reconciler
        global _adapter_wait_task

        if self._started:
            return

        self._claim_single_owner_lock()
        try:
            catalog_authority.require()
            await init_db()
            await init_experiment_db()

            protein_compute_enabled = install_feature_enabled("protein_compute")

            # Loop group 1: external-import and Boltz API.
            _external_import_worker = ExternalImportWorker(async_session, poll_interval=2.0)
            await _external_import_worker.start()
            logger.info("[WORKER] External result import worker started")

            if protein_compute_enabled:
                _boltz_api_job_worker = BoltzApiJobWorker(async_session)
                await _boltz_api_job_worker.start()
                logger.info("[WORKER] Boltz API submission worker started")

            else:
                _boltz_api_job_worker = None

            # Loop group 2: Vast, Colab & GCP inventory refresh and remote telemetry sampling.
            async with async_session() as inventory_session:
                await invalidate_vast_inventory(inventory_session)
                if colab_client.is_configured():
                    await invalidate_colab_inventory(inventory_session)
                if gcp_client.is_configured():
                    await invalidate_gcp_inventory(inventory_session)
            self._vast_inventory_stop = asyncio.Event()
            import inspect as _inspect
            def _inv_kwargs(fn, val: bool) -> dict[str, bool]:
                try:
                    return {"invalidate": val} if "invalidate" in _inspect.signature(fn).parameters else {}
                except (TypeError, ValueError):
                    return {}
            self._vast_inventory_task = asyncio.create_task(
                run_vast_inventory_refresh(async_session, self._vast_inventory_stop, **_inv_kwargs(run_vast_inventory_refresh, False)),
                name="vast-inventory-refresh",
            )
            # Always start Colab refresh loop so credentials added after worker
            # startup are picked up automatically on the next 60s tick.
            self._colab_inventory_stop = asyncio.Event()
            self._colab_inventory_task = asyncio.create_task(
                run_colab_inventory_refresh(
                    async_session,
                    self._colab_inventory_stop,
                    **_inv_kwargs(run_colab_inventory_refresh, not colab_client.is_configured()),
                ),
                name="colab-inventory-refresh",
            )
            # Always start GCP refresh loop so gcp.env credentials added after
            # worker startup are picked up automatically on the next 60s tick.
            self._gcp_inventory_stop = asyncio.Event()
            self._gcp_inventory_task = asyncio.create_task(
                run_gcp_inventory_refresh(
                    async_session,
                    self._gcp_inventory_stop,
                    **_inv_kwargs(run_gcp_inventory_refresh, not gcp_client.is_configured()),
                ),
                name="gcp-inventory-refresh",
            )
            self._remote_telemetry_stop = asyncio.Event()
            self._remote_telemetry_task = asyncio.create_task(
                remote_telemetry.run(async_session, self._remote_telemetry_stop),
                name="remote-telemetry",
            )

            # Loop group 3: GPU scheduler and MD reconciler together.
            _orchestrator = None
            _adapter_wait_task = None
            if workflow_launches_allowed():
                _md_reconciler = MdReconcilerWorker(async_session, poll_interval=5.0)
                await _md_reconciler.start()
                logger.info("[WORKER] MD lifecycle reconciler started")

                adapter_url = workflow_adapter_base_url()
                if not adapter_url:
                    await _start_workflow_orchestrator()
                else:
                    adapter_ready, adapter_status = await http_readiness(
                        f"{adapter_url}/api/workflow-adapter/health"
                    )
                    if adapter_ready:
                        await _start_workflow_orchestrator()
                    else:
                        logger.warning(
                            "[WORKER] Workflow adapter not ready (%s); deferring GPU Orchestrator until adapter answers",
                            adapter_status,
                        )
                        _adapter_wait_task = asyncio.create_task(
                            _wait_and_start_workflow_orchestrator(),
                            name="workflow-adapter-admission-wait",
                        )
            else:
                _md_reconciler = None
                logger.warning("[WORKER] %s", workflow_launch_block_detail("start the GPU workflow scheduler"))

            # Loop group 4: Analysis worker.
            _analysis_worker = AnalysisWorker(
                db_session_factory=async_session,
                poll_interval=2.0,
            )
            await _analysis_worker.start()
            logger.info("[WORKER] Analysis worker started")

            # Loop group 5: Launch-context stale-claim recovery and binding publication (R35).
            self._launch_context_stop = asyncio.Event()
            self._launch_context_task = asyncio.create_task(
                _run_launch_context_recovery_loop(self._launch_context_stop),
                name="launch-context-recovery",
            )
            logger.info("[WORKER] Launch-context recovery/binding loop started")

            # Loop group 6: Periodic SQLite WAL checkpoint & daily PRAGMA optimize.
            self._sqlite_maintenance_stop = asyncio.Event()
            self._sqlite_maintenance_task = asyncio.create_task(
                _run_sqlite_maintenance_loop(self._sqlite_maintenance_stop),
                name="sqlite-maintenance",
            )
            logger.info("[WORKER] SQLite maintenance loop started")
            self._started = True
        except Exception:
            await self.stop()
            raise

    async def stop(self) -> None:
        global _orchestrator
        global _analysis_worker
        global _external_import_worker
        global _boltz_api_job_worker
        global _md_reconciler
        global _adapter_wait_task

        try:
            if _adapter_wait_task is not None:
                _adapter_wait_task.cancel()
                await asyncio.gather(_adapter_wait_task, return_exceptions=True)
                _adapter_wait_task = None
            if self._remote_telemetry_stop is not None:
                self._remote_telemetry_stop.set()
            if self._vast_inventory_stop is not None:
                self._vast_inventory_stop.set()
            if self._colab_inventory_stop is not None:
                self._colab_inventory_stop.set()
            if self._gcp_inventory_stop is not None:
                self._gcp_inventory_stop.set()
            if self._launch_context_stop is not None:
                self._launch_context_stop.set()
            if self._sqlite_maintenance_stop is not None:
                self._sqlite_maintenance_stop.set()
            poll_tasks = [
                task
                for task in (
                    self._remote_telemetry_task,
                    self._vast_inventory_task,
                    self._colab_inventory_task,
                    self._gcp_inventory_task,
                    self._launch_context_task,
                    self._sqlite_maintenance_task,
                )
                if task is not None
            ]
            for task in poll_tasks:
                task.cancel()
            if poll_tasks:
                await asyncio.gather(*poll_tasks, return_exceptions=True)
            self._remote_telemetry_task = None
            self._vast_inventory_task = None
            self._colab_inventory_task = None
            self._gcp_inventory_task = None
            self._launch_context_task = None
            self._sqlite_maintenance_task = None
            self._remote_telemetry_stop = None
            self._vast_inventory_stop = None
            self._colab_inventory_stop = None
            self._gcp_inventory_stop = None
            self._launch_context_stop = None
            self._sqlite_maintenance_stop = None

            if _orchestrator is not None:
                await _orchestrator.stop()
                _orchestrator = None
                logger.info("[WORKER] GPU Orchestrator stopped")
            # Drain in-flight remote result pulls and detached launches before
            # releasing the single-owner worker lock.
            try:
                from services.remote_execution import executor as _remote_executor
                from services import nextflow as _nextflow_service
                raw_return_tasks = getattr(_remote_executor, "_result_return_tasks", ())
                raw_launch_tasks = getattr(_nextflow_service, "_detached_launch_tasks", ())
                return_iter = raw_return_tasks.values() if isinstance(raw_return_tasks, dict) else raw_return_tasks
                launch_iter = raw_launch_tasks.values() if isinstance(raw_launch_tasks, dict) else raw_launch_tasks
                background_tasks = [
                    task
                    for task in (*list(return_iter), *list(launch_iter))
                    if task is not None and not task.done()
                ]
                for task in background_tasks:
                    task.cancel()
                if background_tasks:
                    await asyncio.gather(*background_tasks, return_exceptions=True)
            except Exception:
                logger.warning("[WORKER] Failed draining background remote tasks on shutdown", exc_info=True)
            try:
                await colab_control_master.close_all()
            except Exception:
                logger.warning("[WORKER] Failed closing Colab SSH ControlMasters on shutdown", exc_info=True)
            if _md_reconciler is not None:
                await _md_reconciler.stop()
                _md_reconciler = None
                logger.info("[WORKER] MD lifecycle reconciler stopped")
            if _analysis_worker is not None:
                await _analysis_worker.stop()
                _analysis_worker = None
                logger.info("[WORKER] Analysis worker stopped")
            if _boltz_api_job_worker is not None:
                await _boltz_api_job_worker.stop()
                _boltz_api_job_worker = None
                logger.info("[WORKER] Boltz API submission worker stopped")
            if _external_import_worker is not None:
                await _external_import_worker.stop()
                _external_import_worker = None
                logger.info("[WORKER] External result import worker stopped")
        finally:
            self._started = False
            self._release_single_owner_lock()


_LAUNCH_CONTEXT_CLAIM_STALE_AFTER = timedelta(minutes=5)


async def run_launch_context_recovery_once(
    *,
    limit: int = 10,
    _cooldown: dict[str, tuple[int | None, float]] | None = None,
) -> tuple[int, int, int]:
    """Recover stale launch-context claims, drain managed dispatches, and reconcile active run groups."""
    import time
    from sqlalchemy import case, exists, func, literal_column, select
    from experiment_models import (
        ExperimentLineageEdge,
        ExperimentRunAttempt,
        ExperimentRunGroup,
        ExperimentWorkflowRun,
    )
    from experiment_services import (
        ExistingJobMaterializer,
        dispatch_pending_outbox,
        reconcile_run_group,
    )
    from services.global_experiments.launch_contexts import (
        publish_consumed_launch_context_bindings,
        recover_stale_typed_launch_context_claims,
    )

    bounded = max(1, min(limit, 100))
    async with experiment_session_factory() as experiment_session:
        async with async_session() as core_session:
            report = await recover_stale_typed_launch_context_claims(
                experiment_session,
                core_session,
                claimed_before=datetime.now(timezone.utc) - _LAUNCH_CONTEXT_CLAIM_STALE_AFTER,
                limit=bounded,
            )
            await experiment_session.commit()
            binding_report = await publish_consumed_launch_context_bindings(
                experiment_session,
                core_session,
                priority_context_ids=tuple(report["consumed_launch_context_ids"]),
                limit=bounded,
            )
    # Drain any pending or interrupted managed-materialization outbox rows (R35).
    lease_owner = f"bms-worker:{os.getpid()}"
    for _ in range(bounded):
        async with experiment_session_factory() as experiment_session:
            async with async_session() as core_session:
                try:
                    dispatched = await dispatch_pending_outbox(
                        experiment_session,
                        ExistingJobMaterializer(core_session),
                        core_session=core_session,
                        lease_owner=lease_owner,
                    )
                except Exception as exc:
                    logger.warning("[WORKER] Managed dispatch materialization failed: %s", exc)
                    break
        if dispatched == 0:
            break
    # Reconcile active run groups and terminal groups with unlinked late outputs
    # against canonical Job truth (zero writes when unchanged).
    async with experiment_session_factory() as experiment_session:
        active_groups = list(
            (
                await experiment_session.execute(
                    select(ExperimentRunGroup.workspace_id, ExperimentRunGroup.resource_id, ExperimentRunGroup.generation)
                    .where(
                        ExperimentRunGroup.state.in_(
                            ("dispatch_pending", "partially_dispatched", "dispatched", "queued", "running")
                        )
                    )
                    .order_by(
                        case((ExperimentRunGroup.state.in_(("running", "dispatch_pending")), 0), else_=1),
                        ExperimentRunGroup.updated_at.desc(),
                    )
                    .limit(bounded)
                )
            ).all()
        )
        late_output_groups = list(
            (
                await experiment_session.execute(
                    select(ExperimentRunGroup.workspace_id, ExperimentRunGroup.resource_id, ExperimentRunGroup.generation)
                    .distinct()
                    .join(
                        ExperimentWorkflowRun,
                        ExperimentWorkflowRun.run_group_id == ExperimentRunGroup.resource_id,
                    )
                    .join(
                        ExperimentRunAttempt,
                        ExperimentRunAttempt.workflow_run_id == ExperimentWorkflowRun.resource_id,
                    )
                    .where(
                        ExperimentRunGroup.state.in_(("completed", "failed", "cancelled")),
                        ExperimentRunAttempt.state.in_((literal_column("'completed'"), literal_column("'failed'"), literal_column("'cancelled'"))),
                        func.json_extract(ExperimentRunAttempt.terminal_receipt_json, literal_column("'$.output_evidence'")).is_not(None),
                        ~exists(
                            select(1).where(
                                ExperimentLineageEdge.source_resource_id == ExperimentRunAttempt.resource_id,
                                ExperimentLineageEdge.edge_mode == "produced",
                                ExperimentLineageEdge.edge_key == "verified-terminal-output",
                            )
                        ),
                    )
                    .order_by(ExperimentRunGroup.updated_at.desc())
                    .limit(max(bounded, 200))
                )
            ).all()
        )
    active_group_ids = {rg_id for _, rg_id, _ in active_groups}
    seen_rg_ids: set[str] = set()
    groups_to_reconcile: list[tuple[str, str, int | None]] = []
    for ws_id, rg_id, rg_gen in [*active_groups, *late_output_groups]:
        if rg_id in seen_rg_ids:
            continue
        seen_rg_ids.add(rg_id)
        groups_to_reconcile.append((ws_id, rg_id, rg_gen))
    now_mono = time.monotonic()
    for workspace_id, run_group_id, before_gen in groups_to_reconcile:
        if _cooldown is not None:
            entry = _cooldown.get(run_group_id)
            if entry is not None and entry[0] == before_gen and entry[1] > now_mono:
                continue
        is_active = run_group_id in active_group_ids
        async with experiment_session_factory() as experiment_session:
            async with async_session() as core_session:
                try:
                    updated_group = await reconcile_run_group(
                        experiment_session,
                        core_session,
                        workspace_id,
                        run_group_id,
                    )
                    linked_late = bool(experiment_session.info.pop("_reconcile_linked_late_outputs", False))
                    if updated_group.generation != before_gen or linked_late:
                        await experiment_session.commit()
                        if _cooldown is not None:
                            _cooldown.pop(run_group_id, None)
                    elif _cooldown is not None:
                        _cooldown[run_group_id] = (before_gen, now_mono + (30.0 if is_active else 600.0))
                except Exception as exc:
                    if _cooldown is not None:
                        _cooldown[run_group_id] = (before_gen, now_mono + 600.0)
                    logger.warning("[WORKER] Run group reconciliation failed for %s: %s", run_group_id, exc)
    return (
        int(report["scanned_count"]),
        int(binding_report["published_count"]),
        int(binding_report["conflict_count"]),
    )


async def _run_launch_context_recovery_loop(
    stop_event: asyncio.Event,
    *,
    poll_interval: float = 2.0,
) -> None:
    reconcile_cooldown: dict[str, tuple[int | None, float]] = {}
    while not stop_event.is_set():
        try:
            await run_launch_context_recovery_once(_cooldown=reconcile_cooldown)
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            logger.warning("[WORKER] Launch-context recovery sweep failed: %s", exc)
        try:
            await asyncio.wait_for(stop_event.wait(), timeout=poll_interval)
        except asyncio.TimeoutError:
            pass


_SQLITE_MAINTENANCE_INTERVAL_SECONDS = 300.0
_SQLITE_OPTIMIZE_INTERVAL_SECONDS = 86_400.0
_ACTIVE_JOB_QUEUE_STATUSES = ("running", "cancelling", "preparing", "queued", "pending_msa")


async def _has_active_jobs(session_factory=None) -> bool:
    from sqlalchemy import select

    sf = session_factory or async_session
    async with sf() as session:
        row = (
            await session.execute(
                select(Job.id)
                .where(Job.queue_status.in_(_ACTIVE_JOB_QUEUE_STATUSES))
                .limit(1)
            )
        ).scalar_one_or_none()
        return row is not None


async def run_sqlite_maintenance_once(
    *,
    db_engine=None,
    exp_engine=None,
    session_factory=None,
    exp_session_factory=None,
    last_optimize_mono: float | None = None,
    now_mono: float | None = None,
    optimize_interval_seconds: float = _SQLITE_OPTIMIZE_INTERVAL_SECONDS,
    prune_idempotency: bool = True,
    idempotency_ttl_seconds: int | None = None,
    now_dt: datetime | None = None,
) -> tuple[dict[str, object], float]:
    """Run one non-blocking SQLite maintenance pass (PASSIVE/TRUNCATE + daily optimize + claim prune)."""
    import time
    from sqlalchemy.exc import OperationalError
    from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

    now = time.monotonic() if now_mono is None else float(now_mono)
    interval = max(0.0, float(optimize_interval_seconds))
    should_optimize = (
        last_optimize_mono is None
        or (now - last_optimize_mono) >= interval
    )
    try:
        idle = not await _has_active_jobs(session_factory=session_factory)
    except Exception as exc:
        logger.warning("[WORKER] Active-job check failed before SQLite maintenance; using PASSIVE: %s", exc)
        idle = False

    target_core = db_engine or core_engine
    target_exp = exp_engine if exp_engine is not None else experiment_engine
    report: dict[str, object] = {"idle": idle, "optimized": should_optimize}
    core_ok = True
    exp_ok = True
    prune_ok = True
    try:
        report["core"] = await run_sqlite_maintenance(target_core, idle=idle, optimize=should_optimize)
    except Exception as exc:
        logger.warning("[WORKER] Core SQLite maintenance failed: %s", exc)
        report["core"] = {"error": str(exc)}
        core_ok = False

    if should_optimize and prune_idempotency and (exp_session_factory is not None or target_exp is not None):
        try:
            from experiment_services import (
                EXPERIMENT_IDEMPOTENCY_CLAIM_DEFAULT_TTL_SECONDS,
                prune_expired_idempotency_claims,
            )
            if exp_session_factory is not None:
                target_exp_sf = exp_session_factory
            elif exp_engine is not None:
                target_exp_sf = async_sessionmaker(exp_engine, class_=AsyncSession, expire_on_commit=False)
            else:
                target_exp_sf = experiment_session_factory
            ttl = (
                int(idempotency_ttl_seconds)
                if idempotency_ttl_seconds is not None
                else EXPERIMENT_IDEMPOTENCY_CLAIM_DEFAULT_TTL_SECONDS
            )
            async with target_exp_sf() as exp_session:
                pruned = await prune_expired_idempotency_claims(
                    exp_session,
                    max_age_seconds=ttl,
                    now_dt=now_dt,
                )
                await exp_session.commit()
            report["idempotency_claims_pruned"] = int(pruned)
        except OperationalError as exc:
            msg = str(exc).lower()
            if ("no such table" in msg or "does not exist" in msg) and "idempotency_claims" in msg:
                report["idempotency_claims_pruned"] = 0
            else:
                logger.warning("[WORKER] Idempotency claim prune failed: %s", exc)
                report["idempotency_prune_error"] = str(exc)
                prune_ok = False
        except Exception as exc:
            logger.warning("[WORKER] Idempotency claim prune failed: %s", exc)
            report["idempotency_prune_error"] = str(exc)
            prune_ok = False

    if target_exp is not None:
        try:
            report["experiments"] = await run_sqlite_maintenance(target_exp, idle=idle, optimize=should_optimize)
        except Exception as exc:
            logger.warning("[WORKER] Experiment SQLite maintenance failed: %s", exc)
            report["experiments"] = {"error": str(exc)}
            exp_ok = False

    if should_optimize:
        if core_ok and exp_ok and prune_ok:
            next_optimize_mono = now
        elif last_optimize_mono is not None:
            next_optimize_mono = last_optimize_mono
        else:
            # Preserve eligibility so the very next maintenance tick retries after transient failure.
            next_optimize_mono = now - interval
    else:
        next_optimize_mono = last_optimize_mono
    return report, float(next_optimize_mono if next_optimize_mono is not None else now)


async def _run_sqlite_maintenance_loop(
    stop_event: asyncio.Event,
    *,
    interval_seconds: float = _SQLITE_MAINTENANCE_INTERVAL_SECONDS,
    optimize_interval_seconds: float = _SQLITE_OPTIMIZE_INTERVAL_SECONDS,
) -> None:
    last_optimize_mono: float | None = None
    wait_seconds = max(1.0, float(interval_seconds))
    while not stop_event.is_set():
        try:
            await asyncio.wait_for(stop_event.wait(), timeout=wait_seconds)
            break
        except asyncio.TimeoutError:
            pass
        try:
            report, last_optimize_mono = await run_sqlite_maintenance_once(
                last_optimize_mono=last_optimize_mono,
                optimize_interval_seconds=optimize_interval_seconds,
            )
            logger.debug("[WORKER] SQLite maintenance pass complete: %s", report)
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            logger.warning("[WORKER] SQLite maintenance loop error: %s", exc)


async def run_worker() -> None:
    stop_event = asyncio.Event()
    loop = asyncio.get_running_loop()

    def _request_stop() -> None:
        if not stop_event.is_set():
            logger.info("[WORKER] Shutdown signal received")
            stop_event.set()

    for sig in (signal.SIGTERM, signal.SIGINT):
        try:
            loop.add_signal_handler(sig, _request_stop)
        except (NotImplementedError, RuntimeError):
            pass

    runtime = WorkerRuntime()
    await runtime.start()
    logger.info("[WORKER] BioModStack background worker ready")
    try:
        await stop_event.wait()
    finally:
        await runtime.stop()


def main() -> int:
    asyncio.run(run_worker())
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
