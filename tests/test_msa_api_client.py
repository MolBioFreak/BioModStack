"""OFFLINE, fixture-labelled provider HTTP contract tests; NOT live acceptance.

Native shapes follow ColabFold run_mmseqs2 and the Neurosnap API tutorial/service
metadata linked in biomodstack_msa_api. A3M bytes, IDs and filenames are synthetic
fixtures; no paid job, sequence submission, account key or provider sample is used.
Run from platform/api with the locked dev environment and socket guard enabled.
"""
import io
import json
import os
from pathlib import Path
import sys
import tarfile

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import biomodstack_msa_api as api

SEQ = "ACDEFGHIKLMNPQRSTVWYA"
SEQ2 = "CDEFGHIKLMNPQRSTVWYAC"
FIXTURE_KEY = "offline-fixture-not-a-real-key"


def a3m(seq=SEQ, identifier="101", insertion=True):
    row = seq[:3] + ("gg" if insertion else "") + seq[3:]
    return f">{identifier}\n{seq}\n>fixture-hit\n{row}\n".encode()


def archive(files=None, sequences=None, role="unpaired", use_env=True):
    sequences = sequences or [SEQ]
    native = b"\x00".join(a3m(seq, str(101 + i)) for i, seq in enumerate(sequences)) + b"\x00"
    if files is None:
        files = {"pair.a3m": native} if role == "paired" else {"uniref.a3m": native}
        if role == "unpaired" and use_env:
            files["bfd.mgnify30.metaeuk30.smag30.a3m"] = native
    result = io.BytesIO()
    with tarfile.open(fileobj=result, mode="w:gz") as tar:
        for name, content in files.items():
            info = tarfile.TarInfo(name)
            info.size = len(content)
            tar.addfile(info, io.BytesIO(content))
    return result.getvalue()


def response(value, status=200, retry_after=None):
    return api.HTTPResponse(status, value if isinstance(value, bytes) else json.dumps(value).encode(), retry_after)


class FixtureHTTP:
    def __init__(self, *responses):
        self.responses = list(responses)
        self.calls = []
        self.observer = None

    def request(self, method, url, **kwargs):
        self.calls.append((method, url, kwargs))
        if self.observer:
            self.observer(method, url)
        assert self.responses, "unexpected request in offline fixture transport"
        result = self.responses.pop(0)
        if isinstance(result, BaseException):
            raise result
        return result


@pytest.fixture
def setup(tmp_path):
    credential = tmp_path / "fixture-key"
    credential.write_text(FIXTURE_KEY)
    credential.chmod(0o600)
    return dict(cache_root=tmp_path / "cache", credential_file=credential,
                sequences=[SEQ], provider="neurosnap_api", settings={})


def client(tmp_path, transport, **kwargs):
    class QualifiedFixtureClient(api.MSAClient):
        """Exercise offline ColabFold fixtures through the real controller gate."""
        def prepare_msa(self, **args):
            run = super().prepare_msa
            if args['provider'] != 'colabfold_api' or args.get('cache_only'):
                return run(**args)
            try:
                return run(**{**args, 'cache_only': True})
            except api.MSACacheMiss:
                pass
            from biomodstack_msa_controller import prepare
            config = tmp_path / 'fixture-controller.json'
            config.write_text(json.dumps({'role': 'msa_controller',
                'machine_id': Path('/etc/machine-id').read_text().strip(),
                'qualified_single_egress': True,
                'egress_identity': 'offline-fixture-not-network-proof',
                'state_dir': str(tmp_path / 'qualified-controller')}))
            _, digest = self._identity(args['sequences'], args['provider'], args['settings'])
            request = {'request_digest': digest, 'cache_root': str(args['cache_root'])}
            return prepare(config, request, lambda: run(**args), resume_same_request=True)

    return QualifiedFixtureClient(config=api.ClientConfig(controller_root=tmp_path / "authority",
                                                poll_seconds=0, **kwargs),
                         transport=transport, sleep=lambda _: None)


def ns_success(name="provider chosen MSA.a3m"):
    return [response("fixture-job"), response("completed"),
            response({"config": {}, "in": [], "out": [["summary.txt", "5 B"], [name, "1 KB"]]}),
            response(a3m(identifier="query"))]


def cf_args(setup, **settings):
    return {**setup, "provider": "colabfold_api", "credential_file": None, "settings": settings}


def cf_success(sequences=None, role="unpaired", use_env=True, remote_id="fixture-ticket"):
    return [response({"id": remote_id, "status": "PENDING"}), response({"status": "COMPLETE"}),
            response(archive(sequences=sequences, role=role, use_env=use_env))]


@pytest.mark.parametrize('status', [408, 429, 500, 502, 503, 504])
@pytest.mark.parametrize('attempts', [1, 3])
def test_exhausted_safe_get_retains_ticket_and_recovers(tmp_path, setup, status, attempts):
    transport = FixtureHTTP(response('fixture-job'), *[response(b'', status) for _ in range(attempts)])
    with pytest.raises(api.PendingMSA) as pending:
        client(tmp_path, transport, safe_attempts=attempts).prepare_msa(**setup)
    operation = pending.value.operation
    assert operation['provider'] == 'neurosnap_api'
    assert operation['tickets'] == {'unpaired': {'phase': 'polling', 'remote_id': 'fixture-job'}}
    assert len(operation['request_digest']) == 64
    assert operation['retry_after_seconds'] == 0
    assert FIXTURE_KEY not in json.dumps(operation) and SEQ not in json.dumps(operation)
    assert len(transport.calls) == attempts + 1
    recovery = FixtureHTTP(*ns_success()[1:])
    assert client(tmp_path, recovery).prepare_msa(**setup)['artifacts']
    assert all(method == 'GET' for method, _, _ in recovery.calls)


@pytest.mark.parametrize('date_header', [False, True])
@pytest.mark.parametrize('attempts', [1, 3])
def test_final_safe_get_retry_after_preserves_delay(tmp_path, setup, monkeypatch, date_header, attempts):
    from datetime import datetime, timezone
    from email.utils import format_datetime
    now = datetime(2026, 9, 11, tzinfo=timezone.utc)
    class Clock(datetime):
        @classmethod
        def now(cls, tz=None):
            return now
    monkeypatch.setattr(api, 'datetime', Clock)
    header = format_datetime(now.replace(second=45), usegmt=True) if date_header else '45'
    transport = FixtureHTTP(response('fixture-job'), *[response(b'', 503) for _ in range(attempts - 1)],
                            response(b'', 429, header))
    with pytest.raises(api.PendingMSA) as pending:
        client(tmp_path, transport, safe_attempts=attempts).prepare_msa(**setup)
    assert pending.value.operation['retry_after_seconds'] == 45
    assert pending.value.operation['tickets']['unpaired']['remote_id'] == 'fixture-job'
    assert len(transport.calls) == attempts + 1


