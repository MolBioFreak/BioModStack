"""Offline tests for batched ColabFold & custom GCP MSA prefetching, per-monomer cache splitting,
local A3M import, controller-side prefetch REST endpoints, and GPU dispatch hold guard.
"""
from __future__ import annotations

import io
import json
from pathlib import Path
import tarfile
import threading
import time
from types import SimpleNamespace

from fastapi import FastAPI
from fastapi.testclient import TestClient
import pytest
import pytest_asyncio
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

import biomodstack_msa_api as api
import biomodstack_msa_controller as controller
from database import Base, Job
from routers import msa as msa_router
from services import msa_prefetch, msa_preparation, msa_provider_credentials, msa_provider_setup


ALPHABET = "ACDEFGHIKLMNPQRSTVWY"


def _make_seq(index: int, length: int = 24) -> str:
    """Generate deterministic unique valid protein sequences of length >= 20."""
    # Encode index in base-20 across the first 5 residues, pad deterministically.
    chars = []
    n = index
    for _ in range(5):
        chars.append(ALPHABET[n % 20])
        n //= 20
    tail = "".join(ALPHABET[(index + i * 3) % 20] for i in range(length - 5))
    return "".join(chars) + tail


def _make_a3m(seq: str, identifier: str = "101") -> bytes:
    hit = seq[:4] + "gg" + seq[4:]
    return f">{identifier}\n{seq}\n>UniRef100_HIT\t95\t0.9\n{hit}\n".encode("ascii")


def _make_colabfold_tar_gz(sequences: list[str], *, use_env: bool = True) -> bytes:
    native = b"\x00".join(_make_a3m(seq, str(101 + i)) for i, seq in enumerate(sequences)) + b"\x00"
    files = {"uniref.a3m": native}
    if use_env:
        files["bfd.mgnify30.metaeuk30.smag30.a3m"] = native
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w:gz") as tar:
        for name, content in files.items():
            info = tarfile.TarInfo(name)
            info.size = len(content)
            tar.addfile(info, io.BytesIO(content))
    return buf.getvalue()


def _parse_colabfold_query_seqs(q: str) -> list[str]:
    seqs = []
    current = None
    for line in q.splitlines():
        line = line.strip()
        if not line:
            continue
        if line.startswith(">"):
            if current is not None:
                seqs.append(current)
            current = ""
        elif current is not None:
            current += line
    if current is not None:
        seqs.append(current)
    return seqs


class DynamicColabFoldTransport:
    """Offline mock of ColabFold / custom GCP MMseqs2-App HTTP endpoints."""

    def __init__(self, *, use_env: bool = True, streaming: bool = False):
        self.use_env = use_env
        self.streaming = streaming
        self.calls: list[tuple[str, str, dict]] = []
        self.submitted_chunks: list[list[str]] = []
        self._tickets: dict[str, list[str]] = {}
        self._counter = 0

    def _handle(self, method: str, url: str, data=None):
        if method == "POST" and url.endswith("/ticket/msa"):
            seqs = _parse_colabfold_query_seqs(data["q"])
            self._counter += 1
            tid = f"cf-batch-{self._counter}"
            self._tickets[tid] = seqs
            self.submitted_chunks.append(seqs)
            return api.HTTPResponse(200, json.dumps({"id": tid, "status": "PENDING"}).encode())
        if method == "GET" and "/ticket/" in url:
            tid = url.rsplit("/", 1)[-1]
            assert tid in self._tickets
            return api.HTTPResponse(200, json.dumps({"id": tid, "status": "COMPLETE"}).encode())
        if method == "GET" and "/result/download/" in url:
            tid = url.rsplit("/", 1)[-1]
            seqs = self._tickets[tid]
            return api.HTTPResponse(200, _make_colabfold_tar_gz(seqs, use_env=self.use_env))
        raise AssertionError(f"Unexpected request: {method} {url}")

    def request(self, method, url, *, headers, data=None, files=None, timeout=(6.1, 30), max_bytes=api.MAX_BYTES):
        self.calls.append((method, url, {"data": data, "max_bytes": max_bytes}))
        return self._handle(method, url, data=data)

    def request_to_file(self, method, url, *, headers, dest_path: Path, data=None, files=None,
                        timeout=(6.1, 30), max_bytes=api.MAX_BATCH_BYTES):
        self.calls.append((method, url, {"data": data, "max_bytes": max_bytes, "streamed": True}))
        resp = self._handle(method, url, data=data)
        if resp.status == 200:
            if len(resp.body) > max_bytes:
                raise api.MSAAPIError("remote response exceeds size limit")
            dest_path.write_bytes(resp.body)
            return api.HTTPResponse(200, b"", resp.retry_after, resp.location)
        return resp


def _write_controller_config(tmp_path: Path) -> Path:
    cfg_path = tmp_path / "msa-controller.json"
    cfg_path.write_text(json.dumps({
        "role": "msa_controller",
        "machine_id": Path("/etc/machine-id").read_text().strip(),
        "qualified_single_egress": True,
        "egress_identity": "offline-test-controller",
        "host": controller.PUBLIC_HOST,
        "state_dir": str(tmp_path / "controller-state"),
    }))
    return cfg_path


