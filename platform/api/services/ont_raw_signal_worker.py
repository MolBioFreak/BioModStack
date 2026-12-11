from __future__ import annotations

import asyncio
import hashlib
import logging
from pathlib import Path
from typing import Any

from sqlalchemy import select

from database import OntInstrumentRun, OntRawSignalRepresentation
from services.container_cli_environment import container_cli_environment
from services.ont_raw_signal import (
    EXTERNAL_BLOW5_VALIDATION_PROFILE_ID,
    SLOW5_TO_BLOW5_PROFILE_ID,
    apply_source_retention,
    claim_next_derivation,
    claim_next_waveform_lookup,
    close_source_identity,
    complete_external_blow5_validation,
    conversion_partition_groups,
    conversion_semantic_command,
    conversion_unit_commands,
    derivation_cancellation_requested,
    derivation_spawn_admission_lost,
    fail_waveform_lookup,
    finalize_slow5_conversion,
    finish_waveform_lookup,
    publish_derivation,
    raw_signal_runtime_identity,
    recover_expired_derivations,
    renew_derivation_lease,
    renew_waveform_lookup_lease,
    slow5_canonical_roundtrip,
    slow5_output_validation_command,
    stage_slow5_source,
    transition_derivation,
    waveform_spawn_admission_lost,
)
from services.ont_signal_container import (
    force_remove_container,
    inject_container_name,
    terminate_subprocess_group,
)

logger = logging.getLogger(__name__)
RAW_SIGNAL_WAVEFORM_RUNTIME_TIMEOUT_SECONDS = 120.0
RAW_SIGNAL_CHILD_TERMINATE_GRACE_SECONDS = 5.0


