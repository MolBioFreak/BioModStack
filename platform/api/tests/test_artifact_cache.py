import hashlib
import importlib.util
import io
import json
import multiprocessing
from pathlib import Path
import tarfile

import pytest

TOOL = Path(__file__).parents[1] / 'tools/bms_artifact_cache.py'
spec = importlib.util.spec_from_file_location('cache_tool', TOOL)
module = importlib.util.module_from_spec(spec)
spec.loader.exec_module(module)


def identity(data):
    return {'sha256': hashlib.sha256(data).hexdigest(), 'size_bytes': len(data)}


def production_weight_rows(count=88037):
    """Production-shaped weight layout rows: real depth, name and size spread."""
    rows = []
    for index in range(count):
        name = (f'boltz/boltz/boltz2_{index:05d}.ckpt' if index % 3
                else f'protenix/{index // 997:03d}/params_{index:05d}.npz')
        rows.append(dict(name=name, sha256=hashlib.sha256(str(index).encode()).hexdigest(),
                         size_bytes=1024 + index % 65536, mode=0o444))
    return rows


def write_layout_listing(runtime, rows):
    digest, normalized, _ = module.weight_layout(rows)
    runtime.mkdir(parents=True, exist_ok=True)
    payload = json.dumps({'schema': 'bms.runtime-image-references.v1',
                          'runtime_root': str(runtime), 'weights': normalized, 'images': []},
                         sort_keys=True, separators=(',', ':')).encode()
    listing = runtime / '.bms-runtime-images.json'
    listing.write_bytes(payload)
    return digest, normalized, listing, {'path': str(listing),
                                         'sha256': hashlib.sha256(payload).hexdigest()}


def upload(root, data):
    cache = module.Cache(root)
    source = root / 'incoming' / 'upload'
    source.write_bytes(data)
    return cache, source


def test_cold_warm_corrupt_and_materialization_isolation(tmp_path):
    data = b'model bytes' * 10000
    item = identity(data)
    cache, source = upload(tmp_path / 'cache', b'partial')
    with pytest.raises(ValueError):
        cache.ingest(item, source)
    assert cache.probe(item)['state'] == 'missing'
    assert not list((tmp_path / 'cache/objects').rglob('.partial-*'))
    source.write_bytes(data)
    assert cache.ingest(item, source)['cache_hit'] is False
    source.unlink()
    assert cache.ingest(item, source)['cache_hit'] is True
    destination = tmp_path / 'runtime' / 'model'
    cache.materialize(item, destination, tmp_path / 'runtime', 0o755)
    assert destination.read_bytes() == data
    destination.write_bytes(b'changed by inference')
    assert cache.probe(item)['state'] == 'cache_hit'
    obj = tmp_path / 'cache/objects/sha256' / item['sha256'][:2] / item['sha256']
    obj.chmod(0o600)
    obj.write_bytes(b'corrupt')
    assert cache.probe(item)['state'] == 'corrupt'
    with pytest.raises(ValueError):
        cache.materialize(item, destination, tmp_path / 'runtime')
    source.write_bytes(data)
    assert cache.ingest(item, source)['cache_hit'] is False
    assert cache.probe(item)['state'] == 'cache_hit'


def test_failed_weight_view_culls_partial_and_prior_crash_without_touching_cas(tmp_path):
    root = tmp_path / 'cache'
    cache, source = upload(root, b'cached weight')
    first = identity(b'cached weight')
    cache.ingest(first, source)
    rows = [dict(name='model/first.pt', **first, mode=0o444),
            dict(name='model/missing.pt', **identity(b'absent'), mode=0o444)]
    digest, _, _ = module.weight_layout(rows)
    stale = root / 'weights' / ('.partial-' + digest + '-prior-crash')
    (stale / 'nested').mkdir(parents=True)
    outside = tmp_path / 'outside'
    outside.write_text('keep')
    (stale / 'nested' / 'link').symlink_to(outside)
    (stale / 'nested').chmod(0o555)
    with pytest.raises(FileNotFoundError):
        cache.weights(rows, install=True)
    assert not list((root / 'weights').glob('.partial-' + digest + '-*'))
    assert outside.read_text() == 'keep'
    assert cache.probe(first)['state'] == 'cache_hit'


def _concurrent(root, item, source, output):
    output.put(module.Cache(root).ingest(item, source)['cache_hit'])


def test_concurrent_single_publication(tmp_path):
    data = b'x' * (2 * 1024 * 1024)
    root = tmp_path / 'cache'
    _, source = upload(root, data)
    ctx = multiprocessing.get_context('fork')
    output = ctx.Queue()
    children = [ctx.Process(target=_concurrent, args=(root, identity(data), source, output)) for _ in range(4)]
    try:
        for child in children:
            child.start()
        for child in children:
            child.join(15)
            assert child.exitcode == 0
        assert sorted(output.get(timeout=1) for _ in children) == [False, True, True, True]
    finally:
        for child in children:
            if child.is_alive():
                child.kill()
                child.join(5)
        output.close()