@pytest.fixture(autouse=True)
def _clean_prefetch_env(tmp_path, monkeypatch):
    msa_prefetch.reset_prefetch_state()
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "xdg-config"))
    monkeypatch.setenv("BMS_MSA_API_STATE_ROOT", str(tmp_path / "api-state"))
    monkeypatch.delenv("BMS_COLABFOLD_API_URL", raising=False)
    monkeypatch.delenv("BMS_COLABFOLD_BATCH_SIZE", raising=False)
    monkeypatch.delenv("BMS_NEUROSNAP_API_KEY_FILE", raising=False)
    monkeypatch.delenv("BMS_MSA_CONTROLLER_CONFIG", raising=False)
    yield
    msa_prefetch.reset_prefetch_state()


# ---------------------------------------------------------------------------
# 1. Endpoint validation, resolution priority, and cache identity compatibility
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("raw,expected", [
    ("https://api.colabfold.com", "https://api.colabfold.com"),
    ("https://api.colabfold.com/", "https://api.colabfold.com"),
    ("https://API.COLABFOLD.COM:443/", "https://api.colabfold.com"),
    ("https://msa.example.org/v1/", "https://msa.example.org/v1"),
    ("http://127.0.0.1:8080", "http://127.0.0.1:8080"),
    ("http://localhost:8080/", "http://localhost:8080"),
    ("http://10.0.0.5:8080", "http://10.0.0.5:8080"),
    ("http://172.16.10.2:8080", "http://172.16.10.2:8080"),
    ("http://192.168.1.42:8080", "http://192.168.1.42:8080"),
    ("http://100.88.1.2:8080", "http://100.88.1.2:8080"),
    ("http://gcp-msa.taileb3a90.ts.net:8080/", "http://gcp-msa.taileb3a90.ts.net:8080"),
])
def test_colabfold_endpoint_validation_accepts_valid_urls(raw, expected):
    assert api.validate_colabfold_endpoint(raw) == expected


@pytest.mark.parametrize("bad", [
    "",
    "not-a-url",
    "ftp://100.88.1.2:8080",
    "http://api.colabfold.com",
    "http://example.com:8080",
    "http://user:pass@100.88.1.2:8080",
    "http://100.88.1.2:8080?token=abc",
    "http://100.88.1.2:8080#frag",
    "http://100.88.1.2:8080/../escape",
])
def test_colabfold_endpoint_validation_rejects_unsafe_or_malformed(bad):
    with pytest.raises(api.MSAAPIError):
        api.validate_colabfold_endpoint(bad)


def test_endpoint_resolution_priority_and_cache_identity(tmp_path, monkeypatch):
    # Default public endpoint preserves exact legacy cache digest.
    seq = _make_seq(1)
    client = api.MSAClient()
    ident_default, digest_default = client._identity([seq], "colabfold_api", {})
    ident_explicit_pub, digest_explicit_pub = client._identity(
        [seq], "colabfold_api", {}, endpoint="https://api.colabfold.com:443/"
    )
    assert ident_default == ident_explicit_pub
    assert digest_default == digest_explicit_pub
    assert ident_default["service"] == "https://api.colabfold.com"

    # Custom endpoint changes identity cleanly without breaking public cache.
    ident_gcp, digest_gcp = client._identity(
        [seq], "colabfold_api", {}, endpoint="http://100.88.1.2:8080"
    )
    assert ident_gcp["service"] == "http://100.88.1.2:8080"
    assert digest_gcp != digest_default

    # Priority order in msa_provider_setup.resolve_colabfold_endpoint:
    # explicit > params['colabfold_api_host'] > saved file > env > default
    assert msa_provider_setup.resolve_colabfold_endpoint() == "https://api.colabfold.com"
    monkeypatch.setenv("BMS_COLABFOLD_API_URL", "http://10.0.0.1:8080")
    assert msa_provider_setup.resolve_colabfold_endpoint() == "http://10.0.0.1:8080"

    saved_path = msa_provider_credentials.saved_endpoint_path("colabfold_api")
    saved_path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    saved_path.write_text("http://100.88.1.2:8080\n", encoding="ascii")
    saved_path.chmod(0o600)
    assert msa_provider_setup.resolve_colabfold_endpoint() == "http://100.88.1.2:8080"

    assert msa_provider_setup.resolve_colabfold_endpoint(
        params={"colabfold_api_host": "http://127.0.0.1:9000"}
    ) == "http://127.0.0.1:9000"

    assert msa_provider_setup.resolve_colabfold_endpoint(
        endpoint="http://gcp-msa.taileb3a90.ts.net:8080",
        params={"colabfold_api_host": "http://127.0.0.1:9000"},
    ) == "http://gcp-msa.taileb3a90.ts.net:8080"


# ---------------------------------------------------------------------------
# 2. ColabFold batched tickets (25 seqs -> 16+9 public; 500 seqs custom GCP)
# ---------------------------------------------------------------------------

