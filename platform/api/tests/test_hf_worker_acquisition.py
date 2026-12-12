"""Offline HTTP-boundary doubles; real incoming/cache/hash/publication owners."""
import hashlib
import io
import json
from pathlib import Path
import threading
import time
import uuid
from urllib.parse import urlencode

import pytest

from tools import bms_artifact_cache as cache_module
from tools import bms_hf_transfer as hf


def source(*, lifetime=600, host=hf.APPROVED_HOST):
    expiry = int(time.time()) + lifetime
    query = urlencode({"Signature": "private-signature", "Policy": "private-policy",
                       "Key-Pair-Id": "fixture-key", "Expires": str(expiry)})
    return {"url": f"https://{host}/fixture-object?{query}", "expires_at": expiry}


def identity(data):
    return {"sha256": hashlib.sha256(data).hexdigest(), "size_bytes": len(data)}


@pytest.fixture
def incoming(tmp_path):
    cache = cache_module.Cache(tmp_path / "cache/artifacts/v1")
    operation, batch = str(uuid.uuid4()), uuid.uuid4().hex
    path = Path(cache.incoming_batch(operation, batch, create=True))
    return cache, operation, batch, path


class SocketDouble:
    def __init__(self):
        self.interrupted = threading.Event()

    def settimeout(self, value):
        assert 0 < value <= hf.RANGE_TIMEOUT

    def shutdown(self, how):
        self.interrupted.set()


class HTTPDouble:
    """Only the direct TLS HTTP boundary is replaced; no cache/file mocks."""
    def __init__(self, monkeypatch, data, *, status=206, mutate=None, fail_start=None, barrier=None):
        self.data, self.calls, self.connections = data, [], []
        owner = self

        class Connection:
            def __init__(self, host, port, timeout, context):
                assert (host, port) == (hf.APPROVED_HOST, 443)
                assert context.check_hostname
                assert context.verify_mode == hf.ssl.CERT_REQUIRED
                assert 0 < timeout <= hf.REQUEST_TIMEOUT
                self.sock, self.closed = SocketDouble(), False
                owner.connections.append(self)

            def connect(self):
                pass

            def request(self, method, target, headers):
                assert method == "GET"
                assert set(headers) == {"Range", "Accept-Encoding"}
                assert headers["Accept-Encoding"] == "identity"
                start, end = map(int, headers["Range"].removeprefix("bytes=").split("-"))
                self.start, self.end = start, end
                owner.calls.append((start, end))
                if fail_start is not None and start == fail_start:
                    raise OSError("never disclose " + target)
                if barrier is not None and start < hf.RANGE_BYTES * 8:
                    barrier.wait(timeout=5)

            def getresponse(self):
                content = data[self.start:self.end + 1]
                headers = [("Content-Range", f"bytes {self.start}-{self.end}/{len(data)}"),
                           ("Content-Length", str(self.end - self.start + 1))]
                if mutate:
                    content, headers = mutate(content, headers)
                response = io.BytesIO(content)
                response.status = status
                response.getheaders = lambda: headers
                return response

            def close(self):
                self.closed = True

        monkeypatch.setattr(hf.http.client, "HTTPSConnection", Connection)


def test_source_validation_expiry_and_sanitization():
    value = source()
    assert hf.validate_source(value) == (value["url"], value["expires_at"])
    with pytest.raises(hf.SourceExpired, match="^hf_source_expired$") as error:
        hf.validate_source(source(lifetime=-1))
    assert "private" not in repr(error.value)
    mutations = [
        lambda s: {**s, "url": s["url"].replace("https:", "http:")},
        lambda s: {**s, "url": s["url"].replace(hf.APPROVED_HOST, "evil.example")},
        lambda s: {**s, "url": s["url"].replace("https://", "https://user:secret@")},
        lambda s: {**s, "url": s["url"] + "&Signature=second"},
        lambda s: source(lifetime=hf.MAX_SOURCE_LIFETIME + hf.SOURCE_CLOCK_SKEW_SECONDS + 60),
    ]
    for mutation in mutations:
        with pytest.raises(hf.TransferError) as err:
            hf.validate_source(mutation(source()))
        assert "private" not in repr(err.value) and "https" not in str(err.value)


