"""Offline tests for HF range stall retry, IP rotation, bounded HF concurrency, and Attach error surfacing."""
import asyncio
import hashlib
import http.client
import json
import socket
import tempfile
import threading
import time
from http.server import BaseHTTPRequestHandler
from pathlib import Path
from socketserver import ThreadingMixIn, UnixStreamServer
from types import SimpleNamespace
import uuid

import pytest

from services.remote_execution import cache, targets
from services.remote_execution.bundle import CacheTransferArtifact
from services.remote_execution.transport import RemoteHelperError
from test_hf_worker_acquisition import hf, identity, incoming, source
from test_remote_cache_integration import local_transport


@pytest.fixture
def flaky_local_http(monkeypatch):
    state = {
        'data': bytes(range(60)),
        'calls': [],
        'stall_once_start': None,
        'stalled_starts': set(),
        'truncate_once_start': None,
        'truncated_starts': set(),
    }

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, format, *args):
            pass

        def do_GET(self):
            start, end = map(int, self.headers['Range'][6:].split('-'))
            state['calls'].append((start, end))
            if state['stall_once_start'] == start and start not in state['stalled_starts']:
                state['stalled_starts'].add(start)
                time.sleep(0.5)
                return
            self.send_response(206)
            self.send_header('Content-Range', f'bytes {start}-{end}/{len(state[chr(100)+chr(97)+chr(116)+chr(97)])}')
            self.send_header('Content-Length', str(end - start + 1))
            self.end_headers()
            body = state['data'][start:end + 1]
            if state['truncate_once_start'] == start and start not in state['truncated_starts']:
                state['truncated_starts'].add(start)
                self.wfile.write(body[:1])
                self.wfile.flush()
                self.connection.shutdown(socket.SHUT_RDWR)
                return
            try:
                self.wfile.write(body)
            except (BrokenPipeError, ConnectionResetError):
                pass

    class Server(ThreadingMixIn, UnixStreamServer):
        daemon_threads = True

    temporary = tempfile.TemporaryDirectory(prefix='hf-flaky-')
    address = temporary.name + '/http.sock'
    server = Server(address, Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()

    class LocalConnection(http.client.HTTPConnection):
        def __init__(self, host, port, timeout, context):
            assert host == hf.APPROVED_HOST and port == 443
            assert context.check_hostname
            super().__init__('localhost', timeout=timeout)

        def connect(self):
            self.sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
            self.sock.settimeout(self.timeout)
            self.sock.connect(address)

    monkeypatch.setattr(hf.http.client, 'HTTPSConnection', LocalConnection)
    monkeypatch.setattr(hf, 'RANGE_BYTES', 6)
    monkeypatch.setattr(hf, 'PARALLEL_RANGES', 2)
    monkeypatch.setattr(hf, 'RANGE_RETRY_BACKOFF', 0.01)
    try:
        yield state
    finally:
        server.shutdown()
        server.server_close()
        thread.join(2)
        temporary.cleanup()


def test_real_http_transient_stall_recovers_on_range_retry(incoming, flaky_local_http, monkeypatch):
    cache_obj, operation, batch, path = incoming
    flaky_local_http['stall_once_start'] = 12
    monkeypatch.setattr(hf, 'RANGE_ATTEMPT_TIMEOUTS', (0.12, 0.35))
    monkeypatch.setattr(hf, 'RANGE_TIMEOUT', 1.5)
    item = identity(flaky_local_http['data'])
    result = cache_obj.acquire_hf(item, operation, batch, source())
    assert result['state'] == 'downloaded'
    assert result['received_bytes'] == len(flaky_local_http['data'])
    assert flaky_local_http['calls'].count((12, 17)) == 2
    assert (path / item['sha256']).read_bytes() == flaky_local_http['data']
    assert cache_obj.ingest(item, path / item['sha256'])['state'] == 'ready'


def test_real_http_transient_truncation_recovers_on_range_retry(incoming, flaky_local_http, monkeypatch):
    cache_obj, operation, batch, path = incoming
    flaky_local_http['truncate_once_start'] = 18
    monkeypatch.setattr(hf, 'RANGE_ATTEMPT_TIMEOUTS', (0.3, 0.5))
    monkeypatch.setattr(hf, 'RANGE_TIMEOUT', 1.5)
    item = identity(flaky_local_http['data'])
    result = cache_obj.acquire_hf(item, operation, batch, source())
    assert result['state'] == 'downloaded'
    assert flaky_local_http['calls'].count((18, 23)) == 2
    assert (path / item['sha256']).read_bytes() == flaky_local_http['data']
    assert cache_obj.ingest(item, path / item['sha256'])['state'] == 'ready'


def test_connect_socket_rotates_candidates_on_retry(monkeypatch):
    attempted = []

    class FakeSocket:
        def __init__(self, family, kind, protocol):
            self.timeout = None
            self.closed = False

        def settimeout(self, value):
            self.timeout = value

        def connect(self, target):
            attempted.append(target)

        def close(self):
            self.closed = True

    addrs = [
        (socket.AF_INET, socket.SOCK_STREAM, 6, '', ('198.51.100.1', 443)),
        (socket.AF_INET, socket.SOCK_STREAM, 6, '', ('198.51.100.2', 443)),
        (socket.AF_INET, socket.SOCK_STREAM, 6, '', ('198.51.100.3', 443)),
    ]
    monkeypatch.setattr(hf.socket, 'getaddrinfo', lambda *args, **kwargs: addrs)
    monkeypatch.setattr(hf.socket, 'socket', FakeSocket)

    hf._connect_socket((hf.APPROVED_HOST, 443), 5.0, attempt=0)
    hf._connect_socket((hf.APPROVED_HOST, 443), 5.0, attempt=1)
    hf._connect_socket((hf.APPROVED_HOST, 443), 5.0, attempt=2)
    assert attempted == [('198.51.100.1', 443), ('198.51.100.2', 443), ('198.51.100.3', 443)]


def _make_artifact(tmp_path: Path, name: str, payload: bytes) -> CacheTransferArtifact:
    src = tmp_path / name
    src.write_bytes(payload)
    return CacheTransferArtifact(
        src,
        '/worker/runtime/' + name,
        hashlib.sha256(payload).hexdigest(),
        len(payload),
        0o644,
        'runtime',
    )


@pytest.mark.asyncio
async def test_hf_transfer_concurrency_is_bounded_independently(tmp_path, monkeypatch, local_transport):
    entries = [_make_artifact(tmp_path, f'blob-{i}.bin', f'payload-{i}-data'.encode()) for i in range(5)]
    monkeypatch.setattr(cache, 'HF_MIN_BYTES', 1)
    monkeypatch.setattr(cache, 'TRANSFER_CONCURRENCY', 6)
    monkeypatch.setattr(cache, 'HF_TRANSFER_CONCURRENCY', 2)
    monkeypatch.setattr(cache.hf_assets, 'configuration', lambda: object())

    async def sources(batch, *, check_fence):
        await check_fence()
        return {(False, e.sha256): {'url': 'https://us.aws.cdn.hf.co/obj?Signature=s&Policy=p&Key-Pair-Id=k&Expires=2000000000', 'expires_at': 2000000000} for e in batch}

    monkeypatch.setattr(cache.hf_assets, 'prepare_sources', sources)
    original_run = cache.run_remote
    active = 0
    peak = 0
    by_sha = {e.sha256: e.source.read_bytes() for e in entries}

    async def run(connection, argv, input_bytes=None, **kwargs):
        nonlocal active, peak
        req = json.loads(input_bytes) if input_bytes and '-c' not in argv else {}
        if req.get('action') != 'acquire_hf':
            return await original_run(connection, argv, input_bytes=input_bytes, **kwargs)
        active += 1
        peak = max(peak, active)
        try:
            await asyncio.sleep(0.05)
            item = req['artifact']
            dest = Path(connection.remote_root) / 'cache/artifacts/v1/incoming' / req['operation_id'] / req['batch_id'] / item['sha256']
            dest.write_bytes(by_sha[item['sha256']])
            return SimpleNamespace(stdout=json.dumps({'state': 'downloaded', 'sha256': item['sha256'], 'size_bytes': item['size_bytes']}))
        finally:
            active -= 1

    monkeypatch.setattr(cache, 'run_remote', run)
    receipts = await cache._cache_artifacts(
        connection=SimpleNamespace(remote_root=str(tmp_path / 'worker')),
        artifacts=entries,
        operation_id=str(uuid.uuid4()),
        progress=cache._noop,
        check_fence=cache._noop,
        track_artifacts=True,
    )
    assert len(receipts) == 5
    assert peak == 2


@pytest.mark.asyncio
async def test_hf_transient_helper_error_resumes_and_non_transient_stops(tmp_path, monkeypatch, local_transport):
    entry = _make_artifact(tmp_path, 'resumable.bin', b'resumable-hf-payload')
    monkeypatch.setattr(cache, 'HF_MIN_BYTES', 1)
    monkeypatch.setattr(cache, 'HF_TRANSIENT_RETRIES', 2)
    monkeypatch.setattr(cache, 'HF_TRANSIENT_RETRY_DELAY', 0.0)
    monkeypatch.setattr(cache.hf_assets, 'configuration', lambda: object())

    async def sources(batch, *, check_fence):
        await check_fence()
        return {(False, e.sha256): {'url': 'https://us.aws.cdn.hf.co/obj?Signature=s&Policy=p&Key-Pair-Id=k&Expires=2000000000', 'expires_at': 2000000000} for e in batch}

    monkeypatch.setattr(cache.hf_assets, 'prepare_sources', sources)
    original_run = cache.run_remote
    attempts = 0

    async def run_flaky(connection, argv, input_bytes=None, **kwargs):
        nonlocal attempts
        req = json.loads(input_bytes) if input_bytes and '-c' not in argv else {}
        if req.get('action') != 'acquire_hf':
            return await original_run(connection, argv, input_bytes=input_bytes, **kwargs)
        attempts += 1
        if attempts == 1:
            raise RemoteHelperError('hf_transfer_timeout')
        item = req['artifact']
        dest = Path(connection.remote_root) / 'cache/artifacts/v1/incoming' / req['operation_id'] / req['batch_id'] / item['sha256']
        dest.write_bytes(entry.source.read_bytes())
        return SimpleNamespace(stdout=json.dumps({'state': 'downloaded', 'sha256': item['sha256'], 'size_bytes': item['size_bytes']}))

    monkeypatch.setattr(cache, 'run_remote', run_flaky)
    receipts = await cache._cache_artifacts(
        connection=SimpleNamespace(remote_root=str(tmp_path / 'worker')),
        artifacts=[entry],
        operation_id=str(uuid.uuid4()),
        progress=cache._noop,
        check_fence=cache._noop,
        track_artifacts=True,
    )
    assert len(receipts) == 1
    assert attempts == 2

    # Non-transient RemoteHelperError must fail immediately without retry.
    entry2 = _make_artifact(tmp_path, 'bad-digest.bin', b'bad-digest-payload')
    bad_attempts = 0

    async def run_bad(connection, argv, input_bytes=None, **kwargs):
        nonlocal bad_attempts
        req = json.loads(input_bytes) if input_bytes and '-c' not in argv else {}
        if req.get('action') != 'acquire_hf':
            return await original_run(connection, argv, input_bytes=input_bytes, **kwargs)
        bad_attempts += 1
        raise RemoteHelperError('hf_identity_mismatch')

    monkeypatch.setattr(cache, 'run_remote', run_bad)
    with pytest.raises(RemoteHelperError) as exc_info:
        await cache._cache_artifacts(
            connection=SimpleNamespace(remote_root=str(tmp_path / 'worker')),
            artifacts=[entry2],
            operation_id=str(uuid.uuid4()),
            progress=cache._noop,
            check_fence=cache._noop,
            track_artifacts=True,
        )
    assert exc_info.value.code == 'hf_identity_mismatch'
    assert bad_attempts == 1


def test_targets_finish_activation_preserves_remote_helper_error_message():
    src = Path(targets.__file__).read_text(encoding='utf-8')
    assert 'if isinstance(exc, RemoteHelperError):' in src
    assert 'Remote setup failed for %s during %s (%s): %s' in src