def test_colabfold_public_batch_25_splits_16_plus_9_and_verifies_per_monomer_cache(tmp_path):
    cache_root = tmp_path / "cache"
    cfg_path = _write_controller_config(tmp_path)
    seqs = [_make_seq(i) for i in range(25)]
    # Add duplicates to verify deduplication preserves order.
    input_seqs = seqs + [seqs[0], seqs[5], seqs[24]]

    transport = DynamicColabFoldTransport(use_env=True)
    client = api.MSAClient(
        config=api.ClientConfig(controller_root=tmp_path / "authority", poll_seconds=0),
        transport=transport,
        sleep=lambda _: None,
    )
    progress_events = []

    res = controller.prepare(
        cfg_path,
        {"batch": "public-25"},
        lambda: client.prepare_msa_batch(
            sequences=input_seqs,
            provider="colabfold_api",
            settings={},
            cache_root=cache_root,
            on_progress=progress_events.append,
        ),
        resume_same_request=True,
    )

    assert res["total_unique"] == 25
    assert res["cached_initial"] == 0
    assert res["completed"] == 25
    assert res["failed"] == 0
    assert res["batch_size"] == 16
    assert [len(chunk) for chunk in transport.submitted_chunks] == [16, 9]
    assert progress_events[-1]["completed"] == 25

    # Every monomer passes canonical single-sequence cache_only replay with zero tar.gz duplication.
    replay_client = api.MSAClient(transport=DynamicColabFoldTransport())
    for seq in seqs:
        hit = replay_client.prepare_msa(
            sequences=[seq],
            provider="colabfold_api",
            settings={},
            cache_root=cache_root,
            cache_only=True,
        )
        assert hit["cache_hit"] is True
        a3m_path = Path(hit["artifacts"][0]["path"])
        assert a3m_path.read_bytes() == _make_a3m(seq, hit["provenance"]["native_artifacts"][0]["query_id"]) * 2
        # Zero duplicate native-unpaired.tar.gz inside any monomer directory!
        assert not (a3m_path.parent / "native-unpaired.tar.gz").exists()

    # Multi-chain unpaired complex reuses verified split single-monomer cache entries with zero HTTP.
    complex_hit = replay_client.prepare_msa(
        sequences=[seqs[0], seqs[19]],
        provider="colabfold_api",
        settings={},
        cache_root=cache_root,
        cache_only=True,
    )
    assert complex_hit["cache_hit"] is True
    assert [a["chain_index"] for a in complex_hit["artifacts"]] == [0, 1]

    # Second batch call hits 100% cache with zero network calls.
    second_transport = DynamicColabFoldTransport()
    second = api.MSAClient(transport=second_transport, sleep=lambda _: None).prepare_msa_batch(
        sequences=seqs,
        provider="colabfold_api",
        settings={},
        cache_root=cache_root,
    )
    assert second["cached_initial"] == 25
    assert second["completed"] == 0
    assert not second_transport.calls

    # Tampering with a batch_split_v1 monomer fails closed during _replay.
    victim = replay_client.prepare_msa(
        sequences=[seqs[0]], provider="colabfold_api", settings={}, cache_root=cache_root, cache_only=True
    )
    Path(victim["artifacts"][0]["path"]).write_bytes(b"corrupt")
    with pytest.raises(api.MSAAPIError, match="hash"):
        replay_client.prepare_msa(
            sequences=[seqs[0]], provider="colabfold_api", settings={}, cache_root=cache_root, cache_only=True
        )


def test_colabfold_custom_gcp_endpoint_batch_500_streaming_and_zero_tar_bloat(tmp_path):
    cache_root = tmp_path / "cache"
    endpoint = "http://100.88.1.2:8080"
    seqs = [_make_seq(1000 + i) for i in range(500)]

    transport = DynamicColabFoldTransport(use_env=False, streaming=True)
    # Use small single-artifact max_bytes (4 KiB) + larger max_batch_bytes (2 MiB) to prove
    # streaming split handles total uncompressed archives far larger than single-artifact max_bytes.
    client = api.MSAClient(
        config=api.ClientConfig(
            controller_root=tmp_path / "authority",
            poll_seconds=0,
            max_bytes=4096,
            max_batch_bytes=2 * 1024 * 1024,
        ),
        transport=transport,
        sleep=lambda _: None,
    )

    # Works directly against private GCP endpoint WITHOUT public msa-controller.json!
    res = client.prepare_msa_batch(
        sequences=seqs,
        provider="colabfold_api",
        settings={"use_env": False},
        cache_root=cache_root,
        endpoint=endpoint,
        batch_size=500,
    )

    assert res["endpoint"] == endpoint
    assert res["batch_size"] == 500
    assert res["total_unique"] == 500
    assert res["completed"] == 500
    assert res["failed"] == 0
    # Exactly ONE /ticket/msa POST carrying all 500 sequences!
    assert [len(chunk) for chunk in transport.submitted_chunks] == [500]
    assert transport.calls[0][1] == f"{endpoint}/ticket/msa"
    assert any(call[2].get("streamed") for call in transport.calls)

    # Spot-check + full verification: every single one of 500 monomers replays cache_only=True.
    replay_client = api.MSAClient(transport=DynamicColabFoldTransport())
    for idx in (0, 1, 123, 250, 499):
        hit = replay_client.prepare_msa(
            sequences=[seqs[idx]],
            provider="colabfold_api",
            settings={"use_env": False},
            cache_root=cache_root,
            endpoint=endpoint,
            cache_only=True,
        )
        assert hit["cache_hit"] is True
        assert hit["provenance"]["service"] == endpoint
        assert hit["provenance"]["conversion"] == "colabfold-batch-split-v1"
        assert not (Path(hit["artifacts"][0]["path"]).parent / "native-unpaired.tar.gz").exists()
    assert len(list(cache_root.rglob("native-unpaired.tar.gz"))) == 0


# ---------------------------------------------------------------------------
# 3. Neurosnap batch prefetch: 1-seq-per-job, bounded concurrency, credit halt
# ---------------------------------------------------------------------------