@pytest.mark.parametrize('signed', [False, True])
def test_requests_transport_loss_is_pending_and_resumes(tmp_path, setup, monkeypatch, signed):
    import requests
    class Session:
        def __enter__(self):
            return self
        def __exit__(self, *args):
            return False
        def request(self, *args, **kwargs):
            raise requests.ConnectionError('fixture sensitive transport details')
    monkeypatch.setattr(requests, 'Session', Session)
    class Transport(FixtureHTTP):
        def request(self, method, url, **kwargs):
            if not self.responses:
                self.calls.append((method, url, kwargs))
                return api.RequestsTransport().request(method, url, **kwargs)
            return super().request(method, url, **kwargs)
    replies = (ns_success('native.a3m')[:-1] + [api.HTTPResponse(307, b'', location=SIGNED_FIXTURE_URL)]
               if signed else [response('fixture-job')])
    transport = Transport(*replies)
    with pytest.raises(api.PendingMSA) as pending:
        client(tmp_path, transport, safe_attempts=1).prepare_msa(**setup)
    assert pending.value.operation['tickets']['unpaired'] == {
        'phase': 'complete' if signed else 'polling', 'remote_id': 'fixture-job'}
    assert 'sensitive' not in str(pending.value)
    assert FIXTURE_KEY not in json.dumps(pending.value.operation)
    if signed:
        assert transport.calls[-1][2]['headers'] == {}
        assert 'X-Amz-Signature' not in json.dumps(pending.value.operation)
    recovery = FixtureHTTP(*(ns_success()[2:] if signed else ns_success()[1:]))
    assert client(tmp_path, recovery).prepare_msa(**setup)['artifacts']
    assert all(method == 'GET' for method, _, _ in recovery.calls)
    for path in setup['cache_root'].rglob('*.json'):
        assert FIXTURE_KEY not in path.read_text() and 'X-Amz-Signature' not in path.read_text()


@pytest.mark.parametrize('failure', [response(b'', 401), api.MSAAPIError('unsafe response'), response(b'x' * 101)])
def test_unsafe_get_is_error_not_pending(tmp_path, setup, failure):
    transport = FixtureHTTP(response('fixture-job'), failure)
    with pytest.raises(api.MSAAPIError) as error:
        client(tmp_path, transport, max_bytes=100).prepare_msa(**setup)
    assert not isinstance(error.value, api.PendingMSA)
    assert len(transport.calls) == 2


def test_neurosnap_multipart_native_artifact_and_durable_id(tmp_path, setup):
    transport = FixtureHTTP(*ns_success())
    c = client(tmp_path, transport)

    def durable(method, url):
        if "/status/" in url:
            state = json.loads(next(setup["cache_root"].rglob("state.json")).read_text())
            assert state["tickets"]["unpaired"]["remote_id"] == "fixture-job"
    transport.observer = durable
    result = c.prepare_msa(**setup)
    assert set(result) == {"provider", "request_digest", "artifacts", "provenance", "cache_hit"}
    assert not result["cache_hit"]
    method, url, kwargs = transport.calls[0]
    assert method == "POST" and url == "https://neurosnap.ai/api/job/submit/mmseqs2%20MSA%20Generation"
    assert kwargs["headers"]["X-API-KEY"] == FIXTURE_KEY
    assert kwargs["data"] is None
    fields = {key: value for key, (filename, value) in kwargs["files"].items() if filename is None}
    assert fields == {"Query Sequence": json.dumps({"aa": {"query": SEQ}, "dna": {}, "rna": {}}),
                      "Coverage": "35", "Identity threshold": "25", "Max Sequences": "1000000",
                      "Force Uppercase": "false", "Pad Sequences": "false"}
    assert transport.calls[-1][1].endswith("/out/provider%20chosen%20MSA.a3m")
    assert Path(result["artifacts"][0]["path"]).read_bytes() == a3m(identifier="query")
    assert result["provenance"]["database_version"] is None
    for path in setup["cache_root"].rglob("*"):
        if path.is_file():
            assert FIXTURE_KEY.encode() not in path.read_bytes()
    # A verified cache hit needs neither a key read nor HTTP, including cache-only.
    replay = c.prepare_msa(**{**setup, "credential_file": tmp_path / "missing"}, cache_only=True)
    assert replay["cache_hit"] and replay["artifacts"] == result["artifacts"]
    assert len(transport.calls) == 4


@pytest.mark.parametrize("env,filter_,mode", [(True, True, "env"), (False, True, "all"),
                                               (True, False, "env-nofilter"), (False, False, "nofilter")])
def test_colabfold_native_modes_and_cache(tmp_path, setup, env, filter_, mode):
    transport = FixtureHTTP(*cf_success(use_env=env))
    args = cf_args(setup, use_env=env, use_filter=filter_)
    c = client(tmp_path, transport)
    result = c.prepare_msa(**args)
    assert transport.calls[0][1] == "https://api.colabfold.com/ticket/msa"
    assert transport.calls[0][2]["data"] == {"q": f">101\n{SEQ}\n", "mode": mode}
    assert "X-API-KEY" not in transport.calls[0][2]["headers"]
    expected = a3m() * (2 if env else 1)
    assert Path(result["artifacts"][0]["path"]).read_bytes() == expected
    assert c.prepare_msa(**args)["cache_hit"]
    assert len(transport.calls) == 3


def test_colabfold_complex_native_pairing_no_synthetic_rows(tmp_path, setup):
    sequences = [SEQ, SEQ2]
    transport = FixtureHTTP(*cf_success(sequences), *cf_success(sequences, role="paired", remote_id="pair-ticket"))
    result = client(tmp_path, transport).prepare_msa(**{**cf_args(setup, pairing_mode="unpaired_paired",
                                                                              pairing_strategy="complete"),
                                                      "sequences": sequences})
    assert len(result["artifacts"]) == 4
    assert transport.calls[3][1].endswith("/ticket/pair")
    assert transport.calls[3][2]["data"]["mode"] == "paircomplete-env"
    for item in result["artifacts"]:
        expected = a3m(sequences[item["chain_index"]], str(101 + item["chain_index"]))
        assert Path(item["path"]).read_bytes() == expected * (2 if item["role"] == "unpaired" else 1)


def test_unpaired_duplicate_chains_preserve_index(tmp_path, setup):
    transport = FixtureHTTP(*cf_success())
    result = client(tmp_path, transport).prepare_msa(**{**cf_args(setup), "sequences": [SEQ, SEQ]})
    assert [x["chain_index"] for x in result["artifacts"]] == [0, 1]
    assert transport.calls[0][2]["data"]["q"] == f">101\n{SEQ}\n"


@pytest.mark.parametrize("settings", [{"coverage": 9}, {"coverage": float("nan")},
    {"identity_threshold": 101}, {"max_sequences": 10.5}, {"max_sequences": True},
    {"force_uppercase": True}, {"pad_sequences": True}, {"force_uppercase": "false"},
    {"pairing_mode": "paired"}, {"use_env": True}, {"coverage": 35, "msa_neurosnap_coverage_percent": 35}])
def test_neurosnap_unsupported_settings_before_io(tmp_path, setup, settings):
    transport = FixtureHTTP()
    with pytest.raises(api.MSAAPIError):
        client(tmp_path, transport).prepare_msa(**{**setup, "settings": settings,
                                                   "credential_file": tmp_path / "not-read"})
    assert not transport.calls and not setup["cache_root"].exists()


@pytest.mark.parametrize("settings", [{"use_templates": True}, {"pairing_mode": "invented"},
    {"pairing_strategy": "invented"}, {"use_filter": "false"}, {"sensitivity": 7},
    {"pairing_mode": "paired", "use_filter": False}])
def test_colabfold_unsupported_before_submit(tmp_path, setup, settings):
    transport = FixtureHTTP()
    with pytest.raises(api.MSAAPIError):
        client(tmp_path, transport).prepare_msa(**cf_args(setup, **settings))
    assert not transport.calls


def test_neurosnap_alias_defaults_and_bounds():
    assert api.validate_settings("neurosnap_api", {"msa_neurosnap_coverage_percent": 90,
        "msa_neurosnap_identity_percent": 25, "msa_neurosnap_max_sequences": 10,
        "msa_neurosnap_force_uppercase": False, "msa_neurosnap_pad_sequences": False}) == {
            "coverage": 90, "identity_threshold": 25, "max_sequences": 10,
            "force_uppercase": False, "pad_sequences": False, "pairing_mode": "unpaired"}
    assert api.validate_settings("neurosnap_api", {}) == {
        "coverage": 35, "identity_threshold": 25, "max_sequences": 1000000,
        "force_uppercase": False, "pad_sequences": False, "pairing_mode": "unpaired"}
    assert api.validate_settings("colabfold_api", {})["use_env"] is True


