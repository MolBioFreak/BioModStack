"""Phase 0 Step 4 regression tests for cache, preloading, HF delivery, and workflow pack fixes."""
import hashlib
import io
import json
import os
import tarfile
import time
from pathlib import Path
from types import SimpleNamespace

import pytest

import model_registry
from services.remote_execution import cache, hf_assets, preloading, transport
from services.remote_execution.bundle import CacheTransferArtifact
from services.remote_execution.contracts import WorkflowPackSelection
from tools import bms_artifact_cache as cache_tool
from tools import bms_hf_transfer as hf_tool


def test_workflow_pack_weight_layouts_preserves_boltz_native_with_component_subset(monkeypatch):
    selection = WorkflowPackSelection(
        kind="workflow_pack",
        workflow_id="structure_prediction",
        component_ids=["boltz2"],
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
    assert "boltz" in layouts
    assert "boltz_native" in layouts
    assert "protenix" not in layouts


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

    probe_calls = {"count": 0}
    acquire_calls = {"count": 0}
    removed = []

    async def _fake_run_remote(_conn, argv, *, input_bytes=None, **kwargs):
        req = json.loads(input_bytes.decode("utf-8"))
        action = req["action"]
        if action == "probe":
            probe_calls["count"] += 1
            # First probe: missing; second probe after busy wait: peer finished and published cache_hit!
            state = "missing" if probe_calls["count"] == 1 else "cache_hit"
            return transport.CommandResult(
                0,
                json.dumps({"artifacts": [{"state": state, "sha256": digest, "kind": "runtime_image"}]}),
                "",
            )
        if action == "prepare_incoming":
            return transport.CommandResult(0, json.dumps({"source": "/worker/incoming/op/batch"}), "")
        if action == "acquire_hf":
            acquire_calls["count"] += 1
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
        connection=conn,
        artifacts=[artifact],
        operation_id="11111111-1111-1111-1111-111111111111",
        progress=cache._noop,
        check_fence=cache._noop,
        helper="/worker/runner/cache.py",
    )
    assert acquire_calls["count"] == 1
    assert probe_calls["count"] == 2
    assert len(removed) == 1
    assert len(receipts) == 1
    assert receipts[0]["sha256"] == digest


def test_bms_artifact_cache_compressed_weight_archive_remove_incoming_and_corrupt_source_recovery(tmp_path):
    root = tmp_path / "cache"
    store = cache_tool.Cache(root)

    # 1. Compressed weight archive whose uncompressed content > compressed archive size
    member_bytes = b"A" * 65536
    member_sha = hashlib.sha256(member_bytes).hexdigest()
    tar_buf = io.BytesIO()
    with tarfile.open(fileobj=tar_buf, mode="w:gz") as tf:
        info = tarfile.TarInfo("weights/demo.bin")
        info.size = len(member_bytes)
        tf.addfile(info, io.BytesIO(member_bytes))
    archive_bytes = tar_buf.getvalue()
    assert len(archive_bytes) < len(member_bytes)
    archive_item = {"sha256": hashlib.sha256(archive_bytes).hexdigest(), "size_bytes": len(archive_bytes)}
    expected = {member_sha: {"sha256": member_sha, "size_bytes": len(member_bytes)}}
    matched, unmatched = store._unpack_members(io.BytesIO(archive_bytes), expected, archive_item)
    assert matched == {member_sha}
    assert unmatched == 0

    # 2. remove_incoming cleans interrupted rsync temp files and removes empty op parent
    op_id = "22222222-2222-2222-2222-222222222222"
    batch_id = "a" * 32
    batch_dir = Path(str(store.incoming_batch(op_id, batch_id, create=True)))
    (batch_dir / f".{'a' * 64}.Ab12Cd").write_bytes(b"partial")
    assert store.remove_incoming(op_id, batch_id) == {"state": "ready"}
    assert not batch_dir.exists()
    assert not batch_dir.parent.exists()

    # 3. extract_source recovers cleanly when cached marker JSON is corrupt
    src_buf = io.BytesIO()
    file_bytes = b"hello source\n"
    with tarfile.open(fileobj=src_buf, mode="w:gz") as tf:
        d = tarfile.TarInfo("subdir")
        d.type = tarfile.DIRTYPE
        tf.addfile(d)
        f = tarfile.TarInfo("subdir/main.py")
        f.size = len(file_bytes)
        f.mode = 0o644
        tf.addfile(f, io.BytesIO(file_bytes))
    src_archive = src_buf.getvalue()
    src_item = {"sha256": hashlib.sha256(src_archive).hexdigest(), "size_bytes": len(src_archive)}
    src_batch = Path(str(store.incoming_batch(op_id, "b" * 32, create=True)))
    incoming_src = src_batch / src_item["sha256"]
    incoming_src.write_bytes(src_archive)
    store.ingest(src_item, incoming_src)

    marker = root / "archives" / f"source-{src_item['sha256']}.json"
    marker.parent.mkdir(parents=True, exist_ok=True)
    marker.write_text("{corrupt truncated json", encoding="utf-8")

    dest = tmp_path / "extracted"
    dest.mkdir()
    res = store.extract_source(src_item, str(dest))
    assert res["state"] == "ready"
    assert (dest / "subdir" / "main.py").read_bytes() == file_bytes


def test_hf_transfer_near_expiry_403_triggers_source_expired(monkeypatch):
    now = time.time()

    class _FakeResp:
        def __init__(self, status):
            self.status = status

        def getheaders(self):
            return []

        def close(self):
            pass

    class _FakeConn:
        def __init__(self, status):
            self._status = status
            self.sock = SimpleNamespace(shutdown=lambda *a: None, settimeout=lambda *a: None)

        def connect(self):
            pass

        def request(self, *args, **kwargs):
            pass

        def getresponse(self):
            return _FakeResp(self._status)

        def close(self):
            pass

    monkeypatch.setattr(hf_tool.http.client, "HTTPSConnection", lambda *a, **kw: _FakeConn(403))
    url = "https://us.aws.cdn.hf.co/buckets/a/b?Expires=9999999999"
    # Near expiry (within 120s) -> SourceExpired so controller renews URL
    with pytest.raises(hf_tool.SourceExpired):
        hf_tool._fetch_range(url, int(now + 60), 0, 10, 11, time.monotonic() + 30)
    # Far-future expiry -> real hf_authorization_failed
    with pytest.raises(hf_tool.TransferError, match="hf_authorization_failed"):
        hf_tool._fetch_range(url, int(now + 3600), 0, 10, 11, time.monotonic() + 30)


def test_preloading_safe_reasons_and_boltzgen_all_modes_and_denovo_groups():
    for msg in hf_assets.ERROR_MESSAGES.values():
        assert msg in preloading.SAFE_FAILURE_REASONS

    from scripts.lib import portable_inputs

    for mode in ("ligand_binder", "ntp_binder", "scaffold_around_ligand", "antibody_binder", "protein_binder"):
        fields = portable_inputs.prepared_generation_source_fields(
            "boltzgen", mode, {"boltzgen_yaml_config": "/tmp/spec.yaml"}
        )
        assert "boltzgen_target_pdb_path" in fields
        assert "ligand_pdb" in fields

    denovo_refs = {(r.kind, r.relative_path) for r in model_registry._denovo_runtime_dependencies()}
    assert ("weights", "rfd4-proteina") in denovo_refs
    assert any(p.startswith("complexa") for k, p in denovo_refs if k == "weights")

    groups = model_registry.workflow_pack_weight_groups("de_novo_design")
    assert "disco" in groups
    assert "laproteina" in groups