def test_symlink_and_traversal_rejected(tmp_path):
    cache, source = upload(tmp_path / 'cache', b'abc')
    item = identity(b'abc')
    cache.ingest(item, source)
    outside = tmp_path / 'outside'
    outside.mkdir()
    (tmp_path / 'escape').symlink_to(outside, target_is_directory=True)
    with pytest.raises(OSError):
        cache.materialize(item, tmp_path / 'escape/model', tmp_path)
    with pytest.raises(ValueError):
        cache.materialize(item, tmp_path / '../escape', tmp_path)
    with pytest.raises(ValueError):
        cache.ingest(item, tmp_path / 'untrusted')


def test_runtime_links_verified_atomic_and_no_cache_alias(tmp_path):
    cache, source = upload(tmp_path / 'cache', b'model')
    runtime = tmp_path / 'runtime'
    cache.ingest(identity(b'model'), source)
    cache.materialize(identity(b'model'), runtime / 'model', runtime)
    alias = runtime / 'nested/alias'
    cache.materialize_link(identity(b'../model'), alias, runtime, '../model')
    assert alias.read_bytes() == b'model'
    alias.write_bytes(b'changed')
    assert cache.probe(identity(b'model'))['state'] == 'cache_hit'
    with pytest.raises(ValueError, match='link_identity_mismatch'):
        cache.materialize_link(identity(b'wrong'), alias, runtime, '../model')
    with pytest.raises(ValueError):
        cache.materialize_link(identity(b'../cache'), runtime / 'cache-link', runtime, '../cache')
    assert not list(runtime.rglob('.link-*'))


def test_production_weight_layout_is_referenced_not_inlined(tmp_path):
    runtime = tmp_path / 'attempts/abc/materialized/runtime'
    digest, normalized, listing, reference = write_layout_listing(runtime, production_weight_rows())
    assert len(listing.read_bytes()) > module.MAX_REQUEST_BYTES
    assert len(json.dumps({'action': 'weights_probe', 'layout': reference}).encode()) < 1024
    assert module.weight_layout(module.weight_layout_reference(reference))[0] == digest
    assert module.Cache(tmp_path / 'cache').weights(normalized) == {
        'state': 'missing', 'root': str(tmp_path / 'cache/weights' / digest), 'sha256': digest}


@pytest.mark.parametrize('damage, code', [
    ('content', 'document_identity_mismatch'),
    ('schema', 'invalid_weight_layout_document'),
])
def test_layout_reference_damage_is_refused_by_name(tmp_path, damage, code):
    runtime = tmp_path / 'attempts/abc/materialized/runtime'
    _, normalized, listing, reference = write_layout_listing(runtime, [
        dict(name='model/checkpoint.pt', sha256=hashlib.sha256(b'data').hexdigest(),
             size_bytes=4, mode=0o444)])
    if damage == 'content':
        listing.write_bytes(listing.read_bytes().replace(b'model', b'other'))
    else:
        listing.write_bytes(json.dumps({'schema': 'bms.other.v1', 'runtime_root': str(runtime),
                                        'weights': normalized}, sort_keys=True,
                                       separators=(',', ':')).encode())
        reference = dict(reference, sha256=hashlib.sha256(listing.read_bytes()).hexdigest())
    with pytest.raises(module.RequestBudgetError) as error:
        module.weight_layout_reference(reference)
    assert error.value.code == code
    assert error.value.code in module.REQUEST_CODES


def test_bms_artifact_cache_compressed_weight_archive_remove_incoming_and_corrupt_source_recovery(tmp_path):
    root = tmp_path / "cache"
    store = module.Cache(root)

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
    matched, unmatched = store._unpack_members(
        io.BytesIO(archive_bytes), {member_sha: {"sha256": member_sha, "size_bytes": len(member_bytes)}}, archive_item)
    assert matched == {member_sha} and unmatched == 0

    op_id, batch_id = "22222222-2222-2222-2222-222222222222", "a" * 32
    batch_dir = Path(str(store.incoming_batch(op_id, batch_id, create=True)))
    (batch_dir / f".{'a' * 64}.Ab12Cd").write_bytes(b"partial")
    assert store.remove_incoming(op_id, batch_id) == {"state": "ready"}
    assert not batch_dir.exists() and not batch_dir.parent.exists()

    src_buf = io.BytesIO()
    file_bytes = b"hello source\n"
    with tarfile.open(fileobj=src_buf, mode="w:gz") as tf:
        d = tarfile.TarInfo("subdir")
        d.type = tarfile.DIRTYPE
        tf.addfile(d)
        f = tarfile.TarInfo("subdir/main.py")
        f.size, f.mode = len(file_bytes), 0o644
        tf.addfile(f, io.BytesIO(file_bytes))
    src_archive = src_buf.getvalue()
    src_item = {"sha256": hashlib.sha256(src_archive).hexdigest(), "size_bytes": len(src_archive)}
    incoming_src = Path(str(store.incoming_batch(op_id, "b" * 32, create=True))) / src_item["sha256"]
    incoming_src.write_bytes(src_archive)
    store.ingest(src_item, incoming_src)
    marker = root / "archives" / f"source-{src_item['sha256']}.json"
    marker.parent.mkdir(parents=True, exist_ok=True)
    marker.write_text("{corrupt truncated json", encoding="utf-8")
    dest = tmp_path / "extracted"
    dest.mkdir()
    assert store.extract_source(src_item, str(dest))["state"] == "ready"
    assert (dest / "subdir" / "main.py").read_bytes() == file_bytes