class OntRawSignalWorker:
    """Single-owner leased conversion, validation, and publication worker using named read-only containers."""

    def __init__(self, session_factory: Any, *, poll_interval: float = 5.0):
        self._session_factory = session_factory
        self._poll_interval = max(1.0, float(poll_interval))
        self._task: asyncio.Task[None] | None = None
        self._monitor_task: asyncio.Task[None] | None = None
        self._stop = asyncio.Event()
        self._child: asyncio.subprocess.Process | None = None
        self._active_container: tuple[str, str] | None = None

    async def _terminate_child(self) -> None:
        child = self._child
        active = self._active_container
        self._active_container = None
        if active is not None:
            await force_remove_container(active[0], active[1])
        await terminate_subprocess_group(child, grace_seconds=RAW_SIGNAL_CHILD_TERMINATE_GRACE_SECONDS)

    async def start(self) -> None:
        if self._task is not None and not self._task.done():
            return
        async with self._session_factory() as session:
            await recover_expired_derivations(session)
        self._stop.clear()
        self._task = asyncio.create_task(self._run(), name="ont-raw-signal-worker")
        self._monitor_task = asyncio.create_task(
            self._monitor_live_runs(), name="ont-live-pod5-monitor"
        )

    async def stop(self) -> None:
        self._stop.set()
        task = self._task
        monitor_task = self._monitor_task
        self._task = None
        self._monitor_task = None
        for running_task in (task, monitor_task):
            if running_task is None:
                continue
            running_task.cancel()
            try:
                await running_task
            except asyncio.CancelledError:
                pass
        await self._terminate_child()
        self._child = None

    async def _reconcile_live_runs_once(self) -> int:
        from services.ont_run_control import reconcile_instrument_run

        async with self._session_factory() as session:
            run_ids = list(
                (
                    await session.execute(
                        select(OntInstrumentRun.id)
                        .where(
                            OntInstrumentRun.state.in_(("starting", "running", "stopping", "unknown")),
                        )
                        .order_by(OntInstrumentRun.observed_at, OntInstrumentRun.id)
                        .limit(100)
                    )
                ).scalars()
            )
        reconciled = 0
        for run_id in run_ids:
            try:
                await reconcile_instrument_run(str(run_id))
                reconciled += 1
            except asyncio.CancelledError:
                raise
            except Exception:
                logger.exception("ONT live POD5 monitor reconciliation failed: %s", run_id)
        return reconciled

    async def _monitor_live_runs(self) -> None:
        while not self._stop.is_set():
            try:
                await self._reconcile_live_runs_once()
            except asyncio.CancelledError:
                raise
            except Exception:
                logger.exception("ONT live POD5 monitor iteration failed")
            try:
                await asyncio.wait_for(self._stop.wait(), timeout=self._poll_interval)
            except asyncio.TimeoutError:
                pass

    @staticmethod
    def _command_receipt(command: list[str], returncode: int, stdout: bytes, stderr: bytes) -> dict[str, Any]:
        return {
            "argv_sha256": hashlib.sha256("\0".join(command).encode()).hexdigest(),
            "returncode": returncode,
            "stdout_sha256": hashlib.sha256(stdout).hexdigest(),
            "stderr_sha256": hashlib.sha256(stderr).hexdigest(),
        }

    @staticmethod
    def _assert_waveform_command_policy(command: list[str]) -> None:
        if len(command) < 3 or command[1] != "run":
            raise RuntimeError("waveform command is not a container run")
        identity = raw_signal_runtime_identity()
        if [arg for arg in command if arg.startswith("--pull=")] != ["--pull=never"]:
            raise RuntimeError("waveform command must disable image pulls")
        if [arg for arg in command if arg.startswith("--network=")] != ["--network=none"]:
            raise RuntimeError("waveform command must disable network access")
        value_options = {"--mount", "--user", "--cpus", "--memory", "--pids-limit", "--ulimit", "--name", "--workdir", "--tmpfs"}
        index = 2
        while index < len(command):
            argument = command[index]
            if argument.startswith("--"):
                index += 2 if argument in value_options else 1
                continue
            break
        if index >= len(command) or command[index] != identity["image"]:
            raise RuntimeError("waveform command image does not match checked-in policy")

    async def _execute(
        self,
        command: list[str],
        job_id: str,
        claim_token: str,
        *,
        waveform: bool = False,
    ) -> dict[str, Any]:
        if waveform:
            await asyncio.to_thread(self._assert_waveform_command_policy, command)
        named_command, runtime, container_name = inject_container_name(
            command, "bms-raw-wave" if waveform else "bms-raw-sig", job_id
        )
        session_context = self._session_factory() if self._session_factory is not None else None
        if session_context is not None:
            async with session_context as session:
                if waveform:
                    await renew_waveform_lookup_lease(session, job_id, claim_token)
                else:
                    await renew_derivation_lease(session, job_id, claim_token)
        communication: asyncio.Task[tuple[bytes, bytes]] | None = None
        try:
            self._child = await asyncio.create_subprocess_exec(
                *named_command,
                stdin=asyncio.subprocess.DEVNULL,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
                env=container_cli_environment(),
                start_new_session=True,
            )
            if runtime and container_name:
                self._active_container = (runtime, container_name)
            admission_lost = False
            session_context = self._session_factory() if self._session_factory is not None else None
            if session_context is not None:
                try:
                    async with session_context as session:
                        admission_lost = (
                            await waveform_spawn_admission_lost(session, job_id, claim_token)
                            if waveform
                            else await derivation_spawn_admission_lost(session, job_id, claim_token)
                        )
                except BaseException:
                    await self._terminate_child()
                    self._child = None
                    raise
            if admission_lost:
                await self._terminate_child()
                self._child = None
                raise RuntimeError("raw-signal claim was cancelled or lost before stage execution")
            communication = asyncio.create_task(self._child.communicate())
            loop = asyncio.get_running_loop()
            started_at = loop.time()
            last_renewal = started_at
            while not communication.done():
                try:
                    await asyncio.wait_for(
                        asyncio.shield(communication),
                        timeout=0.25 if waveform else 60.0,
                    )
                except asyncio.TimeoutError:
                    now = loop.time()
                    if waveform and now - started_at >= RAW_SIGNAL_WAVEFORM_RUNTIME_TIMEOUT_SECONDS:
                        await self._terminate_child()
                        communication.cancel()
                        try:
                            await communication
                        except asyncio.CancelledError:
                            pass
                        self._child = None
                        raise RuntimeError("raw-signal waveform runtime exceeded")
                    if now - last_renewal < 60.0:
                        continue
                    try:
                        if self._session_factory is not None:
                            async with self._session_factory() as session:
                                if waveform:
                                    await renew_waveform_lookup_lease(session, job_id, claim_token)
                                else:
                                    await renew_derivation_lease(session, job_id, claim_token)
                        last_renewal = now
                    except Exception:
                        await self._terminate_child()
                        communication.cancel()
                        self._child = None
                        raise
            stdout, stderr = await communication
        except asyncio.CancelledError:
            await self._terminate_child()
            if communication is not None and not communication.done():
                communication.cancel()
                try:
                    await communication
                except asyncio.CancelledError:
                    pass
            self._child = None
            raise
        finally:
            active = self._active_container
            self._active_container = None
            if active is not None and (self._child is None or self._child.returncode is None):
                await force_remove_container(active[0], active[1])
        receipt = self._command_receipt(named_command, int(self._child.returncode or 0), stdout, stderr)
        self._child = None
        if receipt["returncode"] != 0:
            raise RuntimeError(f"raw-signal stage command failed with exit {receipt['returncode']}")
        return receipt

    async def _apply_retention(self, source_id: str, blow5_id: str) -> None:
        """Remove converted POD5 when the operator chose BLOW5-only retention."""
        try:
            async with self._session_factory() as session:
                source = await session.get(OntRawSignalRepresentation, source_id)
                blow5 = await session.get(OntRawSignalRepresentation, blow5_id)
                if source is not None and blow5 is not None:
                    outcome = await apply_source_retention(session, source, blow5)
                    await session.commit()
                    if outcome and outcome.get("errors"):
                        logger.warning("ONT POD5 removal incomplete for %s: %s", source_id, outcome["errors"])
        except Exception:
            logger.exception("ONT POD5 retention step failed: %s", source_id)

    async def run_once(self) -> int:
        async with self._session_factory() as session:
            await recover_expired_derivations(session)
            waveform = await claim_next_waveform_lookup(session)
        if waveform is not None:
            lookup, command, output, _source = waveform
            claim_token = str(lookup.claim_token)
            try:
                receipt = await self._execute(command, lookup.id, claim_token, waveform=True)
                async with self._session_factory() as session:
                    await finish_waveform_lookup(session, lookup.id, claim_token, output, receipt)
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                async with self._session_factory() as session:
                    await fail_waveform_lookup(session, lookup.id, claim_token, f"waveform_{type(exc).__name__}")
            return 1
        async with self._session_factory() as session:
            claimed = await claim_next_derivation(session)
        if claimed is None:
            return 0
        job, source, commands = claimed
        claim_token = str(job.claim_token)
        stage = Path(commands["stage"])
        try:
            stage.mkdir(parents=True, exist_ok=True)

            if job.profile_id == SLOW5_TO_BLOW5_PROFILE_ID:
                for directory_name in ("source", "outputs", "check"):
                    (stage / directory_name).mkdir(parents=True, exist_ok=True)
                async with self._session_factory() as session:
                    await transition_derivation(session, job.id, claim_token, "converting", "converting_started", {})
                source_identity = await asyncio.to_thread(stage_slow5_source, commands)
                convert_receipt = await self._execute(commands["convert"], job.id, claim_token)
                async with self._session_factory() as session:
                    await transition_derivation(
                        session, job.id, claim_token, "converting", "conversion_processes_complete",
                        {"source": source_identity, "convert": convert_receipt},
                    )
                for state, reason, command_name in (
                    ("structural_check", "slow5tools_quickcheck_passed", "quickcheck"),
                    ("indexing", "adjacent_indexes_created", "index_create"),
                ):
                    async with self._session_factory() as session:
                        await transition_derivation(session, job.id, claim_token, state, f"{state}_started", {})
                    stage_receipt = await self._execute(commands[command_name], job.id, claim_token)
                    async with self._session_factory() as session:
                        await transition_derivation(session, job.id, claim_token, state, reason, stage_receipt)
                async with self._session_factory() as session:
                    await transition_derivation(session, job.id, claim_token, "index_validation", "index_validation_started", {})
                await self._execute(commands["canonical_source"], job.id, claim_token)
                await self._execute(commands["canonical_output"], job.id, claim_token)
                roundtrip = await asyncio.to_thread(slow5_canonical_roundtrip, commands)
                validation_receipt = await self._execute(slow5_output_validation_command(commands), job.id, claim_token)
                semantic = await asyncio.to_thread(finalize_slow5_conversion, commands, roundtrip)
                async with self._session_factory() as session:
                    await transition_derivation(session, job.id, claim_token, "index_validation", "index_open_lookup_validation_passed", validation_receipt)
                    await transition_derivation(session, job.id, claim_token, "semantic_validation", "lossless_slow5_roundtrip_passed", {"roundtrip": roundtrip, "read_count": semantic["read_count"]})
                    await transition_derivation(session, job.id, claim_token, "publishing", "atomic_publication_started", {})
                    live_job = await session.get(type(job), job.id)
                    live_source = await session.get(type(source), source.id)
                    if live_job is None or live_source is None:
                        raise RuntimeError("raw-signal publication authority disappeared")
                    representation = await publish_derivation(session, live_job, live_source, commands)
                    await transition_derivation(session, job.id, claim_token, "ready", "indexed_blow5_ready", {"representation_id": representation.id})
                return 1

            if job.profile_id == EXTERNAL_BLOW5_VALIDATION_PROFILE_ID:
                async with self._session_factory() as session:
                    await transition_derivation(session, job.id, claim_token, "structural_check", "external_quickcheck_started", {})
                quickcheck_receipt = await self._execute(commands["quickcheck"], job.id, claim_token)
                async with self._session_factory() as session:
                    await transition_derivation(session, job.id, claim_token, "index_validation", "external_index_validation_started", quickcheck_receipt)
                validation_receipt = await self._execute(commands["semantic_validate"], job.id, claim_token)
                async with self._session_factory() as session:
                    live_job = await session.get(type(job), job.id)
                    live_source = await session.get(type(source), source.id)
                    if live_job is None or live_source is None:
                        raise RuntimeError("external BLOW5 validation authority disappeared")
                    representation = await complete_external_blow5_validation(session, live_job, live_source, commands)
                    await transition_derivation(session, job.id, claim_token, "ready", "external_indexed_blow5_validated", {"representation_id": representation.id, "validation": validation_receipt})
                return 1

            source_receipt = await self._execute(commands["source_preflight"], job.id, claim_token)
            async with self._session_factory() as session:
                source = await close_source_identity(
                    session, source.id, job.id, claim_token, commands["source_receipt"]
                )
                await transition_derivation(
                    session, job.id, claim_token, "partitioning", "source_preflight_passed", source_receipt
                )
            groups = conversion_partition_groups(commands)
            for directory_name in ("partitions", "outputs"):
                (stage / directory_name).mkdir(parents=True, exist_ok=True)
            partition_receipt = await self._execute(commands["partition"], job.id, claim_token)
            async with self._session_factory() as session:
                await transition_derivation(
                    session, job.id, claim_token, "partitioning",
                    "complete_run_info_partitioning_passed",
                    {"partition_count": len(groups), "command": partition_receipt},
                )
            unit_commands = {group: conversion_unit_commands(commands, group) for group in groups}
            for state, reason, command_name in (
                ("converting", "conversion_processes_complete", "convert"),
                ("structural_check", "slow5tools_quickcheck_passed", "quickcheck"),
                ("indexing", "adjacent_indexes_created", "index_create"),
            ):
                async with self._session_factory() as session:
                    await transition_derivation(session, job.id, claim_token, state, f"{state}_started", {})
                unit_receipts: dict[str, Any] = {}
                for group in groups:
                    unit_receipts[group] = await self._execute(unit_commands[group][command_name], job.id, claim_token)
                async with self._session_factory() as session:
                    await transition_derivation(
                        session, job.id, claim_token, state, reason,
                        {"partition_count": len(groups), "units": unit_receipts},
                    )
            async with self._session_factory() as session:
                await transition_derivation(session, job.id, claim_token, "index_validation", "index_validation_started", {})
            validation_receipt = await self._execute(conversion_semantic_command(commands, groups), job.id, claim_token)
            async with self._session_factory() as session:
                await transition_derivation(session, job.id, claim_token, "index_validation", "index_open_lookup_validation_passed", validation_receipt)
                await transition_derivation(session, job.id, claim_token, "semantic_validation", "exhaustive_semantic_validation_passed", validation_receipt)
                await transition_derivation(session, job.id, claim_token, "publishing", "atomic_publication_started", {})
                live_job = await session.get(type(job), job.id)
                live_source = await session.get(type(source), source.id)
                if live_job is None or live_source is None:
                    raise RuntimeError("raw-signal publication authority disappeared")
                representation = await publish_derivation(session, live_job, live_source, commands)
                await transition_derivation(session, job.id, claim_token, "ready", "indexed_blow5_ready", {"representation_id": representation.id})
            await self._apply_retention(source.id, representation.id)
            return 1
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            logger.exception("ONT raw-signal derivation failed: %s", job.id)
            async with self._session_factory() as session:
                try:
                    cancelled = await derivation_cancellation_requested(session, job.id, claim_token)
                    await transition_derivation(
                        session,
                        job.id,
                        claim_token,
                        "cancelled" if cancelled else "failed",
                        "cancelled_child_terminated" if cancelled else "derivation_stage_failed",
                        {"error_type": type(exc).__name__},
                    )
                except Exception:
                    logger.exception("Could not persist ONT raw-signal failure receipt: %s", job.id)
            return 1

    async def _run(self) -> None:
        while not self._stop.is_set():
            try:
                handled = await self.run_once()
            except asyncio.CancelledError:
                raise
            except Exception:
                logger.exception("ONT raw-signal worker iteration failed")
                handled = 0
            if handled:
                continue
            try:
                await asyncio.wait_for(self._stop.wait(), timeout=self._poll_interval)
            except asyncio.TimeoutError:
                pass