@pytest.mark.parametrize("sequences", [[], ["short"], [SEQ.lower()], [SEQ + "\n"], [SEQ] * 11, ["A" * 25001]])
def test_neurosnap_sequence_bounds_before_submit(tmp_path, setup, sequences):
    transport = FixtureHTTP()
    with pytest.raises(api.MSAAPIError):
        client(tmp_path, transport).prepare_msa(**{**setup, "sequences": sequences})
    assert not transport.calls


def test_request_identity_includes_provider_chain_order_and_settings(tmp_path):
    c = client(tmp_path, FixtureHTTP())
    digests = [c._identity(sequences, provider, settings)[1] for sequences, provider, settings in [
        ([SEQ], "colabfold_api", {}), ([SEQ], "colabfold_api", {"use_env": False}),
        ([SEQ2], "colabfold_api", {}), ([SEQ], "neurosnap_api", {}),
        ([SEQ], "neurosnap_api", {"coverage": 40}),
        ([SEQ, SEQ2], "colabfold_api", {}), ([SEQ2, SEQ], "colabfold_api", {}),
        ([SEQ, SEQ2], "colabfold_api", {"pairing_mode": "paired"})]]
    assert len(set(digests)) == len(digests)
    assert c._identity([SEQ], "neurosnap_api", {"coverage": 35})[1] == c._identity(
        [SEQ], "neurosnap_api", {"msa_neurosnap_coverage_percent": 35.0})[1]


@pytest.mark.parametrize("target", ["chain", "native", "identity", "query", "role", "missing"])
def test_cache_corruption_never_resubmits(tmp_path, setup, target):
    transport = FixtureHTTP(*ns_success())
    c = client(tmp_path, transport)
    result = c.prepare_msa(**setup)
    entry = Path(result["artifacts"][0]["path"]).parent
    manifest_path = entry / "manifest.json"
    manifest = json.loads(manifest_path.read_text())
    if target == "chain":
        (entry / "chain-0-unpaired.a3m").write_bytes(b"corrupt")
    elif target == "native":
        (entry / "native-unpaired.a3m").write_bytes(b"corrupt")
    elif target == "identity":
        manifest["identity"]["settings"]["coverage"] = 40
    elif target == "query":
        data = a3m(SEQ2)
        (entry / "chain-0-unpaired.a3m").write_bytes(data)
        manifest["artifacts"][0]["sha256"] = api._hash(data)
    elif target == "role":
        manifest["artifacts"][0]["role"] = "paired"
    elif target == "missing":
        manifest["artifacts"] = []
    manifest_path.write_text(json.dumps(manifest))
    with pytest.raises(api.MSAAPIError):
        c.prepare_msa(**setup)
    assert len(transport.calls) == 4


def test_cache_only_miss_reads_no_credential_submits_nothing(tmp_path, setup):
    transport = FixtureHTTP()
    with pytest.raises(api.MSAAPIError, match="no verified"):
        client(tmp_path, transport).prepare_msa(**{**setup, "credential_file": tmp_path / "absent"}, cache_only=True)
    assert not transport.calls
    assert not list(setup["cache_root"].rglob("state.json"))


def test_restart_same_id_and_other_cache_root_blocked(tmp_path, setup):
    first = FixtureHTTP(response("fixture-job"), response("running"))
    with pytest.raises(api.PendingMSA):
        client(tmp_path, first, max_polls=1).prepare_msa(**setup)
    # Same digest in a different cache root is always blocked regardless of concurrency cap.
    same_digest_other_root = FixtureHTTP()
    with pytest.raises(api.ReconciliationRequired):
        client(tmp_path, same_digest_other_root).prepare_msa(**{**setup, "cache_root": tmp_path / "other"})
    assert not same_digest_other_root.calls
    # Different digest in another cache root is blocked when cap=1 is saturated.
    blocked = FixtureHTTP()
    with pytest.raises(api.ReconciliationRequired):
        client(tmp_path, blocked, neurosnap_max_concurrent=1).prepare_msa(
            **{**setup, "cache_root": tmp_path / "other", "settings": {"coverage": 40}}
        )
    assert not blocked.calls
    second = FixtureHTTP(*ns_success()[1:])
    result = client(tmp_path, second).prepare_msa(**setup)
    assert not result["cache_hit"]
    assert all(method == "GET" for method, _, _ in second.calls)
    assert all("fixture-job" in url for _, url, _ in second.calls)


@pytest.mark.parametrize("failure", [TimeoutError("secret body"), response(b"not json"),
    response({"status": "RATELIMIT"}), response("", 429), response("", 401), response("", 500),
    response("", 302)])
def test_ambiguous_submit_is_never_retried(tmp_path, setup, failure):
    first = FixtureHTTP(failure)
    with pytest.raises(api.ReconciliationRequired, match="never automatically resubmit") as error:
        client(tmp_path, first).prepare_msa(**setup)
    assert "secret body" not in str(error.value)
    assert len(first.calls) == 1
    second = FixtureHTTP()
    with pytest.raises(api.ReconciliationRequired, match="no durable remote ID"):
        client(tmp_path, second).prepare_msa(**setup)
    assert not second.calls


@pytest.mark.parametrize("status", ["failed", "deleted", "cancelled"])
def test_terminal_state_is_durable_no_resubmit(tmp_path, setup, status):
    first = FixtureHTTP(response("fixture-job"), response(status))
    with pytest.raises(api.MSAAPIError, match="terminated"):
        client(tmp_path, first).prepare_msa(**setup)
    with pytest.raises(api.MSAAPIError, match="terminated"):
        client(tmp_path, FixtureHTTP()).prepare_msa(**setup)


def test_unknown_status_is_pending_not_success(tmp_path, setup):
    first = FixtureHTTP(response("fixture-job"), response("future-status"))
    with pytest.raises(api.PendingMSA, match="unknown"):
        client(tmp_path, first).prepare_msa(**setup)
    assert not list(setup["cache_root"].rglob("manifest.json"))


def test_safe_retry_and_download_restart_reuse_id(tmp_path, setup):
    first = FixtureHTTP(response("fixture-job"), response(b"", 503), response("completed"),
                        response({"out": [["actual.a3m", "1 KB"]]}), TimeoutError(), TimeoutError(), TimeoutError())
    with pytest.raises(api.MSAAPIError):
        client(tmp_path, first).prepare_msa(**setup)
    second = FixtureHTTP(response({"out": [["actual.a3m", "1 KB"]]}), response(a3m()))
    result = client(tmp_path, second).prepare_msa(**setup)
    assert result["artifacts"]
    assert all(method == "GET" for method, _, _ in second.calls)
    assert sum(method == "POST" for method, _, _ in first.calls) == 1


def test_retry_after_not_truncated_into_early_retry(tmp_path, setup):
    first = FixtureHTTP(response("fixture-job"), response(b"", 429, "600"))
    with pytest.raises(api.PendingMSA, match="Retry-After") as pending:
        client(tmp_path, first).prepare_msa(**setup)
    assert pending.value.operation["retry_after_seconds"] == 600
    assert pending.value.operation["tickets"]["unpaired"]["remote_id"] == "fixture-job"
    assert len(first.calls) == 2


@pytest.mark.parametrize("listing", [[], [["x.a3m", "1"], ["y.a3m", "2"]],
    [["../x.a3m", "1"]], [["/x.a3m", "1"]], [["x\\y.a3m", "1"]],
    [["archive.tar.gz", "1"]], [{"filename": "x.a3m"}], [["x.a3m"]]])