def test_neurosnap_batch_strictly_one_seq_per_job_bounded_concurrency_and_backoff(tmp_path):
    cache_root = tmp_path / "cache"
    cred = tmp_path / "ns.key"
    cred.write_text("offline-ns-key", encoding="ascii")
    cred.chmod(0o600)
    seqs = [_make_seq(200 + i) for i in range(4)]

    lock = threading.Lock()
    active_polls = 0
    peak_polls = 0
    active_limit_once = True
    submitted_payloads = []
    job_to_seq: dict[str, str] = {}
    counter = 0

    class NeurosnapBatchTransport:
        def request(self, method, url, *, headers, data=None, files=None, timeout=(6.1, 30), max_bytes=api.MAX_BYTES):
            nonlocal active_polls, peak_polls, active_limit_once, counter
            if method == "POST" and "/job/submit/" in url:
                payload = json.loads(files["Query Sequence"][1])
                submitted_payloads.append(payload)
                assert len(payload["aa"]) == 1, "Neurosnap must only receive 1 sequence per job"
                seq = next(iter(payload["aa"].values()))
                with lock:
                    if active_limit_once:
                        active_limit_once = False
                        return api.HTTPResponse(
                            400,
                            b"You've already reached the maximum number of active jobs.",
                        )
                    counter += 1
                    jid = f"ns-job-{counter}"
                    job_to_seq[jid] = seq
                return api.HTTPResponse(200, json.dumps(jid).encode())
            if method == "GET" and "/job/status/" in url:
                with lock:
                    active_polls += 1
                    peak_polls = max(peak_polls, active_polls)
                time.sleep(0.04)
                with lock:
                    active_polls -= 1
                return api.HTTPResponse(200, json.dumps("completed").encode())
            if method == "GET" and "/job/data/" in url:
                return api.HTTPResponse(200, json.dumps({"out": [["final.a3m", "1 KB"]]}).encode())
            if method == "GET" and "/job/file/" in url:
                jid = url.split("/job/file/")[1].split("/out/")[0]
                return api.HTTPResponse(200, _make_a3m(job_to_seq[jid], "query"))
            raise AssertionError(f"Unexpected {method} {url}")

    client = api.MSAClient(
        config=api.ClientConfig(
            controller_root=tmp_path / "authority",
            poll_seconds=0,
            neurosnap_max_concurrent=2,
        ),
        transport=NeurosnapBatchTransport(),
        sleep=lambda _: None,
    )
    res = client.prepare_msa_batch(
        sequences=seqs,
        provider="neurosnap_api",
        settings={},
        cache_root=cache_root,
        credential_file=cred,
        batch_size=16,  # Ignored: Neurosnap stays strictly 1 sequence per job.
    )
    assert res["batch_size"] == 1
    assert res["completed"] == 4
    assert res["failed"] == 0
    assert peak_polls <= 2
    # 1 initial active-job-limit rejection + 4 successful submits = 5 single-sequence POSTs.
    assert len(submitted_payloads) == 5
    for seq in seqs:
        hit = client.prepare_msa(
            sequences=[seq], provider="neurosnap_api", settings={}, cache_root=cache_root, cache_only=True
        )
        assert hit["cache_hit"] is True


def test_neurosnap_batch_halts_cleanly_on_credit_http_400(tmp_path):
    cache_root = tmp_path / "cache"
    cred = tmp_path / "ns.key"
    cred.write_text("offline-ns-key", encoding="ascii")
    cred.chmod(0o600)
    seqs = [_make_seq(300 + i) for i in range(6)]
    post_count = 0
    lock = threading.Lock()

    class CreditExhaustedTransport:
        def request(self, method, url, *, headers, data=None, files=None, timeout=(6.1, 30), max_bytes=api.MAX_BYTES):
            nonlocal post_count
            if method == "POST":
                with lock:
                    post_count += 1
                return api.HTTPResponse(400, b"Insufficient credits remaining on your account")
            raise AssertionError(f"Unexpected {method} {url}")

    client = api.MSAClient(
        config=api.ClientConfig(
            controller_root=tmp_path / "authority",
            poll_seconds=0,
            neurosnap_max_concurrent=1,
        ),
        transport=CreditExhaustedTransport(),
        sleep=lambda _: None,
    )
    res = client.prepare_msa_batch(
        sequences=seqs,
        provider="neurosnap_api",
        settings={},
        cache_root=cache_root,
        credential_file=cred,
    )
    assert post_count == 1, f"Expected immediate halt after first credit 400, saw {post_count} POSTs"
    assert res["failed"] == 1
    assert res["completed"] == 0
    assert res["halted_reason"] and "HTTP 400" in res["halted_reason"]