def test_source_validation_clock_skew_allowance():
    assert hf.MAX_SOURCE_LIFETIME == 3600
    assert hf.SOURCE_CLOCK_SKEW_SECONDS == 300
    within_skew = source(lifetime=3600 + 60)
    assert hf.validate_source(within_skew) == (within_skew["url"], within_skew["expires_at"])
    beyond_skew = source(lifetime=3600 + 360)
    with pytest.raises(hf.TransferError, match="^hf_source_lifetime_exceeded$") as err:
        hf.validate_source(beyond_skew)
    assert "private" not in repr(err.value) and "https" not in str(err.value)


def test_eight_ranges_and_separate_publication(incoming, monkeypatch):
    cache, operation, batch, path = incoming
    data = b"x" * (hf.RANGE_BYTES * 8 + 13)
    item = identity(data)
    boundary = HTTPDouble(monkeypatch, data, barrier=threading.Barrier(8))
    events = []
    cache.events = events.append
    result = cache.acquire_hf(item, operation, batch, source())
    assert result["state"] == "downloaded"
    assert result["received_bytes"] == len(data)
    assert sorted(boundary.calls) == [(start, min(len(data), start + hf.RANGE_BYTES) - 1)
                                      for start in range(0, len(data), hf.RANGE_BYTES)]
    assert all(c.closed for c in boundary.connections)
    assert (path / item["sha256"]).read_bytes() == data
    assert cache.probe(item)["state"] == "missing"
    assert cache.ingest(item, path / item["sha256"])["state"] == "ready"
    assert cache.probe(item)["state"] == "cache_hit"
    assert cache.remove_incoming(operation, batch)["state"] == "ready"
    assert not path.exists()
    assert "private" not in json.dumps([result, events])


def test_http_errors_never_publish(incoming, monkeypatch):
    cache, operation, batch, _ = incoming
    item = identity(b"abc")
    for status in (200, 302, 403, 500):
        boundary = HTTPDouble(monkeypatch, b"abc", status=status)
        with pytest.raises(hf.TransferError):
            cache.acquire_hf(item, operation, batch, source())
        assert len(boundary.calls) == 1
        assert cache.probe(item)["state"] == "missing"
        assert (Path(cache.root) / "hf-partials" / item["sha256"]).stat().st_size == 0


def test_hf_transfer_near_expiry_403_triggers_source_expired(monkeypatch):
    now = time.time()
    HTTPDouble(monkeypatch, b"0" * 11, status=403)
    url = f"https://{hf.APPROVED_HOST}/buckets/a/b?Expires=9999999999"
    with pytest.raises(hf.SourceExpired):
        hf._fetch_range(url, int(now + 60), 0, 10, 11, time.monotonic() + 30)
    with pytest.raises(hf.SourceExpired):
        hf._fetch_range(url, int(now + 240), 0, 10, 11, time.monotonic() + 30)
    with pytest.raises(hf.TransferError, match="hf_authorization_failed"):
        hf._fetch_range(url, int(now + 3600), 0, 10, 11, time.monotonic() + 30)


@pytest.mark.parametrize("mutate", [
    lambda b, h: (b[:-1], h),
    lambda b, h: (b, [(k, "bytes 1-3/3" if k == "Content-Range" else v) for k, v in h]),
])
def test_range_headers_and_length_exact(incoming, monkeypatch, mutate):
    cache, operation, batch, _ = incoming
    item = identity(b"abc")
    HTTPDouble(monkeypatch, b"abc", mutate=mutate)
    with pytest.raises(hf.TransferError):
        cache.acquire_hf(item, operation, batch, source())
    assert cache.probe(item)["state"] == "missing"