def test_neurosnap_output_discovery_rejects_unknown_layout(tmp_path, setup, listing):
    transport = FixtureHTTP(response("fixture-job"), response("completed"), response({"out": listing}))
    with pytest.raises(api.MSAAPIError):
        client(tmp_path, transport).prepare_msa(**setup)
    assert len(transport.calls) == 3


@pytest.mark.parametrize("data", [a3m(SEQ2), b">q\n" + SEQ.encode() + b"\n>bad\nAAA\n", b"not a3m",
    b">q\n" + SEQ.encode() + b"\n>empty\n", b">q\n" + SEQ.encode() + b"\n>bad\n" + b"!" * 20])
def test_malformed_or_query_mismatched_a3m(tmp_path, setup, data):
    responses = ns_success()
    responses[-1] = response(data)
    with pytest.raises(api.MSAAPIError):
        client(tmp_path, FixtureHTTP(*responses)).prepare_msa(**setup)


@pytest.mark.parametrize("files", [{"../evil": b"x"}, {"uniref.a3m": a3m(identifier="102")},
    {"uniref.a3m": a3m(SEQ2)}, {"uniref.a3m": a3m() + b"\x00" + a3m()}, {"other": b"x"}])
def test_colabfold_archive_safety_and_query_binding(tmp_path, setup, files):
    transport = FixtureHTTP(response({"id": "ticket"}), response({"status": "COMPLETE"}), response(archive(files)))
    with pytest.raises(api.MSAAPIError):
        client(tmp_path, transport).prepare_msa(**cf_args(setup, use_env=False))
    assert not (tmp_path / "evil").exists()


def test_symlink_archive_member_rejected(tmp_path, setup):
    data = io.BytesIO()
    with tarfile.open(fileobj=data, mode="w:gz") as tar:
        info = tarfile.TarInfo("uniref.a3m")
        info.type = tarfile.SYMTYPE
        info.linkname = "/etc/passwd"
        tar.addfile(info)
    transport = FixtureHTTP(response({"id": "ticket"}), response({"status": "COMPLETE"}), response(data.getvalue()))
    with pytest.raises(api.MSAAPIError, match="unsafe"):
        client(tmp_path, transport).prepare_msa(**cf_args(setup, use_env=False))


def test_bounded_response(tmp_path, setup):
    transport = FixtureHTTP(response("fixture-job"), response(b"x" * 500))
    with pytest.raises(api.MSAAPIError, match="size limit"):
        client(tmp_path, transport, max_bytes=100).prepare_msa(**setup)


@pytest.mark.parametrize("mode", ["public", "symlink", "missing"])
def test_protected_credential_preflight(tmp_path, setup, mode):
    path = setup["credential_file"]
    if mode == "public":
        path.chmod(0o644)
    elif mode == "symlink":
        alias = tmp_path / "alias"
        alias.symlink_to(path)
        setup["credential_file"] = alias
    else:
        path.unlink()
    transport = FixtureHTTP()
    with pytest.raises(api.MSAAPIError):
        client(tmp_path, transport).prepare_msa(**setup)
    assert not transport.calls
    assert not list(setup["cache_root"].rglob("state.json"))


def test_symlink_cached_artifact_not_followed(tmp_path, setup):
    c = client(tmp_path, FixtureHTTP(*ns_success()))
    result = c.prepare_msa(**setup)
    path = Path(result["artifacts"][0]["path"])
    path.unlink()
    path.symlink_to(setup["credential_file"])
    with pytest.raises(api.MSAAPIError, match="unsafe"):
        c.prepare_msa(**setup)


def test_process_lock_serializes_all_cache_roots(tmp_path):
    c = client(tmp_path, FixtureHTTP())
    with c._authority("colabfold_api"):
        pid = os.fork()
        if pid == 0:
            try:
                with c._authority("colabfold_api"):
                    os._exit(3)
            except api.PendingMSA:
                os._exit(0)
            except BaseException:
                os._exit(4)
        _, status = os.waitpid(pid, 0)
        assert os.waitstatus_to_exitcode(status) == 0


def test_paired_poll_restart_does_not_resubmit_unpaired(tmp_path, setup):
    args = {**cf_args(setup, pairing_mode="unpaired_paired"), "sequences": [SEQ, SEQ2]}
    first = FixtureHTTP(*cf_success([SEQ, SEQ2]), response({"id": "pair-ticket"}), response({"status": "RUNNING"}))
    with pytest.raises(api.PendingMSA):
        client(tmp_path, first, max_polls=1).prepare_msa(**args)
    second = FixtureHTTP(response({"status": "COMPLETE"}),
                         response(archive(sequences=[SEQ, SEQ2], role="paired")))
    assert len(client(tmp_path, second).prepare_msa(**args)["artifacts"]) == 4
    assert all(method == "GET" for method, _, _ in second.calls)
    assert not any('/result/download/fixture-ticket' in url for _, url, _ in second.calls)


def test_cancel_after_partial_multichain_submission(tmp_path, setup):
    args = {**setup, "sequences": [SEQ, SEQ2, SEQ2, SEQ[::-1]]}
    first = FixtureHTTP(*ns_success(), response("running-job"), response("running"))
    with pytest.raises(api.PendingMSA):
        client(tmp_path, first, max_polls=1).prepare_msa(**args)
    entries = set((setup["cache_root"] / setup["provider"]).iterdir())
    assert len(entries) == 2
    cancel = FixtureHTTP(response(b""))
    for _ in range(2):
        result = client(tmp_path, cancel).cancel(**args)
        assert result["chains"] == [
            {"status": "complete", "remote_id": "fixture-job"},
            {"status": "cancel_requested", "remote_id": "running-job"},
            {"status": "cancel_requested", "remote_id": "running-job"},
            {"status": "not_submitted"},
        ]
    assert [(m, u) for m, u, _ in cancel.calls] == [
        ("POST", api.SERVICES["neurosnap_api"] + "/job/cancel/running-job")]
    assert set((setup["cache_root"] / setup["provider"]).iterdir()) == entries


def test_cancel_explicit_once_then_terminal_reconciliation(tmp_path, setup):
    first = FixtureHTTP(response("fixture-job"), response("running"))
    with pytest.raises(api.PendingMSA):
        client(tmp_path, first, max_polls=1).prepare_msa(**setup)
    cancel = FixtureHTTP(response(b""))
    c = client(tmp_path, cancel)
    assert c.cancel(**setup)["status"] == "cancel_requested"
    assert c.cancel(**setup)["status"] == "cancel_requested"
    assert len(cancel.calls) == 1 and cancel.calls[0][1].endswith("/job/cancel/fixture-job")
    with pytest.raises(api.MSAAPIError, match="terminated"):
        client(tmp_path, FixtureHTTP(response("cancelled"))).prepare_msa(**setup)


def test_cancel_ambiguity_not_retried_and_colabfold_no_endpoint(tmp_path, setup):
    with pytest.raises(api.PendingMSA):
        client(tmp_path, FixtureHTTP(response("fixture-job"), response("running")), max_polls=1).prepare_msa(**setup)
    c = client(tmp_path, FixtureHTTP(TimeoutError()))
    with pytest.raises(api.MSAAPIError):
        c.cancel(**setup)
    assert c.cancel(**setup)["status"] == "cancel_ambiguous"
    with pytest.raises(api.MSAAPIError, match="not documented"):
        c.cancel(**cf_args(setup))