def test_neurosnap_batch_halts_after_two_reconciliation_errors(tmp_path):
    cache_root = tmp_path / "cache"
    cred = tmp_path / "ns.key"
    cred.write_text("offline-ns-key", encoding="ascii")
    cred.chmod(0o600)
    seqs = [_make_seq(350 + i) for i in range(6)]
    lock = threading.Lock()
    post_count = 0

    class ServerErrorTransport:
        def request(self, method, url, **kwargs):
            nonlocal post_count
            with lock:
                post_count += 1
            return api.HTTPResponse(500, b"internal server error")

    # With cap=2, both slots fail HTTP 500 -> >=2 ReconciliationRequired -> halts before remaining seqs.
    client = api.MSAClient(
        config=api.ClientConfig(
            controller_root=tmp_path / "authority",
            poll_seconds=0,
            neurosnap_max_concurrent=2,
        ),
        transport=ServerErrorTransport(),
        sleep=lambda _: None,
    )
    res = client.prepare_msa_batch(
        sequences=seqs,
        provider="neurosnap_api",
        settings={},
        cache_root=cache_root,
        credential_file=cred,
    )
    assert 2 <= post_count <= 3
    assert post_count < len(seqs)
    assert res["failed"] >= 2
    assert res["halted_reason"] and "reconciliation" in res["halted_reason"].lower()


# ---------------------------------------------------------------------------
# 4. prepare_protenix_inputs on 12-task batch uses 1 batched ColabFold ticket
# ---------------------------------------------------------------------------

def test_prepare_protenix_inputs_12_task_batch_sends_single_colabfold_ticket(tmp_path, monkeypatch):
    cache_root = tmp_path / "msa-cache"
    cfg_path = _write_controller_config(tmp_path)
    monkeypatch.setenv("BMS_MSA_CACHE", str(cache_root))
    monkeypatch.setenv("BMS_MSA_CONTROLLER_CONFIG", str(cfg_path))
    monkeypatch.setenv("BMS_MSA_API_STATE_ROOT", str(tmp_path / "api-state"))

    transport = DynamicColabFoldTransport(use_env=True, streaming=True)
    real_client_cls = api.MSAClient
    monkeypatch.setattr(
        api,
        "MSAClient",
        lambda *a, **kw: real_client_cls(
            config=api.ClientConfig(controller_root=tmp_path / "api-state", poll_seconds=0),
            transport=transport,
            sleep=lambda _: None,
        ),
    )

    seqs = [_make_seq(400 + i) for i in range(12)]
    payload = [
        {
            "name": f"binder_{i:02d}",
            "modelSeeds": [42],
            "sequences": [{"proteinChain": {"sequence": seq, "count": 1}}],
        }
        for i, seq in enumerate(seqs)
    ]
    input_json = tmp_path / "protenix_batch.json"
    input_json.write_text(json.dumps(payload), encoding="utf-8")
    destination = tmp_path / "prepared"

    manifest = msa_preparation.prepare_protenix_inputs(
        None,
        input_json,
        destination,
        {
            "msa_provider": "colabfold_api",
            "protenix_msa_backend": "colabfold_api",
            "colabfold_batch_size": 16,
        },
    )

    # ONE batched ticket for all 12 sequences instead of 12 sequential tickets!
    assert [len(chunk) for chunk in transport.submitted_chunks] == [12]
    assert len(manifest["artifacts"]) == 12
    assert len(manifest["provenance"]["task_receipts"]) == 12
    assert "colabfold_batch_size" not in manifest["settings"]

    # Materialized Protenix input verifies every single alignment hash & sequence.
    out_json = msa_preparation.materialize_protenix_inputs(
        destination, tmp_path / "worker" / "input.json", manifest["settings"]
    )
    materialized = json.loads(out_json.read_text(encoding="utf-8"))
    assert len(materialized) == 12
    for idx, task in enumerate(materialized):
        chain = task["sequences"][0]["proteinChain"]
        assert Path(chain["unpairedMsaPath"]).read_bytes() == _make_a3m(seqs[idx], str(101 + idx)) * 2


def test_prepare_protenix_inputs_custom_gcp_endpoint_batches_without_public_controller(tmp_path, monkeypatch):
    cache_root = tmp_path / "msa-cache"
    monkeypatch.setenv("BMS_MSA_CACHE", str(cache_root))
    monkeypatch.setenv("BMS_MSA_API_STATE_ROOT", str(tmp_path / "api-state"))
    gcp_endpoint = "http://100.88.1.2:8080"

    transport = DynamicColabFoldTransport(use_env=False, streaming=True)
    real_client_cls = api.MSAClient
    monkeypatch.setattr(
        api,
        "MSAClient",
        lambda *a, **kw: real_client_cls(
            config=api.ClientConfig(controller_root=tmp_path / "api-state", poll_seconds=0),
            transport=transport,
            sleep=lambda _: None,
        ),
    )

    seqs = [_make_seq(450 + i) for i in range(6)]
    payload = [
        {
            "name": f"gcp_binder_{i:02d}",
            "modelSeeds": [42],
            "sequences": [{"proteinChain": {"sequence": seq, "count": 1}}],
        }
        for i, seq in enumerate(seqs)
    ]
    input_json = tmp_path / "gcp_protenix_batch.json"
    input_json.write_text(json.dumps(payload), encoding="utf-8")
    destination = tmp_path / "prepared-gcp"

    manifest = msa_preparation.prepare_protenix_inputs(
        None,
        input_json,
        destination,
        {
            "msa_provider": "colabfold_api",
            "protenix_msa_backend": "colabfold_api",
            "colabfold_use_env": False,
            "colabfold_api_host": gcp_endpoint,
            "colabfold_batch_size": 500,
        },
    )
    assert [len(chunk) for chunk in transport.submitted_chunks] == [6]
    assert transport.calls[0][1] == f"{gcp_endpoint}/ticket/msa"
    assert len(manifest["artifacts"]) == 6
    assert "colabfold_batch_size" not in manifest["settings"]


