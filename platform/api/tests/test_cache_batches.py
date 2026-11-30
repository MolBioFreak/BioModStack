"""Bounded cache uploads through the real helper and declared local transport."""
from dataclasses import replace
import hashlib
import json
from pathlib import Path
import subprocess
from types import SimpleNamespace
import uuid

import pytest

from services.remote_execution import cache, hf_assets, transport
from services.remote_execution.bundle import CacheTransferArtifact
from test_artifact_cache import identity, module
from test_remote_cache_integration import local_transport


def entries(tmp_path, count=5):
    result = []
    for index in range(count):
        source = tmp_path / str(index)
        data = str(index).encode() * 3
        source.write_bytes(data)
        result.append(CacheTransferArtifact(source, '/worker/runtime/' + str(index),
            hashlib.sha256(data).hexdigest(), len(data), 0o644, 'runtime'))
    return result


async def stage(tmp_path, artifacts, fence=cache._noop):
    return await cache._cache_artifacts(connection=SimpleNamespace(remote_root=str(tmp_path / 'worker')),
        artifacts=artifacts, operation_id=str(uuid.uuid4()), progress=cache._noop, check_fence=fence)


@pytest.mark.asyncio
async def test_bounded_deduplicated_real_uploads(tmp_path, monkeypatch, local_transport):
    artifacts = entries(tmp_path)
    monkeypatch.setattr(cache, 'BATCH_COUNT', 2)
    receipts = await stage(tmp_path, artifacts + artifacts)
    calls, uploads = local_transport
    assert len(receipts) == 10
    assert len(uploads) == 3
    assert [len(r['artifacts']) for r in calls if r['action'] == 'probe'] == [2, 2, 1]
    assert sorted(len(r['artifacts']) for r in calls if r['action'] == 'ingest_many') == [1, 2, 2]
    assert not list((tmp_path / 'worker/cache/artifacts/v1/incoming').glob('*/*'))
    await stage(tmp_path, artifacts)
    assert len(uploads) == 3


@pytest.mark.asyncio
async def test_production_count_bound(tmp_path, local_transport):
    artifacts = entries(tmp_path, 2050)
    updates, fences = [], []

    async def progress(event):
        updates.append(event)

    async def fence():
        fences.append(True)

    receipts = await cache._cache_artifacts(
        connection=SimpleNamespace(remote_root=str(tmp_path / 'worker')),
        artifacts=artifacts + artifacts[:3], operation_id=str(uuid.uuid4()),
        progress=progress, check_fence=fence, track_artifacts=True)
    assert len(receipts) == 2053
    assert len(updates) < 12 and len(fences) < 50
    assert len(updates[-1]['artifact_progress']) == 2053
    assert all(row['state'] == 'verified' for row in updates[-1]['artifact_progress'])
    calls, uploads = local_transport
    assert len(uploads) == 2
    assert [len(r['artifacts']) for r in calls if r['action'] == 'probe'] == [2048, 2]
    assert sorted(len(r['artifacts']) for r in calls if r['action'] == 'ingest_many') == [2, 2048]
    assert max(len(json.dumps(r).encode()) for r in calls) < 8 * 1024 * 1024


@pytest.mark.asyncio
async def test_conflicting_size_before_any_remote(tmp_path, local_transport):
    item = entries(tmp_path, 1)[0]
    with pytest.raises(ValueError, match='Conflicting'):
        await stage(tmp_path, [item, replace(item, size_bytes=999)])
    assert local_transport == ([], [])
    assert not (tmp_path / 'worker').exists()


@pytest.mark.asyncio
@pytest.mark.parametrize('failure', ['corrupt', 'fence'])
async def test_uncertain_batches_retained_and_retry(tmp_path, monkeypatch, local_transport, failure):
    artifacts = entries(tmp_path, 2)
    original = cache.rsync_to_remote
    transferred = False

    async def interrupted(connection, source, destination, **kwargs):
        nonlocal transferred
        await original(connection, source, destination, **kwargs)
        transferred = True
        if failure == 'corrupt':
            (Path(destination) / artifacts[-1].sha256).write_bytes(b'bad')

    async def fence():
        if transferred and failure == 'fence':
            raise RuntimeError('fenced')

    monkeypatch.setattr(cache, 'rsync_to_remote', interrupted)
    with pytest.raises((RuntimeError, subprocess.CalledProcessError)):
        await stage(tmp_path, artifacts, fence)
    calls, uploads = local_transport
    assert not any(r['action'] == 'remove_incoming' for r in calls)
    retained = list((tmp_path / 'worker/cache/artifacts/v1/incoming').glob('*/*'))
    assert len(retained) == 1 and list(retained[0].iterdir())
    monkeypatch.setattr(cache, 'rsync_to_remote', original)
    await stage(tmp_path, artifacts)
    assert retained[0].exists() and len(uploads) == 2
    if failure == 'corrupt':
        assert len([r for r in calls if r['action'] == 'ingest_many'][-1]['artifacts']) == 1