def test_actual_requests_transport_disables_redirects_netrc_and_proxy(monkeypatch):
    import requests
    calls = []

    class Response:
        status_code = 302
        headers = {"Location": "https://attacker.invalid/key-sink"}
        def __enter__(self): return self
        def __exit__(self, *args): pass
        def iter_content(self, size): yield b"do not forward"

    class Session:
        trust_env = True
        def __enter__(self): return self
        def __exit__(self, *args): pass
        def request(self, method, url, **kwargs):
            assert self.trust_env is False
            calls.append((method, url, kwargs))
            return Response()

    monkeypatch.setattr(requests, "Session", Session)
    result = api.RequestsTransport().request("GET", api.SERVICES["neurosnap_api"] + "/job/status/fixture",
                                           headers={"X-API-KEY": FIXTURE_KEY})
    assert result.status == 302
    assert len(calls) == 1
    assert calls[0][2]["allow_redirects"] is False
    assert calls[0][2]["stream"] is True
    assert calls[0][2]["timeout"] == (6.1, 30)


@pytest.mark.parametrize("field", ["provider", "effective_settings", "tickets"])
def test_provenance_corruption_is_blocked(tmp_path, setup, field):
    c = client(tmp_path, FixtureHTTP(*ns_success()))
    result = c.prepare_msa(**setup)
    path = Path(result["artifacts"][0]["path"]).parent / "manifest.json"
    manifest = json.loads(path.read_text())
    manifest["provenance"][field] = {}
    path.write_text(json.dumps(manifest))
    with pytest.raises(api.MSAAPIError, match="provenance"):
        c.prepare_msa(**setup)


def test_interrupted_after_id_durable_resumes_polling(tmp_path, setup):
    first = FixtureHTTP(response("fixture-job"), KeyboardInterrupt())
    with pytest.raises(KeyboardInterrupt):
        client(tmp_path, first).prepare_msa(**setup)
    second = FixtureHTTP(*ns_success()[1:])
    assert client(tmp_path, second).prepare_msa(**setup)["artifacts"]
    assert all(method == "GET" for method, _, _ in second.calls)


def test_id_persistence_failure_cannot_cause_duplicate_post(tmp_path, setup, monkeypatch):
    original = api._atomic

    def fail_id_write(path, data):
        if path.name == "state.json" and b'"remote_id"' in data:
            raise OSError("fixture disk failure")
        return original(path, data)

    monkeypatch.setattr(api, "_atomic", fail_id_write)
    transport = FixtureHTTP(response("fixture-job"))
    with pytest.raises(OSError):
        client(tmp_path, transport).prepare_msa(**setup)
    monkeypatch.setattr(api, "_atomic", original)
    with pytest.raises(api.ReconciliationRequired, match="no durable remote ID"):
        client(tmp_path, FixtureHTTP()).prepare_msa(**setup)
    assert len(transport.calls) == 1


def test_credential_echo_is_rejected_not_persisted(tmp_path, setup):
    responses = ns_success()
    responses[-1] = response(a3m(identifier=FIXTURE_KEY))
    with pytest.raises(api.MSAAPIError, match="credential material"):
        client(tmp_path, FixtureHTTP(*responses)).prepare_msa(**setup)
    for path in setup["cache_root"].rglob("*"):
        if path.is_file():
            assert FIXTURE_KEY.encode() not in path.read_bytes()


def test_fifo_credential_fails_without_blocking(tmp_path, setup):
    setup["credential_file"].unlink()
    os.mkfifo(setup["credential_file"], 0o600)
    with pytest.raises(api.MSAAPIError, match="private"):
        client(tmp_path, FixtureHTTP()).prepare_msa(**setup)


def test_symlink_cache_ancestor_creates_nothing_outside_root(tmp_path, setup):
    target = tmp_path / "target"
    target.mkdir()
    alias = tmp_path / "alias"
    alias.symlink_to(target)
    with pytest.raises(api.MSAAPIError, match="symlink"):
        client(tmp_path, FixtureHTTP()).prepare_msa(**{**setup, "cache_root": alias / "must-not-create"})
    assert not (target / "must-not-create").exists()


def test_paired_rows_must_correspond(tmp_path, setup):
    unequal = a3m() + b"\x00" + a3m(SEQ2, "102") + f">extra\n{SEQ2}\n".encode() + b"\x00"
    transport = FixtureHTTP(response({"id": "pair-ticket"}), response({"status": "COMPLETE"}),
                            response(archive({"pair.a3m": unequal})))
    with pytest.raises(api.MSAAPIError, match="row counts"):
        client(tmp_path, transport).prepare_msa(**{**cf_args(setup, pairing_mode="paired"),
                                                   "sequences": [SEQ, SEQ2]})


def test_public_cache_only_contract(tmp_path, setup, monkeypatch):
    monkeypatch.setenv("BMS_MSA_API_STATE_ROOT", str(tmp_path / "public-authority"))
    with pytest.raises(api.MSAAPIError, match="no verified"):
        api.prepare_msa(**setup, cache_only=True)


def test_neurosnap_independent_chains_share_cache_and_preserve_identity(tmp_path, setup):
    second = [response("fixture-second"), response("completed"),
              response({"out": [["native.a3m", "1 KB"]]}), response(a3m(SEQ2, "query"))]
    transport = FixtureHTTP(*ns_success(), *second)
    c = client(tmp_path, transport)
    args = {**setup, "sequences": [SEQ, SEQ2, SEQ]}
    result = c.prepare_msa(**args)
    assert [a['chain_index'] for a in result['artifacts']] == [0, 1, 2]
    assert result['artifacts'][0]['sha256'] == result['artifacts'][2]['sha256']
    assert len([call for call in transport.calls if call[0] == 'POST']) == 2
    replay = c.prepare_msa(**{**args, 'cache_only': True, 'credential_file': None})
    assert replay['cache_hit'] is True
    assert replay['artifacts'] == result['artifacts']
    assert len([call for call in transport.calls if call[0] == 'POST']) == 2


def test_colabfold_short_sequence_does_not_inherit_neurosnap_minimum(tmp_path, setup):
    seq = 'ACDEFGHIK'
    transport = FixtureHTTP(*cf_success([seq]))
    result = client(tmp_path, transport).prepare_msa(**{**cf_args(setup), 'sequences': [seq]})
    assert result['artifacts']
    with pytest.raises(api.MSAAPIError, match='20-25000'):
        api.effective_settings('neurosnap_api', {}, [seq])


def test_native_mmseqs_tab_separated_hit_headers_are_preserved():
    # Synthetic fixture shaped after the actual live MMseqs hit metadata header.
    data = f'>101\n{SEQ}\n>fixture_hit\t115\t0.894\t3.629E-27\t0\t19\n{SEQ}\n'.encode()
    assert api.validate_a3m(data, SEQ) == 2
    with pytest.raises(api.MSAAPIError, match='header'):
        api.validate_a3m(data.replace(b'fixture_hit', b'bad\x01header'), SEQ)


def test_cached_input_is_available_while_another_submission_owns_lock(tmp_path, setup):
    c = client(tmp_path, FixtureHTTP(*ns_success()))
    first = c.prepare_msa(**setup)
    with c._authority('neurosnap_api'):
        cached = c.prepare_msa(**{**setup, 'cache_only': True, 'credential_file': None})
    assert cached['cache_hit'] is True
    assert cached['artifacts'] == first['artifacts']


SIGNED_FIXTURE_URL = 'https://ns-job-files.' + 'a' * 32 + '.r2.cloudflarestorage.com/fixture-job/out/native.a3m?X-Amz-Signature=fixture'