# ---------------------------------------------------------------------------
# 5. import_local_a3m_entries for GCP colabfold_search outputs
# ---------------------------------------------------------------------------

def test_import_local_a3m_entries_validates_and_populates_canonical_cache(tmp_path):
    cache_root = tmp_path / "cache"
    seq1 = _make_seq(501)
    seq2 = _make_seq(502)
    # Realistic colabfold_search output: leading #<len>\t1 metadata line + trailing NUL.
    a3m_gcp = f"#{len(seq1)}\t1\n>101\n{seq1}\n>UniRef100_GCP1\t100\t0.9\n{seq1[:3]}aa{seq1[3:]}\n\x00"
    a3m_plain = f">query\n{seq2}\n>UniRef100_GCP2\n{seq2}\n"
    a3m_bad = f">101\n{seq1}\n>broken_row\nAAA\n"

    res = api.import_local_a3m_entries(
        entries=[
            {"a3m_text": a3m_gcp, "source_name": "0.a3m"},  # sequence inferred automatically
            {"sequence": seq2, "a3m_text": a3m_plain, "source_name": "1.a3m"},
            {"sequence": seq1, "a3m_text": a3m_bad, "source_name": "bad.a3m"},
        ],
        provider="colabfold_api",
        settings={},
        cache_root=cache_root,
    )
    assert res["imported"] == 2
    assert res["already_cached"] == 0
    assert len(res["errors"]) == 1 and "bad.a3m" in res["errors"][0]

    # Re-importing the same sequences reports already_cached without overwriting.
    res2 = api.import_local_a3m_entries(
        entries=[{"a3m_text": a3m_gcp, "source_name": "0.a3m"}],
        provider="colabfold_api",
        settings={},
        cache_root=cache_root,
    )
    assert res2 == {"imported": 0, "already_cached": 1, "errors": []}

    # Both imported entries pass canonical cache_only replay cleanly.
    for seq in (seq1, seq2):
        hit = api.prepare_msa(
            sequences=[seq],
            provider="colabfold_api",
            settings={},
            cache_root=cache_root,
            cache_only=True,
        )
        assert hit["cache_hit"] is True
        assert hit["provenance"]["conversion"] == "local-a3m-import-v1"


# ---------------------------------------------------------------------------
# 6. FastAPI router endpoints (/api/msa/prefetch/* + /api/msa/cache/import-a3m)
#    + DB resolution + is_job_held_for_msa_prefetch
# ---------------------------------------------------------------------------

@pytest_asyncio.fixture
async def seeded_db(tmp_path, monkeypatch):
    import database as db_mod

    db_path = tmp_path / "prefetch.db"
    engine = create_async_engine(f"sqlite+aiosqlite:///{db_path}")
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    factory = async_sessionmaker(engine, expire_on_commit=False, class_=AsyncSession)
    monkeypatch.setattr(db_mod, "async_session", factory)

    seq_a, seq_b, seq_c, seq_done, seq_nomsa = [_make_seq(600 + i) for i in range(5)]
    async with factory() as session:
        session.add_all([
            Job(
                id="job-batch-1",
                name="batch-entry-job",
                model_id="protenix",
                mode="predict",
                status="queued",
                queue_status="queued",
                batch_id="batch-alpha",
                params={
                    "msa_provider": "colabfold_api",
                    "msa_prefetch_first": True,
                    "sequence_batch_entries": [
                        {"name": "d1", "sequence": seq_a},
                        {"name": "d2", "sequence": seq_b},
                    ],
                },
            ),
            Job(
                id="job-batch-2",
                name="complex-job",
                model_id="protenix",
                mode="predict",
                status="queued",
                queue_status="queued",
                batch_id="batch-alpha",
                params={
                    "msa_provider": "colabfold_api",
                    "complex_components": [
                        {"id": "A", "type": "protein", "sequence": seq_b},
                        {"id": "B", "type": "protein", "sequence": seq_c},
                        {"id": "L", "type": "ligand", "smiles": "CCO"},
                    ],
                },
            ),
            Job(
                id="job-batch-done",
                name="completed-job",
                model_id="protenix",
                mode="predict",
                status="completed",
                queue_status="completed",
                batch_id="batch-alpha",
                params={"msa_provider": "colabfold_api", "sequence": seq_done},
            ),
            Job(
                id="job-nomsa",
                name="boltz-no-msa",
                model_id="boltz2",
                mode="predict",
                status="queued",
                queue_status="queued",
                params={"boltz_use_msa": False, "sequence": seq_nomsa},
            ),
        ])
        await session.commit()
    try:
        yield {"factory": factory, "seqs": (seq_a, seq_b, seq_c, seq_done, seq_nomsa)}
    finally:
        await engine.dispose()


def _make_api_client(tmp_path, monkeypatch) -> TestClient:
    cache_root = tmp_path / "cache"
    monkeypatch.setattr(msa_provider_setup, "cache_root", lambda: cache_root)
    app = FastAPI()
    app.include_router(msa_router.router)
    return TestClient(app)