@pytest.mark.asyncio
async def test_images_direct_and_authenticated_peer(tmp_path, local_transport):
    source = tmp_path / 'image.sif'
    data = b'image-not-executed'
    source.write_bytes(data)
    item = CacheTransferArtifact(source, '/worker/image', hashlib.sha256(data).hexdigest(), len(data), 0o644, 'image')
    await stage(tmp_path, [item, item])
    calls, uploads = local_transport
    assert uploads == [str(source)]
    assert not any(r['action'] == 'ingest_many' for r in calls)
    assert (tmp_path / 'worker/cache/runtime-images/objects/sha256' / item.sha256 / 'runtime.sif').read_bytes() == data
    peers = list((tmp_path / 'worker/runner').glob('cache-*/runtime_image_views.py'))
    assert len(peers) == 1
    assert peers[0].read_bytes() == (Path(cache.__file__).parents[4] / 'scripts/lib/runtime_image_views.py').read_bytes()


def test_helper_rejects_batch_bounds_and_images(tmp_path):
    authority = module.Cache(tmp_path / 'cache')
    operation, batch = str(uuid.uuid4()), uuid.uuid4().hex
    authority.incoming_batch(operation, batch, create=True)
    for items in ([identity(b'a')] * 2049,
                  [dict(identity(b'a'), size_bytes=256 * 1024 * 1024 + 1)],
                  [dict(identity(b'a'), kind='runtime_image')]):
        with pytest.raises(ValueError, match='invalid_ingest_batch'):
            authority.ingest_many(items, operation, batch)


@pytest.mark.asyncio
async def test_cache_artifacts_waits_and_reprobes_on_hf_acquisition_busy(tmp_path, monkeypatch):
    payload = b"x" * (8 * 1024 * 1024 + 16)
    src = tmp_path / "model.sif"
    src.write_bytes(payload)
    digest = hashlib.sha256(payload).hexdigest()
    artifact = CacheTransferArtifact(src, "containers/model.sif", digest, len(payload), 0o444, "image")
    monkeypatch.setenv("BMS_HF_BUSY_WAIT_SECONDS", "5")
    monkeypatch.setattr(hf_assets, "configuration", lambda: SimpleNamespace(bucket="org/b"))

    async def _prepare_sources(entries, *, check_fence):
        return {(True, digest): {"url": "https://us.aws.cdn.hf.co/obj?Expires=9999999999", "expires_at": 9999999999}}

    monkeypatch.setattr(hf_assets, "prepare_sources", _prepare_sources)
    probe_calls, acquire_calls, removed = 0, 0, []

    async def _fake_run_remote(_conn, argv, *, input_bytes=None, **kwargs):
        nonlocal probe_calls, acquire_calls
        req = json.loads(input_bytes.decode("utf-8"))
        action = req["action"]
        if action == "probe":
            probe_calls += 1
            state = "missing" if probe_calls == 1 else "cache_hit"
            return transport.CommandResult(
                0, json.dumps({"artifacts": [{"state": state, "sha256": digest, "kind": "runtime_image"}]}), "")
        if action == "prepare_incoming":
            return transport.CommandResult(0, json.dumps({"source": "/worker/incoming/op/batch"}), "")
        if action == "acquire_hf":
            acquire_calls += 1
            raise transport.RemoteHelperError("hf_acquisition_busy")
        if action == "remove_incoming":
            removed.append(req["batch_id"])
            return transport.CommandResult(0, json.dumps({"state": "ready"}), "")
        if action == "materialize_many":
            return transport.CommandResult(0, json.dumps({"artifacts": []}), "")
        raise AssertionError(f"Unexpected action: {action}")

    monkeypatch.setattr(cache, "run_remote", _fake_run_remote)

    async def _sleep(_delay):
        return None

    monkeypatch.setattr(cache.asyncio, "sleep", _sleep)
    conn = transport.RemoteConnection("vast:1", "203.0.113.1", 22, "root", "/worker")
    receipts = await cache._cache_artifacts(
        connection=conn, artifacts=[artifact], operation_id="11111111-1111-1111-1111-111111111111",
        progress=cache._noop, check_fence=cache._noop, helper="/worker/runner/cache.py")
    assert acquire_calls == 1 and probe_calls == 2 and len(removed) == 1
    assert len(receipts) == 1 and receipts[0]["sha256"] == digest
