import json
from pathlib import Path

import pytest

from services import msa_preparation
from biomodstack_msa_policy import apply_msa_policy

A, B = "MKTAYIAKQR", "GSHMLEDPVA"


def _write(tmp, name, seq, rows=1):
    p = tmp / name
    body = f">101\n{seq}\n" + "".join(f">r{i}\n{seq}\n" for i in range(rows))
    p.write_text(body)
    import hashlib
    return {"path": str(p), "sha256": hashlib.sha256(p.read_bytes()).hexdigest()}


def _payload(*seqs):
    return [{"name": "t", "sequences": [{"proteinChain": {"sequence": s, "count": 1}} for s in seqs]}]


def _fake(tmp, calls):
    def prepare(*, sequences, params):
        calls.append((params.get("msa_provider"), params.get("colabfold_pairing_mode"), list(sequences)))
        paired = params.get("colabfold_pairing_mode") == "paired"
        role = "paired" if paired else "unpaired"
        arts = [{**_write(tmp, f"{len(calls)}-{i}-{role}.a3m", s, rows=3), "chain_index": i, "role": role}
                for i, s in enumerate(sequences)]
        if params.get("colabfold_pairing_mode") == "unpaired_paired":
            arts += [{**_write(tmp, f"{len(calls)}-{i}-p.a3m", s, rows=3), "chain_index": i, "role": "paired"}
                     for i, s in enumerate(sequences)]
        return {"provider": params["msa_provider"], "artifacts": arts, "request_digest": "d" * 64,
                "cache_hit": True, "provenance": {"service": params["msa_provider"]}}
    return prepare


def _run(tmp_path, monkeypatch, payload, settings):
    calls = []
    monkeypatch.setattr(msa_preparation, "prepare_model_msa", _fake(tmp_path, calls))
    src = tmp_path / "in.json"
    src.write_text(json.dumps(payload))
    manifest = msa_preparation.prepare_protenix_inputs(None, src, tmp_path / "out", settings)
    return calls, manifest


NS = dict(protenix_use_msa=True, msa_provider="neurosnap_api", protenix_msa_backend="neurosnap_api")


def test_neurosnap_unpaired_plus_colabfold_paired(tmp_path, monkeypatch):
    calls, manifest = _run(tmp_path, monkeypatch, _payload(A, B), {**NS, "msa_paired_provider": "colabfold_api"})
    assert calls[0][0] == "neurosnap_api"
    assert calls[1] == ("colabfold_api", "paired", [A, B])
    roles = sorted((a["chain_id"], a["role"]) for a in manifest["artifacts"])
    assert roles == [("0:0", "paired"), ("0:0", "unpaired"), ("0:1", "paired"), ("0:1", "unpaired")]


def test_homomer_paired_provider_is_noted_not_requested(tmp_path, monkeypatch):
    payload = [{"name": "t", "sequences": [{"proteinChain": {"sequence": A, "count": 2}}]}]
    calls, manifest = _run(tmp_path, monkeypatch, payload, {**NS, "msa_paired_provider": "colabfold_api"})
    assert [c[0] for c in calls] == ["neurosnap_api"]
    assert {a["role"] for a in manifest["artifacts"]} == {"unpaired"}


def test_colabfold_homomer_pairing_falls_back_to_unpaired(tmp_path, monkeypatch):
    payload = [{"name": "t", "sequences": [{"proteinChain": {"sequence": A, "count": 2}}]}]
    calls, _ = _run(tmp_path, monkeypatch, payload, dict(protenix_use_msa=True, msa_provider="colabfold_api",
                                                         colabfold_pairing_mode="unpaired_paired"))
    assert calls == [("colabfold_api", "unpaired", [A])]


def test_policy_restricts_paired_provider():
    with pytest.raises(ValueError):
        apply_msa_policy("protenix", {"msa_provider": "neurosnap_api", "msa_paired_provider": "neurosnap_api"})
    with pytest.raises(ValueError):
        apply_msa_policy("protenix", {"msa_provider": "colabfold_api", "msa_paired_provider": "colabfold_api"})
    assert apply_msa_policy("protenix", {"msa_provider": "neurosnap_api",
                                         "msa_paired_provider": "colabfold_api"})["msa_paired_provider"] == "colabfold_api"