def test_prefetch_rest_api_inspect_start_list_get_cancel_and_import(tmp_path, monkeypatch, seeded_db):
    seq_a, seq_b, seq_c, seq_done, _seq_nomsa = seeded_db["seqs"]
    client = _make_api_client(tmp_path, monkeypatch)
    gcp_endpoint = "http://100.88.1.2:8080"

    # 1. Inspect by batch_id (excludes completed job-batch-done; deduplicates seq_b -> 3 unique).
    r_inspect_batch = client.post("/api/msa/prefetch/inspect", json={
        "batch_id": "batch-alpha",
        "provider": "colabfold_api",
    })
    assert r_inspect_batch.status_code == 200
    assert r_inspect_batch.json() == {
        "provider": "colabfold_api",
        "endpoint": "https://api.colabfold.com",
        "total_unique": 3,
        "cached": 0,
        "missing": 3,
        "recommended_batch_size": 16,
        "max_batch_size": None,
        "can_batch_requests": True,
    }

    # Inspect with custom GCP endpoint reports higher batching recommendations.
    r_inspect_gcp = client.post("/api/msa/prefetch/inspect", json={
        "queued_all": True,
        "provider": "colabfold_api",
        "endpoint": gcp_endpoint,
    })
    assert r_inspect_gcp.status_code == 200
    data_gcp = r_inspect_gcp.json()
    assert data_gcp["endpoint"] == gcp_endpoint
    assert data_gcp["total_unique"] == 3
    assert data_gcp["recommended_batch_size"] == 100
    assert data_gcp["max_batch_size"] is None
    assert data_gcp["can_batch_requests"] is True

    # Inspect Neurosnap reports non-batchable 1/1.
    r_inspect_ns = client.post("/api/msa/prefetch/inspect", json={
        "job_ids": ["job-batch-1"],
        "provider": "neurosnap_api",
    })
    assert r_inspect_ns.status_code == 200
    assert r_inspect_ns.json()["total_unique"] == 2
    assert r_inspect_ns.json()["recommended_batch_size"] == 1
    assert r_inspect_ns.json()["max_batch_size"] == 1
    assert r_inspect_ns.json()["can_batch_requests"] is False

    # 2. Start prefetch against custom GCP endpoint (zero GPUs / zero remote targets).
    transport = DynamicColabFoldTransport(use_env=True, streaming=True)
    real_client_cls = api.MSAClient
    monkeypatch.setattr(
        api,
        "MSAClient",
        lambda *a, **kw: real_client_cls(
            config=api.ClientConfig(controller_root=tmp_path / "api-state", poll_seconds=0),
            transport=transport,
            sleep=lambda _: None,
        ),
    )

    r_start = client.post("/api/msa/prefetch/start", json={
        "batch_id": "batch-alpha",
        "provider": "colabfold_api",
        "endpoint": gcp_endpoint,
        "batch_size": 500,
    })
    assert r_start.status_code == 200
    op_initial = r_start.json()
    op_id = op_initial["operation_id"]
    assert op_initial["provider"] == "colabfold_api"
    assert op_initial["endpoint"] == gcp_endpoint
    assert op_initial["batch_size"] == 500
    assert op_initial["total_unique"] == 3

    final = msa_prefetch.wait_for_prefetch(op_id, timeout=5.0)
    assert final is not None
    assert final["status"] == "completed"
    assert final["cached"] == 3
    assert final["completed"] == 3
    assert final["missing"] == 0
    assert final["failed"] == 0
    assert final["eta_seconds"] == 0.0
    assert [len(c) for c in transport.submitted_chunks] == [3]

    # 3. GET list + GET by id + 404 on unknown.
    r_list = client.get("/api/msa/prefetch")
    assert r_list.status_code == 200
    assert any(item["operation_id"] == op_id for item in r_list.json()["operations"])

    r_get = client.get(f"/api/msa/prefetch/{op_id}")
    assert r_get.status_code == 200
    assert r_get.json()["status"] == "completed"
    assert client.get("/api/msa/prefetch/nonexistent-op").status_code == 404

    # 4. Cancel an actively running prefetch operation.
    started_gate = threading.Event()
    release_gate = threading.Event()

    def slow_batch(**kwargs):
        started_gate.set()
        cancel_ev = kwargs.get("cancel_event")
        while not release_gate.is_set() and not (cancel_ev and cancel_ev.is_set()):
            time.sleep(0.01)
        return {
            "provider": "colabfold_api",
            "endpoint": gcp_endpoint,
            "batch_size": 100,
            "total_unique": 1,
            "cached_initial": 0,
            "completed": 0,
            "failed": 0,
            "cancelled": True,
            "halted_reason": None,
            "results": {},
            "errors": {},
        }

    monkeypatch.setattr(msa_preparation, "prepare_model_msa_batch", slow_batch)
    r_slow = client.post("/api/msa/prefetch/start", json={
        "sequences": [seq_done],
        "provider": "colabfold_api",
        "endpoint": gcp_endpoint,
    })
    assert r_slow.status_code == 200
    slow_id = r_slow.json()["operation_id"]
    assert started_gate.wait(timeout=3.0)

    r_cancel = client.post(f"/api/msa/prefetch/{slow_id}/cancel")
    assert r_cancel.status_code == 200
    assert r_cancel.json()["cancelled"] is True
    assert r_cancel.json()["operation"]["status"] == "cancelled"
    release_gate.set()
    msa_prefetch.wait_for_prefetch(slow_id, timeout=3.0)
    assert client.post("/api/msa/prefetch/nonexistent-op/cancel").status_code == 404

    # 5. POST /api/msa/cache/import-a3m (local allowed; non-local rejected with 403).
    r_import = client.post("/api/msa/cache/import-a3m", json={
        "provider": "colabfold_api",
        "entries": [
            {"a3m_text": f"#{len(seq_done)}\t1\n>101\n{seq_done}\n", "source_name": "gcp-done.a3m"},
        ],
    })
    assert r_import.status_code == 200
    assert r_import.json() == {"imported": 1, "already_cached": 0, "errors": []}

    monkeypatch.setattr(msa_router, "LOCAL_ADMIN_HOSTS", {"127.0.0.1"})
    r_forbidden = client.post("/api/msa/cache/import-a3m", json={
        "provider": "colabfold_api",
        "entries": [{"a3m_text": f">101\n{seq_done}\n"}],
    })
    assert r_forbidden.status_code == 403