def test_neurosnap_signed_download_strips_key_and_caches(tmp_path, setup):
    replies = ns_success('native.a3m')[:-1]
    transport = FixtureHTTP(*replies, api.HTTPResponse(307, b'', location=SIGNED_FIXTURE_URL), response(a3m(identifier='query')))
    c = client(tmp_path, transport)
    result = c.prepare_msa(**setup)
    signed = transport.calls[-1]
    assert signed[1] == SIGNED_FIXTURE_URL
    assert signed[2]['headers'] == {}
    assert transport.calls[-2][2]['headers']['X-API-KEY'] == FIXTURE_KEY
    replay = c.prepare_msa(**{**setup, 'cache_only': True, 'credential_file': None})
    assert replay['artifacts'] == result['artifacts'] and replay['cache_hit']
    assert len(transport.calls) == 5
    for path in setup['cache_root'].rglob('*.json'):
        assert 'X-Amz-Signature' not in path.read_text()
        assert FIXTURE_KEY not in path.read_text()
    assert 'X-Amz-Signature' not in repr(api.HTTPResponse(307, b'', location=SIGNED_FIXTURE_URL))


@pytest.mark.parametrize('location', [
    'http://localhost/file', 'https://localhost/file',
    SIGNED_FIXTURE_URL.replace('.com/', '.com.attacker.invalid/'),
    SIGNED_FIXTURE_URL.replace('fixture-job/out/', 'another-job/out/'),
    SIGNED_FIXTURE_URL.replace('https://', 'https://username@'),
    SIGNED_FIXTURE_URL.replace('.com/', '.com:444/'),
    SIGNED_FIXTURE_URL + '#fragment',
    SIGNED_FIXTURE_URL + '&key=' + FIXTURE_KEY,
])
def test_neurosnap_unsafe_signed_redirect_never_followed(tmp_path, location):
    transport = FixtureHTTP(api.HTTPResponse(307, b'', location=location))
    with pytest.raises(api.MSAAPIError, match='unsafe provider file redirect'):
        client(tmp_path, transport)._http('neurosnap_api', '/job/file/fixture-job/out/native.a3m', {'X-API-KEY': FIXTURE_KEY})
    assert len(transport.calls) == 1


def test_colabfold_unqualified_client_denied_before_ticket(tmp_path, setup):
    transport = FixtureHTTP()
    raw = api.MSAClient(config=api.ClientConfig(controller_root=tmp_path / 'authority'), transport=transport)
    with pytest.raises(RuntimeError, match='controller-only'):
        raw.prepare_msa(**cf_args(setup))
    assert not transport.calls
    assert not list(setup['cache_root'].rglob('state.json'))
    assert not (tmp_path / 'authority').exists()


def test_colabfold_verified_replay_needs_no_authority(tmp_path, setup, monkeypatch):
    args = cf_args(setup)
    first = client(tmp_path, FixtureHTTP(*cf_success())).prepare_msa(**args)
    raw = api.MSAClient(transport=FixtureHTTP())
    monkeypatch.setattr(raw, '_authority', lambda *a: pytest.fail('submission authority'))
    monkeypatch.setattr(api, '_credential', lambda *a: pytest.fail('credential access'))
    for cache_only in (False, True):
        replay = raw.prepare_msa(**{**args, 'credential_file': tmp_path / 'absent'}, cache_only=cache_only)
        assert replay['cache_hit'] and replay['artifacts'] == first['artifacts']
    Path(first['artifacts'][0]['path']).write_bytes(b'corrupt')
    with pytest.raises(api.MSAAPIError, match='hash'):
        raw.prepare_msa(**args, cache_only=True)


def test_colabfold_controller_restart_same_ticket(tmp_path, setup):
    args = cf_args(setup)
    first = FixtureHTTP(response({'id': 'durable-ticket'}), response({'status': 'RUNNING'}))
    with pytest.raises(api.PendingMSA) as pending:
        client(tmp_path, first, max_polls=1).prepare_msa(**args)
    assert pending.value.operation['tickets'] == {'unpaired': {'phase': 'polling', 'remote_id': 'durable-ticket'}}
    active = tmp_path / 'qualified-controller' / 'active.json'
    assert json.loads(active.read_text())['status'] == 'pending'
    with pytest.raises(api.ReconciliationRequired):
        client(tmp_path, FixtureHTTP()).prepare_msa(**cf_args(setup, use_env=False))
    resumed = FixtureHTTP(response({'status': 'COMPLETE'}), response(archive()))
    result = client(tmp_path, resumed).prepare_msa(**args)
    assert result['artifacts'] and not active.exists()
    assert all(method == 'GET' and 'durable-ticket' in url for method, url, _ in resumed.calls)
    assert sum(method == 'POST' for method, _, _ in first.calls) == 1


def test_colabfold_controller_ambiguous_post_never_resubmits(tmp_path, setup):
    first = FixtureHTTP(TimeoutError('private response'))
    args = cf_args(setup)
    with pytest.raises(api.ReconciliationRequired, match='never automatically resubmit'):
        client(tmp_path, first).prepare_msa(**args)
    retry = FixtureHTTP()
    with pytest.raises(api.ReconciliationRequired, match='no durable remote ID'):
        client(tmp_path, retry).prepare_msa(**args)
    assert len(first.calls) == 1 and not retry.calls
    state = json.loads((tmp_path / 'qualified-controller' / 'active.json').read_text())
    assert state['status'] == 'blocked_reconciliation'
    assert 'private response' not in json.dumps(state)


def test_colabfold_controller_download_interruption_reuses_completed_ticket(tmp_path, setup):
    first = FixtureHTTP(response({'id': 'durable-ticket'}), response({'status': 'COMPLETE'}), KeyboardInterrupt())
    args = cf_args(setup)
    with pytest.raises(KeyboardInterrupt):
        client(tmp_path, first).prepare_msa(**args)
    resumed = FixtureHTTP(response(archive()))
    result = client(tmp_path, resumed).prepare_msa(**args)
    assert result['artifacts']
    assert [(method, url) for method, url, _ in resumed.calls] == [
        ('GET', 'https://api.colabfold.com/result/download/durable-ticket')]
    assert len([call for call in first.calls if call[0] == 'POST']) == 1


def test_colabfold_controller_poll_interruption_reuses_durable_ticket(tmp_path, setup):
    first = FixtureHTTP(response({'id': 'durable-ticket'}), KeyboardInterrupt())
    args = cf_args(setup)
    with pytest.raises(KeyboardInterrupt):
        client(tmp_path, first).prepare_msa(**args)
    resumed = FixtureHTTP(response({'status': 'COMPLETE'}), response(archive()))
    assert client(tmp_path, resumed).prepare_msa(**args)['artifacts']
    assert all(method == 'GET' and 'durable-ticket' in url for method, url, _ in resumed.calls)
    assert len([call for call in first.calls if call[0] == 'POST']) == 1


def test_pending_projection_is_optional_redacted_and_detached():
    assert api.PendingMSA('legacy').operation is None
    state = {'provider': 'colabfold_api', 'request_digest': 'a' * 64,
             'identity': {'sequences': ['PRIVATE']}, 'cache_entry': '/private',
             'headers': {'key': 'PRIVATE'}, 'retry_after_seconds': 600,
             'tickets': {'unpaired': {'phase': 'polling', 'remote_id': 'fixture-id',
                                      'response': 'PRIVATE'}}}
    pending = api.PendingMSA('pending', operation=state)
    state['tickets']['unpaired']['remote_id'] = 'changed'
    assert pending.operation == {'provider': 'colabfold_api', 'request_digest': 'a' * 64,
        'retry_after_seconds': 600,
        'tickets': {'unpaired': {'phase': 'polling', 'remote_id': 'fixture-id'}}}
    assert 'PRIVATE' not in json.dumps(pending.operation)


