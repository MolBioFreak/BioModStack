"""Phase 1 tests: pure-Python SIF parser, workflow adapter registry, dynamic packs, async_runtime, and executor facade."""
from __future__ import annotations

import asyncio
import os
import struct
import sys
import threading
import time
from pathlib import Path
from types import SimpleNamespace

import pytest

API_ROOT = Path(__file__).resolve().parents[1]
REPO_ROOT = API_ROOT.parent.parent
if str(API_ROOT) not in sys.path:
    sys.path.insert(0, str(API_ROOT))
if str(REPO_ROOT / "scripts") not in sys.path:
    sys.path.insert(0, str(REPO_ROOT / "scripts"))


def _build_synthetic_sif(path: Path, *, partition_offset: int = 4096 + 585 * 2, include_squashfs: bool = True, duplicate: bool = False) -> None:
    """Write a minimal valid Sylabs SIF v2 binary file with a Squashfs amd64 PrimSys partition."""
    dtotal = 2
    descroff = 4096
    descrlen = dtotal * 585
    filelen = 4096
    header = struct.pack(
        "<32s10s3s3s16sqqqqqqqq",
        b"#!/usr/bin/env run-singularity\n\x00",
        b"SIF_MAGIC\x00",
        b"01\x00",
        b"02\x00",
        b"\x01" * 16,
        0,
        0,
        0,
        dtotal,
        descroff,
        descrlen,
        partition_offset,
        filelen,
    )
    extra = struct.pack("<ii3s", 1, 2, b"02\x00").ljust(384, b"\x00")
    desc = struct.pack(
        "<i?IIIqqqqqqq128s384s",
        0x4004,
        True,
        1,
        0xF0000001,
        0,
        partition_offset,
        filelen,
        filelen,
        0,
        0,
        0,
        0,
        b"rootfs.squashfs".ljust(128, b"\x00"),
        extra,
    )
    empty_desc = b"\x00" * 585
    second_desc = desc if duplicate else empty_desc
    buf = bytearray(partition_offset + filelen)
    buf[0 : len(header)] = header
    buf[descroff : descroff + 585] = desc
    buf[descroff + 585 : descroff + 1170] = second_desc
    if include_squashfs:
        buf[partition_offset : partition_offset + 4] = b"hsqs"
    path.write_bytes(buf)


def test_pure_python_sif_parser_works_without_apptainer_and_fails_closed(tmp_path):
    from lib.runtime_image_views import sif_partition_offset

    expected_offset = 8192
    sif = tmp_path / "valid.sif"
    _build_synthetic_sif(sif, partition_offset=expected_offset, include_squashfs=True)

    def forbidden_reader(_cmd):
        raise AssertionError("Pure-Python SIF parser should never shell out to apptainer for valid SIF binaries")

    fd = os.open(sif, os.O_RDONLY)
    try:
        assert sif_partition_offset(fd, read=forbidden_reader) == str(expected_offset)
    finally:
        os.close(fd)

    bad_magic = tmp_path / "no_squashfs.sif"
    _build_synthetic_sif(bad_magic, partition_offset=expected_offset, include_squashfs=False)
    fd = os.open(bad_magic, os.O_RDONLY)
    try:
        with pytest.raises(ValueError, match="Squashfs superblock"):
            sif_partition_offset(fd, read=forbidden_reader)
    finally:
        os.close(fd)

    dup = tmp_path / "duplicate.sif"
    _build_synthetic_sif(dup, partition_offset=expected_offset, include_squashfs=True, duplicate=True)
    fd = os.open(dup, os.O_RDONLY)
    try:
        with pytest.raises(ValueError, match="no unique x86_64 Squashfs"):
            sif_partition_offset(fd, read=forbidden_reader)
    finally:
        os.close(fd)


def test_workflow_adapter_registry_handles_existing_domains_and_future_workflows():
    from services.remote_execution.workflow_contract import (
        GenericNextflowAdapter,
        WorkflowExecutionPlan,
        build_workflow_execution_plan,
        get_workflow_adapter,
    )

    assert get_workflow_adapter("nanopore", "ont_basecall_dna").name == "nanopore"
    assert get_workflow_adapter("nanopore", "ont_basecall_dna").uses_generic_stage_receipts is False
    assert get_workflow_adapter("molecular_dynamics", "simulate").name == "molecular_dynamics"
    assert get_workflow_adapter("family_msa_protein", "family_msa").name == "family_msa"
    assert get_workflow_adapter("conformational_mapping", "map").name == "conformational_mapping"
    assert get_workflow_adapter("bindcraft2", "campaign").extra_destination_keys("bindcraft2", "campaign", {}) == {"bc2_campaign_dir"}

    # Brand-new standard Nextflow workflow works out-of-the-box with zero bridge edits
    future_adapter = get_workflow_adapter("future_docking_model_v9", "predict")
    assert isinstance(future_adapter, GenericNextflowAdapter)
    assert future_adapter.uses_generic_stage_receipts is True
    assert future_adapter.owns_domain_finalization is False

    fake_job = SimpleNamespace(
        model_id="future_docking_model_v9",
        mode="predict",
        stage_family=None,
        stage_mode=None,
        selected_input_artifact_class=None,
        provenance={"execution_plan_result_contract": {"schema": "future.v1"}},
        params={},
    )
    plan = build_workflow_execution_plan(fake_job)
    assert isinstance(plan, WorkflowExecutionPlan)
    assert plan.adapter_name == "generic_nextflow"
    assert plan.result_contract == {"schema": "future.v1"}
    assert plan.uses_generic_stage_receipts is True


@pytest.mark.asyncio
async def test_dynamic_provision_catalog_includes_domain_workflow_packs():
    from model_registry import WORKFLOW_PACK_IDS, workflow_pack_dependencies
    from routers.execution_targets import provision_catalog

    catalog = await provision_catalog()
    pack_ids = {item.workflow_id for item in catalog if item.kind == "workflow_pack"}
    assert pack_ids == set(WORKFLOW_PACK_IDS)
    for wf in ("nanopore", "conformational_mapping", "molecular_dynamics"):
        assert wf in pack_ids
        deps = workflow_pack_dependencies(wf)
        assert deps and any(ref.kind == "image" for ref in deps)


@pytest.mark.asyncio
async def test_async_runtime_joined_thread_waits_for_worker_on_cancellation():
    from services.async_runtime import joined_thread

    started = threading.Event()
    finished = threading.Event()

    def slow_mutation():
        started.set()
        time.sleep(0.08)
        finished.set()
        return "done"

    task = asyncio.create_task(joined_thread(slow_mutation))
    while not started.is_set():
        await asyncio.sleep(0.005)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert finished.is_set()


def test_executor_facade_reexports_all_submodules():
    from services.remote_execution import (
        _executor_continuations,
        _executor_diagnostics,
        _executor_results,
        executor,
    )

    assert executor.pause_md_production is _executor_continuations.pause_md_production
    assert executor.collect_remote_results is _executor_results.collect_remote_results
    assert executor._finalize_pulled_results is _executor_results._finalize_pulled_results
    assert executor.request_remote_diagnostic_pull is _executor_diagnostics.request_remote_diagnostic_pull