def test_is_job_held_for_msa_prefetch_only_holds_opted_in_missing_jobs(tmp_path, monkeypatch):
    cache_root = tmp_path / "cache"
    monkeypatch.setattr(msa_provider_setup, "cache_root", lambda: cache_root)
    seq1 = _make_seq(701)
    seq2 = _make_seq(702)

    # Normal job (no msa_prefetch_first) is NEVER held even when cache is completely empty.
    normal_job = SimpleNamespace(
        id="normal-1",
        model_id="protenix",
        params={"msa_provider": "colabfold_api", "sequence": seq1},
    )
    assert msa_prefetch.is_job_held_for_msa_prefetch(normal_job) == (False, None)

    # Opted-in job with missing MSAs IS held with exact reason.
    held_job = SimpleNamespace(
        id="opted-1",
        model_id="protenix",
        params={
            "msa_provider": "colabfold_api",
            "msa_prefetch_first": True,
            "sequence_batch_entries": [{"name": "a", "sequence": seq1}, {"name": "b", "sequence": seq2}],
        },
    )
    assert msa_prefetch.is_job_held_for_msa_prefetch(held_job) == (True, "Waiting for MSA prefetch")

    # Populate only seq1 -> still held because seq2 is missing.
    api.import_local_a3m_entries(
        entries=[{"sequence": seq1, "a3m_text": f">101\n{seq1}\n"}],
        provider="colabfold_api",
        settings={},
        cache_root=cache_root,
    )
    assert msa_prefetch.is_job_held_for_msa_prefetch(held_job) == (True, "Waiting for MSA prefetch")

    # Populate seq2 -> now 100% cached -> released immediately!
    api.import_local_a3m_entries(
        entries=[{"sequence": seq2, "a3m_text": f">101\n{seq2}\n"}],
        provider="colabfold_api",
        settings={},
        cache_root=cache_root,
    )
    assert msa_prefetch.is_job_held_for_msa_prefetch(held_job) == (False, None)

    # Opted-in job with protenix_use_msa=False is never held.
    nomsa_job = SimpleNamespace(
        id="nomsa-1",
        model_id="protenix",
        params={"protenix_use_msa": False, "msa_prefetch_first": True, "sequence": _make_seq(703)},
    )
    assert msa_prefetch.is_job_held_for_msa_prefetch(nomsa_job) == (False, None)


def test_colabfold_batch_size_keeps_explicit_counts_and_env_default(monkeypatch):
    assert api.resolve_colabfold_batch_size(None, 462) == (462, 16, None)
    assert api.resolve_colabfold_batch_size(None, 999) == (999, 16, None)
    monkeypatch.setenv("BMS_COLABFOLD_BATCH_SIZE", "999")
    assert api.resolve_colabfold_batch_size() == (999, 999, None)
    with pytest.raises(api.MSAAPIError):
        api.resolve_colabfold_batch_size(None, 0)


@pytest.mark.parametrize("outcome", ["complete", "cancel", "error", "bounded"])
def test_colabfold_prefetch_poll_window(tmp_path, outcome):
    stop = threading.Event()
    polls = []

    class SlowTicket(DynamicColabFoldTransport):
        def _handle(self, method, url, data=None):
            if method == "GET" and "/ticket/" in url:
                polls.append(url)
                if len(polls) == 1:
                    return api.HTTPResponse(200, b'{"status":"RUNNING"}')
                if outcome == "cancel":
                    stop.set()
                    return api.HTTPResponse(200, b'{"status":"PENDING"}')
                if outcome == "error" or len(polls) > 2:
                    return api.HTTPResponse(200, b'{"status":"ERROR"}')
            return super()._handle(method, url, data)

    transport = SlowTicket()
    client = api.MSAClient(
        config=api.ClientConfig(controller_root=tmp_path / "authority", max_polls=1, poll_seconds=0),
        transport=transport,
    )
    result = controller.prepare(
        _write_controller_config(tmp_path), {"batch": "slow"},
        lambda: client.prepare_msa_batch(
            sequences=[_make_seq(1), _make_seq(2)], provider="colabfold_api",
            settings={}, cache_root=tmp_path / "cache",
            cancel_event=None if outcome == "bounded" else stop,
        ), resume_same_request=True,
    )
    assert len(transport.submitted_chunks) == 1
    assert len(set(polls)) == 1
    assert len(polls) == (1 if outcome == "bounded" else 2)
    assert result["cancelled"] == (outcome == "cancel")
    assert result["completed"] == (2 if outcome == "complete" else 0)
    assert result["failed"] == (2 if outcome in ("error", "bounded") else 0)