def test_partial_failure_retry_rehashes_all_bytes(incoming, monkeypatch):
    cache, operation, batch, path = incoming
    monkeypatch.setattr(hf, "RANGE_BYTES", 3)
    data, item = b"abcdefghi", identity(b"abcdefghi")
    HTTPDouble(monkeypatch, data, fail_start=3)
    with pytest.raises(hf.TransferError, match="hf_transport_failed") as error:
        cache.acquire_hf(item, operation, batch, source())
    assert "private" not in repr(error.value)
    assert (Path(cache.root) / "hf-partials" / item["sha256"]).read_bytes() == b"abc"
    with pytest.raises(ValueError, match="source_outside_incoming"):
        cache.ingest(item, Path(cache.root) / "hf-partials" / item["sha256"])
    assert cache.acquire_hf(item, operation, batch, source(lifetime=-1))["state"] == "source_expired"
    boundary = HTTPDouble(monkeypatch, data)
    result = cache.acquire_hf(item, operation, batch, source())
    assert result["received_bytes"] == 6
    assert sorted(boundary.calls) == [(3, 5), (6, 8)]
    assert cache.ingest(item, path / item["sha256"])["state"] == "ready"


def test_corrupt_prefix_and_full_digest_rejected(incoming, monkeypatch):
    cache, operation, batch, path = incoming
    item = identity(b"abcdef")
    leaf = path / item["sha256"]
    leaf.write_bytes(b"xxx")
    leaf.chmod(0o600)
    HTTPDouble(monkeypatch, b"abcdef")
    with pytest.raises(hf.TransferError, match="hf_identity_mismatch"):
        cache.acquire_hf(item, operation, batch, source())
    assert (Path(cache.root) / "hf-partials" / item["sha256"]).read_bytes() == b""
    assert cache.probe(item)["state"] == "missing"
    HTTPDouble(monkeypatch, b"xxxxxx")
    with pytest.raises(hf.TransferError, match="hf_identity_mismatch"):
        cache.acquire_hf(item, operation, batch, source())
    HTTPDouble(monkeypatch, b"abcdef")
    assert cache.acquire_hf(item, operation, batch, source())["state"] == "downloaded"


def test_runtime_image_uses_existing_leased_store(incoming, monkeypatch):
    cache, operation, batch, path = incoming
    data = b"explicit non-scientific runtime-image fixture"
    item = {**identity(data), "kind": "runtime_image"}
    HTTPDouble(monkeypatch, data)
    assert cache.acquire_hf(item, operation, batch, source())["state"] == "downloaded"
    assert cache.probe(item)["state"] == "missing"
    assert cache.ingest(item, path / item["sha256"])["state"] == "ready"
    published = cache.image_path(item)
    assert published.read_bytes() == data
    assert published.stat().st_mode & 0o777 == 0o400
    assert published.parent.stat().st_mode & 0o777 == 0o500
    assert published.stat().st_nlink == 1
    state = cache_module.runtime_lifecycle().load_state(cache.image_store)
    assert any(lease["owner"] == "cache-artifact:" + item["sha256"]
               for lease in state["leases"].values())
    cache.remove_incoming(operation, batch)
    assert cache.probe(item)["state"] == "cache_hit"


def test_active_acquisition_excludes_second_writer(incoming, monkeypatch):
    cache, operation, batch, path = incoming
    entered, release = threading.Event(), threading.Event()

    def blocked(data, headers):
        entered.set()
        assert release.wait(3)
        return data, headers

    boundary = HTTPDouble(monkeypatch, b"abc", mutate=blocked)
    item, results = identity(b"abc"), []

    def acquire():
        try:
            results.append(cache.acquire_hf(item, operation, batch, source()))
        except Exception as error:
            results.append(error)

    thread = threading.Thread(target=acquire)
    thread.start()
    other_operation, other_batch = str(uuid.uuid4()), uuid.uuid4().hex
    cache.incoming_batch(other_operation, other_batch, create=True)
    try:
        assert entered.wait(3)
        with pytest.raises(hf.TransferError, match="hf_acquisition_busy"):
            cache.acquire_hf(item, other_operation, other_batch, source())
        with pytest.raises(hf.TransferError, match="hf_acquisition_busy"):
            cache.acquire_hf(item, operation, batch, source())
    finally:
        release.set()
        thread.join(3)
    assert not thread.is_alive()
    assert len(results) == 1 and results[0]["state"] == "downloaded"
    assert len(boundary.calls) == 1
    assert (path / item["sha256"]).read_bytes() == b"abc"