def test_signed_storage_second_redirect_is_not_followed(tmp_path):
    transport = FixtureHTTP(api.HTTPResponse(307, b'', location=SIGNED_FIXTURE_URL), api.HTTPResponse(307, b'', location=SIGNED_FIXTURE_URL))
    with pytest.raises(api.MSAAPIError, match='HTTP 307'):
        client(tmp_path, transport)._http('neurosnap_api', '/job/file/fixture-job/out/native.a3m', {'X-API-KEY': FIXTURE_KEY})
    assert len(transport.calls) == 2

@pytest.mark.parametrize("existing_root", [False, True])
def test_cache_only_miss_creates_no_storage(tmp_path, setup, existing_root):
    cache = setup['cache_root']
    if existing_root:
        cache.mkdir(mode=0o700)
    before = set(tmp_path.rglob('*'))
    transport = FixtureHTTP()
    with pytest.raises(api.MSACacheMiss):
        client(tmp_path, transport).prepare_msa(**setup, cache_only=True)
    assert set(tmp_path.rglob('*')) == before
    assert not transport.calls


def test_readonly_cache_corruption_is_not_a_miss(tmp_path, setup):
    c = client(tmp_path, FixtureHTTP(*ns_success()))
    result = c.prepare_msa(**setup)
    Path(result['artifacts'][0]['path']).write_bytes(b'corrupt')
    with pytest.raises(api.MSAAPIError) as caught:
        c.prepare_msa(**{**setup, 'credential_file': None}, cache_only=True)
    assert not isinstance(caught.value, api.MSACacheMiss)

@pytest.mark.parametrize('corruption', ['changed_native', 'missing_checkpoint'])
def test_partial_role_corruption_never_downloads_or_resubmits(tmp_path, setup, corruption):
    args = {**cf_args(setup, pairing_mode='unpaired_paired'), 'sequences': [SEQ, SEQ2]}
    first = FixtureHTTP(*cf_success([SEQ, SEQ2]), response({'id': 'pair-ticket'}), response({'status': 'RUNNING'}))
    with pytest.raises(api.PendingMSA):
        client(tmp_path, first, max_polls=1).prepare_msa(**args)
    state_path = next((args['cache_root']/'colabfold_api').glob('*/state.json'))
    if corruption == 'changed_native':
        (state_path.parent/'native-unpaired.tar.gz').write_bytes(b'changed')
    else:
        state = json.loads(state_path.read_text())
        del state['tickets']['unpaired']['output']
        state_path.write_text(json.dumps(state))
    transport = FixtureHTTP()
    with pytest.raises(api.MSAAPIError, match='checkpoint|durable digest'):
        client(tmp_path, transport).prepare_msa(**args)
    assert transport.calls == []


def test_local_stop_records_submitted_id_without_poll_or_resubmit(tmp_path, setup):
    import threading
    stop = threading.Event()
    class StopAfterPost(FixtureHTTP):
        def request(self, method, url, **kw):
            result = super().request(method, url, **kw)
            if method == 'POST':
                stop.set()
            return result
    first = StopAfterPost(response('fixture-job'))
    with api.preparation_stop_scope(stop), pytest.raises(api.MSAPreparationInterrupted) as error:
        client(tmp_path, first).prepare_msa(**setup)
    assert [method for method, _, _ in first.calls] == ['POST']
    assert error.value.operation['tickets']['unpaired']['remote_id'] == 'fixture-job'
    second = FixtureHTTP(*ns_success()[1:])
    assert client(tmp_path, second).prepare_msa(**setup)['artifacts']
    assert all(method == 'GET' for method, _, _ in second.calls)


def test_neurosnap_max_concurrent_env_default_and_min_clamp(monkeypatch):
    monkeypatch.delenv("BMS_NEUROSNAP_MAX_CONCURRENT", raising=False)
    assert api.neurosnap_max_concurrent() == 2
    monkeypatch.setenv("BMS_NEUROSNAP_MAX_CONCURRENT", "4")
    assert api.neurosnap_max_concurrent() == 4
    monkeypatch.setenv("BMS_NEUROSNAP_MAX_CONCURRENT", "0")
    assert api.neurosnap_max_concurrent() == 1
    monkeypatch.setenv("BMS_NEUROSNAP_MAX_CONCURRENT", "-3")
    assert api.neurosnap_max_concurrent() == 1
    monkeypatch.setenv("BMS_NEUROSNAP_MAX_CONCURRENT", "not-an-int")
    assert api.neurosnap_max_concurrent() == 2


def test_neurosnap_parallel_digests_overlap_up_to_cap_and_block_beyond_cap(tmp_path, setup):
    import threading

    barrier = threading.Barrier(2, timeout=5.0)
    release = threading.Event()
    in_flight = 0
    max_in_flight = 0
    lock = threading.Lock()
    seq_a = "ACDEFGHIKLMNPQRSTVWYA"
    seq_b = "CDEFGHIKLMNPQRSTVWYAC"
    seq_c = "DEFGHIKLMNPQRSTVWYACD"
    a3ms = {
        "job-a": f">query\n{seq_a}\n".encode(),
        "job-b": f">query\n{seq_b}\n".encode(),
        "job-c": f">query\n{seq_c}\n".encode(),
    }

    class ConcurrentNeurosnapTransport:
        def __init__(self, job_id, sync_barrier):
            self.job_id = job_id
            self.sync_barrier = sync_barrier
            self.calls = []

        def request(self, method, url, **kwargs):
            nonlocal in_flight, max_in_flight
            self.calls.append((method, url))
            if method == "POST" and "/job/submit/" in url:
                return response(self.job_id)
            if "/job/status/" in url:
                if self.sync_barrier is not None:
                    with lock:
                        in_flight += 1
                        max_in_flight = max(max_in_flight, in_flight)
                    try:
                        self.sync_barrier.wait()
                        assert release.wait(timeout=5.0)
                    finally:
                        with lock:
                            in_flight -= 1
                return response("completed")
            if "/job/data/" in url:
                return response({"out": [["msa.a3m", "10"]]})
            if "/job/file/" in url:
                return response(a3ms[self.job_id])
            raise AssertionError(f"unexpected {method} {url}")

    results = {}
    errors = []
    both_at_status = threading.Event()

    class SignalingBarrier:
        def wait(self):
            idx = barrier.wait()
            if idx == 0:
                both_at_status.set()

    sig = SignalingBarrier()

    def run_worker(key, seq, job_id):
        try:
            t = ConcurrentNeurosnapTransport(job_id, sig)
            results[key] = client(tmp_path, t, neurosnap_max_concurrent=2).prepare_msa(**{**setup, "sequences": [seq]})
        except Exception as exc:
            errors.append((key, exc))

    t1 = threading.Thread(target=run_worker, args=("a", seq_a, "job-a"))
    t2 = threading.Thread(target=run_worker, args=("b", seq_b, "job-b"))
    t1.start()
    t2.start()
    assert both_at_status.wait(timeout=5.0), f"Two Neurosnap workers did not overlap concurrently; errors={errors}"

    # While 2 of 2 slots are live-locked, a 3rd distinct digest gets PendingMSA with zero HTTP calls.
    third_transport = FixtureHTTP()
    with pytest.raises(api.PendingMSA, match="concurrency limit reached") as exc_info:
        client(tmp_path, third_transport, neurosnap_max_concurrent=2).prepare_msa(**{**setup, "sequences": [seq_c]})
    assert not third_transport.calls
    assert (exc_info.value.operation or {}).get("retry_after_seconds") == 3

    # Same digest while live-locked gets PendingMSA without duplicate POST.
    dup_transport = FixtureHTTP()
    with pytest.raises(api.PendingMSA, match="serialized"):
        client(tmp_path, dup_transport, neurosnap_max_concurrent=2).prepare_msa(**{**setup, "sequences": [seq_a]})
    assert not dup_transport.calls

    release.set()
    t1.join(timeout=5.0)
    t2.join(timeout=5.0)
    assert not errors, f"Worker errors: {errors}"
    assert max_in_flight == 2
    assert set(results) == {"a", "b"}

    # After slots drain, seq_c runs cleanly and seq_a hits cache.
    t3 = ConcurrentNeurosnapTransport("job-c", None)
    res_c = client(tmp_path, t3, neurosnap_max_concurrent=2).prepare_msa(**{**setup, "sequences": [seq_c]})
    assert not res_c["cache_hit"]
    res_a_cached = client(tmp_path, FixtureHTTP(), neurosnap_max_concurrent=2).prepare_msa(**{**setup, "sequences": [seq_a]})
    assert res_a_cached["cache_hit"]


def test_colabfold_stays_strictly_single_slot_with_high_neurosnap_cap(tmp_path, monkeypatch):
    monkeypatch.setenv("BMS_NEUROSNAP_MAX_CONCURRENT", "6")
    cache_root = tmp_path / "cache"
    first = FixtureHTTP(response({"id": "cf-1"}), response({"status": "RUNNING"}))
    with pytest.raises(api.PendingMSA):
        client(tmp_path, first, max_polls=1).prepare_msa(
            sequences=[SEQ], provider="colabfold_api", settings={}, cache_root=cache_root
        )
    second = FixtureHTTP()
    with pytest.raises(api.ReconciliationRequired, match="reconcil|another provider operation"):
        client(tmp_path, second).prepare_msa(
            sequences=[SEQ2], provider="colabfold_api", settings={}, cache_root=cache_root
        )
    assert not second.calls


def test_neurosnap_get_429_retry_after_honored_under_multislot(tmp_path, setup):
    sleeps = []
    transport = FixtureHTTP(
        response("ns-rl-job"),
        response("", 429, retry_after="12"),
        response("completed"),
        response({"out": [["msa.a3m", "10"]]}),
        response(f">query\n{SEQ}\n".encode()),
    )
    cfg = api.ClientConfig(controller_root=tmp_path / "authority", poll_seconds=1, max_polls=3, safe_attempts=3, neurosnap_max_concurrent=6)
    c = api.MSAClient(config=cfg, transport=transport, sleep=sleeps.append)
    result = c.prepare_msa(**setup)
    assert not result["cache_hit"]
    assert sleeps == [12.0]


def test_neurosnap_http_400_max_active_jobs_rolls_back_and_raises_pending_msa(tmp_path, setup):
    limit_body = (
        b"You've already reached the maximum number of active jobs that you are allowed to run at once. "
        b"Please wait for some of your jobs to finish running before submitting a new job."
    )
    first = FixtureHTTP(response(limit_body, 400))
    c = client(tmp_path, first)
    with pytest.raises(api.PendingMSA, match="neurosnap active job limit reached") as exc_info:
        c.prepare_msa(**setup)
    assert (exc_info.value.operation or {}).get("retry_after_seconds") == 5
    assert (exc_info.value.operation or {}).get("provider") == "neurosnap_api"

    # Pre-submit state.json and active.json binding must be cleanly rolled back (no poisoning).
    _, digest = c._identity(setup["sequences"], setup["provider"], setup["settings"])
    entry = setup["cache_root"] / "neurosnap_api" / digest
    assert not (entry / "state.json").exists()
    active_path = tmp_path / "authority" / "neurosnap_api-active.json"
    assert api.load_active_bindings(active_path) == {}

    # Subsequent retry submits cleanly and succeeds without ReconciliationRequired.
    retry = FixtureHTTP(*ns_success())
    result = client(tmp_path, retry).prepare_msa(**setup)
    assert not result["cache_hit"]
    assert retry.calls[0][0] == "POST"

    # Unrelated HTTP 400 errors MUST still fail closed with ReconciliationRequired.
    other_setup = {**setup, "sequences": [SEQ2]}
    other_400 = FixtureHTTP(response(b"Invalid query sequence format", 400))
    with pytest.raises(api.ReconciliationRequired, match="never automatically resubmit"):
        client(tmp_path, other_400).prepare_msa(**other_setup)
    _, digest2 = c._identity(other_setup["sequences"], other_setup["provider"], other_setup["settings"])
    assert (setup["cache_root"] / "neurosnap_api" / digest2 / "state.json").exists()


def test_import_local_paired_a3m_entries_roundtrip_and_tamper_detection(tmp_path: Path):
    seq_a = "MKTAYIAKQRQISFVKSHFSRQLEERLGLIEVQAPILSRVGDGTQDNLSGAEKAVQVKVKALPDAQFEVVHSLAKWKRQQIAAALEHHHHHH"
    seq_b = "MSVGELYSQCTRVWIPDPDEVWRSAELTKDYKEGDKSLQLRLEDETILEYPIDVQRNQLPFLRNPDILVGENDLTALSYLHEPAVLHNLKVR"
    a3m_a = f">101\n{seq_a}\n>UniRef100_A1\n{seq_a}\n"
    a3m_b = f">102\n{seq_b}\n>UniRef100_B1\n{seq_b}\n"

    res = api.import_local_paired_a3m_entries(
        entries=[
            {
                "sequences": [seq_a, seq_b],
                "a3m_texts": [a3m_a, a3m_b],
                "source_name": "test_pair_1",
            }
        ],
        provider="colabfold_api",
        settings={"use_env": True, "use_filter": True, "use_templates": False, "pairing_mode": "paired", "pairing_strategy": "greedy"},
        cache_root=tmp_path,
    )
    assert res == {"imported": 1, "already_cached": 0, "errors": []}

    # Idempotent re-import hits already_cached
    res2 = api.import_local_paired_a3m_entries(
        entries=[{"sequences": [seq_a, seq_b], "a3m_texts": [a3m_a, a3m_b], "source_name": "test_pair_1"}],
        provider="colabfold_api",
        settings={"use_env": True, "use_filter": True, "use_templates": False, "pairing_mode": "paired", "pairing_strategy": "greedy"},
        cache_root=tmp_path,
    )
    assert res2 == {"imported": 0, "already_cached": 1, "errors": []}

    # Canonical prepare_msa(..., cache_only=True) returns cache hit!
    hit = api.prepare_msa(
        sequences=[seq_a, seq_b],
        provider="colabfold_api",
        settings={"use_env": True, "use_filter": True, "use_templates": False, "pairing_mode": "paired", "pairing_strategy": "greedy"},
        cache_root=tmp_path,
        cache_only=True,
    )
    assert hit["cache_hit"] is True
    assert len(hit["artifacts"]) == 2
    assert [a["role"] for a in hit["artifacts"]] == ["paired", "paired"]

    # Row-count mismatch is rejected
    bad = api.import_local_paired_a3m_entries(
        entries=[{"sequences": [seq_a, seq_b], "a3m_texts": [a3m_a, f">102\n{seq_b}\n"], "source_name": "mismatch"}],
        provider="colabfold_api",
        cache_root=tmp_path,
    )
    assert bad["imported"] == 0 and len(bad["errors"]) == 1 and "row count mismatch" in bad["errors"][0]

    # Tampered chain-1-paired.a3m fails replay
    entry_dir = Path(hit["artifacts"][1]["path"]).parent
    (entry_dir / "chain-1-paired.a3m").write_text(f">102\n{seq_b}\n>UniRef100_TAMPER\n{seq_b}\n")
    with pytest.raises(api.MSAAPIError, match="hash mismatch"):
        api.prepare_msa(
            sequences=[seq_a, seq_b],
            provider="colabfold_api",
            settings={"use_env": True, "use_filter": True, "use_templates": False, "pairing_mode": "paired", "pairing_strategy": "greedy"},
            cache_root=tmp_path,
            cache_only=True,
        )
