from __future__ import annotations

import asyncio
import json
from pathlib import Path
import time
from types import SimpleNamespace

import numpy as np
import pytest

from services.aligned_error_utils import (
    CONFIDENCE_JSON_FORMAT,
    PROTENIX_FULL_JSON_FORMAT,
    AlignedErrorArtifact,
    ResidueRecord,
    load_aligned_error_artifact,
    load_confidence_json_fields,
    load_native_confidence_payload,
    parse_json_numeric_matrix_2d,
)
from services.ipsae import (
    _directed_pair_summary,
    _ptm_func,
    calc_d0,
    calc_d0_array,
    compute_ipsae_interface,
)
from services.remote_execution import telemetry as telemetry_mod


def _make_residues(chains: list[str], coords: np.ndarray, *, duplicate_resnums: bool = False) -> list[ResidueRecord]:
    return [
        ResidueRecord(
            index=i,
            chain_id=chains[i],
            residue_number=((i % 5) + 1) if duplicate_resnums else (i + 1),
            residue_name="DA" if chains[i] == "C" else "ALA",
            ca_coord=tuple(float(x) for x in coords[i]),
            cb_coord=tuple(float(x) for x in coords[i]),
            chain_type="nucleic_acid" if chains[i] == "C" else "protein",
            insertion_code="A" if i == 0 else "",
            selected_model=1,
            selected_altloc="",
            auth_asym_id=chains[i],
            auth_seq_id=i + 1,
            label_asym_id=chains[i],
            label_seq_id=i + 1,
            source_entity_id=chains[i],
            entity_instance_id=f"inst:{chains[i]}",
        )
        for i in range(len(chains))
    ]


def _reference_directed_summary(artifact: AlignedErrorArtifact, chain_1: str, chain_2: str, pae_cutoff: float = 10.0, dist_cutoff: float = 10.0) -> dict:
    residues = artifact.residues
    strict = artifact.contract_revision == 1
    pm = artifact.matrix
    if artifact.row_positions is not None and artifact.column_positions is not None:
        pm = pm[np.ix_(np.argsort(artifact.row_positions), np.argsort(artifact.column_positions))]
    ch = np.asarray([r.chain_id for r in residues], dtype=object)
    co = np.asarray([r.cb_coord for r in residues], dtype=float)
    dists = np.sqrt(((co[:, None, :] - co[None, :, :]) ** 2).sum(axis=2))
    m1 = ch == chain_1
    m2 = ch == chain_2
    ct = {r.chain_id: r.chain_type for r in residues}
    pt = "nucleic_acid" if ct.get(chain_1) == "nucleic_acid" or ct.get(chain_2) == "nucleic_acid" else "protein"
    n0chn = int(m1.sum() + m2.sum())
    d0chn = calc_d0(n0chn, pt)
    ptm_chn = _ptm_func(pm, d0chn)
    vp = np.outer(m1, m2) & (pm < pae_cutoff)
    sz = len(residues)
    iptm_r = np.zeros(sz)
    chn_r = np.zeros(sz)
    dom_r = np.zeros(sz)
    res_r = np.zeros(sz)
    vc = 0
    dvc = 0
    u1: set[int] = set()
    u2: set[int] = set()
    du1: set[int] = set()
    du2: set[int] = set()
    for i, r in enumerate(residues):
        if r.chain_id != chain_1:
            continue
        v = vp[i]
        iptm_r[i] = float(ptm_chn[i, m2].mean()) if np.any(m2) else 0.0
        chn_r[i] = float(ptm_chn[i, v].mean()) if np.any(v) else 0.0
        vc += int(v.sum())
        if np.any(v):
            u1.add(i if strict else r.residue_number)
            for j in np.where(v)[0]:
                u2.add(int(j) if strict else residues[int(j)].residue_number)
        vd = m2 & (pm[i] < pae_cutoff) & (dists[i] < dist_cutoff)
        dvc += int(vd.sum())
        if np.any(vd):
            du1.add(i if strict else r.residue_number)
            for j in np.where(vd)[0]:
                du2.add(int(j) if strict else residues[int(j)].residue_number)
    n0dom = len(u1) + len(u2)
    d0dom = calc_d0(n0dom, pt)
    ptm_dom = _ptm_func(pm, d0dom)
    n0res = vp.sum(axis=1)
    d0res = calc_d0_array(n0res, pt)
    c1i = np.where(m1)[0]
    for i in c1i:
        v = vp[i]
        dom_r[i] = float(ptm_dom[i, v].mean()) if np.any(v) else 0.0
        res_r[i] = float(_ptm_func(pm[i], float(d0res[i]))[v].mean()) if np.any(v) else 0.0
    bi = int(c1i[np.argmax(iptm_r[c1i])])
    bc = int(c1i[np.argmax(chn_r[c1i])])
    bd = int(c1i[np.argmax(dom_r[c1i])])
    br = int(c1i[np.argmax(res_r[c1i])])
    return {
        "iptm": float(iptm_r[bi]),
        "chn": float(chn_r[bc]),
        "dom": float(dom_r[bd]),
        "res": float(res_r[br]),
        "n0chn": n0chn,
        "n0dom": n0dom,
        "n0res": int(n0res[br]),
        "d0chn": d0chn,
        "d0dom": d0dom,
        "d0res": float(d0res[br]),
        "bi": bi,
        "bc": bc,
        "bd": bd,
        "br": br,
        "u1": len(u1),
        "u2": len(u2),
        "du1": len(du1),
        "du2": len(du2),
        "vc": vc,
        "dvc": dvc,
    }


def test_vectorized_ipsae_matches_reference_exact_multichain_modes():
    rng = np.random.default_rng(7)
    chains = ["A"] * 12 + ["B"] * 10 + ["C"] * 8 + ["A"] * 5  # non-contiguous chain A + nucleic acid C
    n = len(chains)
    coords = rng.uniform(0.0, 24.0, size=(n, 3))
    pae = rng.uniform(0.5, 22.0, size=(n, n))
    pae[22:30, :] = 18.0  # chain C has zero valid pairs (< 10.0) as source

    residues = _make_residues(chains, coords, duplicate_resnums=True)
    perm_r = tuple(rng.permutation(n).tolist())
    perm_c = tuple(rng.permutation(n).tolist())

    for revision, row_pos, col_pos in [
        (None, None, None),
        (1, tuple(range(n)), tuple(range(n))),
        (1, perm_r, perm_c),
    ]:
        artifact = AlignedErrorArtifact(
            path=Path("synthetic.json"),
            format=CONFIDENCE_JSON_FORMAT,
            matrix_key="pae",
            matrix=pae,
            residues=residues,
            row_positions=row_pos,
            column_positions=col_pos,
            contract_revision=revision,
        )
        for c1 in ("A", "B", "C"):
            for c2 in ("A", "B", "C"):
                if c1 == c2:
                    continue
                got = _directed_pair_summary(artifact, chain_1=c1, chain_2=c2, pae_cutoff=10.0, dist_cutoff=10.0)
                exp = _reference_directed_summary(artifact, c1, c2)
                assert got.iptm_d0chn_asym == pytest.approx(exp["iptm"], abs=1e-12)
                assert got.ipsae_d0chn_asym == pytest.approx(exp["chn"], abs=1e-12)
                assert got.ipsae_d0dom_asym == pytest.approx(exp["dom"], abs=1e-12)
                assert got.ipsae_d0res_asym == pytest.approx(exp["res"], abs=1e-12)
                assert (got.n0chn, got.n0dom, got.n0res) == (exp["n0chn"], exp["n0dom"], exp["n0res"])
                assert got.d0chn == pytest.approx(exp["d0chn"], abs=1e-12)
                assert got.d0dom == pytest.approx(exp["d0dom"], abs=1e-12)
                assert got.d0res == pytest.approx(exp["d0res"], abs=1e-12)
                assert got.best_iptm_residue.index == exp["bi"]
                assert got.best_ipsae_d0chn_residue.index == exp["bc"]
                assert got.best_ipsae_d0dom_residue.index == exp["bd"]
                assert got.best_ipsae_d0res_residue.index == exp["br"]
                assert got.interface_residue_count_chain_1 == exp["u1"]
                assert got.interface_residue_count_chain_2 == exp["u2"]
                assert got.interface_dist_residue_count_chain_1 == exp["du1"]
                assert got.interface_dist_residue_count_chain_2 == exp["du2"]
                assert got.valid_pair_count == exp["vc"]
                assert got.dist_valid_pair_count == exp["dvc"]


def test_vectorized_ipsae_scales_cleanly_for_30_chain_complex():
    rng = np.random.default_rng(123)
    chains = [f"C{idx:02d}" for idx in range(30) for _ in range(50)]  # 30 chains, 1,500 residues -> 870 directed pairs
    n = len(chains)
    coords = rng.uniform(0.0, 80.0, size=(n, 3))
    pae = rng.uniform(1.0, 28.0, size=(n, n))
    artifact = AlignedErrorArtifact(
        path=Path("large.json"),
        format=CONFIDENCE_JSON_FORMAT,
        matrix_key="pae",
        matrix=pae,
        residues=_make_residues(chains, coords),
        row_positions=tuple(range(n)),
        column_positions=tuple(range(n)),
        contract_revision=1,
    )
    started = time.perf_counter()
    summary = compute_ipsae_interface(artifact)
    elapsed = time.perf_counter() - started
    assert len(summary["pair_scores"]) == 30 * 29
    assert summary["ipsae"] is not None
    assert elapsed < 3.0, f"Vectorized 30-chain ipSAE unexpectedly slow: {elapsed:.2f}s"


def test_selective_confidence_json_loader_skips_contact_probs_and_enforces_strict_matrix_rules(tmp_path):
    conf_path = tmp_path / "sample_confidences.json"
    payload = {
        "atom_plddts": [81.5, 92.0],
        "atom_chain_ids": ["A", "B"],
        "contact_probs": [[0.95, 0.12], [0.12, 0.98]],
        "pae": [[0.5, 2.25], [3.0, 0.4]],
        "token_chain_ids": ["A", "B"],
        "token_res_ids": [1, 1],
    }
    conf_path.write_text(json.dumps(payload), encoding="utf-8")

    extracted = load_confidence_json_fields(
        conf_path,
        wanted_keys=("token_chain_ids",),
        matrix_keys=("pae",),
        strict_json=True,
    )
    assert set(extracted.keys()) == {"token_chain_ids", "pae"}
    assert "contact_probs" not in extracted
    assert isinstance(extracted["pae"], np.ndarray)
    assert extracted["pae"].dtype == np.float64
    assert np.array_equal(extracted["pae"], np.asarray(payload["pae"], dtype=np.float64))

    native_payload, is_cf = load_native_confidence_payload(conf_path.read_bytes())
    assert is_cf is True
    assert "contact_probs" not in native_payload
    assert isinstance(native_payload["pae"], np.ndarray)
    assert np.array_equal(native_payload["pae"], np.asarray(payload["pae"], dtype=np.float64))

    # Duplicate top-level key rejected in strict mode.
    dup_raw = b'{"pae": [[0.1]], "pae": [[0.2]]}'
    with pytest.raises(ValueError, match="duplicate native JSON key"):
        load_confidence_json_fields(dup_raw, matrix_keys=("pae",), strict_json=True)

    # Strict 2D numeric matrix parser rejects booleans, NaN, strings, ragged, malformed numbers.
    for bad in (
        b"[[true]]",
        b"[[false]]",
        b"[[null]]",
        b'[["1.0"]]',
        b"[[NaN]]",
        b"[[Infinity]]",
        b"[[+1.0]]",
        b"[[.5]]",
        b"[[1.]]",
        b"[[01]]",
        b"[[-01]]",
        b"[[1.2.3]]",
        b"[[1.0, 2.0.3]]",
        b"[[1.0, ]]",
        b"[[, 1.0]]",
        b"[[1.0,,2.0]]",
        b"[[1 2]]",
        b"[[1.0], [1.0, 2.0]]",
        b"[1.0, 2.0]",
        b"[[[1.0]]]",
        b"[[1e+]]",
        b"[[1.0], ]",
    ):
        with pytest.raises(ValueError):
            parse_json_numeric_matrix_2d(bad, 0, len(bad))

    # Scientific notation with leading zero in exponent is valid RFC 8259 JSON.
    valid_sci = b"[[0, -0.0, 1e-05, 2E+02]]"
    parsed = parse_json_numeric_matrix_2d(valid_sci, 0, len(valid_sci))
    assert np.array_equal(parsed, np.asarray([[0.0, -0.0, 1e-5, 200.0]], dtype=np.float64))


@pytest.mark.asyncio
async def test_ingest_loose_files_offloads_aligned_error_off_event_loop(tmp_path, monkeypatch):
    """Heavy synchronous aligned-error scoring must not block concurrent event-loop tasks."""
    import threading
    from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
    from database import Base, Job
    import services.result_ingester as ingester

    output_dir = tmp_path / "job_out"
    preds = output_dir / "pdb_files" / "predictions"
    preds.mkdir(parents=True)
    cif = preds / "complex_sample0.cif"
    cif.write_text(
        "data_test\nloop_\n_atom_site.group_PDB\n_atom_site.id\n_atom_site.type_symbol\n"
        "_atom_site.label_atom_id\n_atom_site.label_comp_id\n_atom_site.label_asym_id\n"
        "_atom_site.label_entity_id\n_atom_site.label_seq_id\n_atom_site.Cartn_x\n"
        "_atom_site.Cartn_y\n_atom_site.Cartn_z\n_atom_site.B_iso_or_equiv\n"
        "_atom_site.auth_seq_id\n_atom_site.auth_asym_id\n_atom_site.pdbx_PDB_model_num\n"
        "ATOM 1 C CA ALA A 1 1 0.0 0.0 0.0 85.0 1 A 1\n",
        encoding="utf-8",
    )
    (preds / "complex_sample0_summary_confidences.json").write_text(
        json.dumps({"ranking_score": 0.8, "ptm": 0.8, "iptm": 0.75, "plddt": 85.0}),
        encoding="utf-8",
    )

    main_thread_id = threading.get_ident()
    observed_thread_ids: list[int] = []

    def slow_aligned_error(**_kwargs):
        observed_thread_ids.append(threading.get_ident())
        time.sleep(0.15)
        return {"ipsae": 0.71}

    monkeypatch.setattr(ingester, "_strict_aligned_error_fields", slow_aligned_error)

    engine = create_async_engine(f"sqlite+aiosqlite:///{tmp_path / 'test.db'}")
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    factory = async_sessionmaker(engine, expire_on_commit=False)

    ticks = 0
    stop_tick = asyncio.Event()

    async def heartbeat():
        nonlocal ticks
        while not stop_tick.is_set():
            ticks += 1
            await asyncio.sleep(0.02)

    try:
        async with factory() as session:
            job = Job(id="job-offload-test", name="offload-test", model_id="protenix", mode="predict", status="running", params={})
            session.add(job)
            await session.commit()

            hb_task = asyncio.create_task(heartbeat())
            try:
                count = await ingester.ingest_job_results(
                    "job-offload-test",
                    str(output_dir),
                    session,
                    commit=False,
                )
            finally:
                stop_tick.set()
                await hb_task

            assert count == 1
            assert observed_thread_ids and all(tid != main_thread_id for tid in observed_thread_ids)
            assert ticks >= 3, f"Event loop stalled during ingestion: only {ticks} heartbeat ticks"
    finally:
        await engine.dispose()


def test_remote_telemetry_uses_provider_neutral_active_remote_source():
    store = telemetry_mod.RemoteTelemetry(persist=False)
    empty = store.read(None)
    assert empty["source"] == "active_remote"
    assert "provider" not in empty

    colab_target = SimpleNamespace(
        id="colab:gpu-g4-test",
        provider="colab",
        active=False,
        state="ready",
        provider_metadata={},
        host=None,
        port=None,
        username=None,
        remote_root=None,
        host_key_sha256=None,
        activated_at=None,
        last_seen_at=None,
    )
    reading = store.read(colab_target)
    assert reading["source"] == "active_remote"
    assert reading["provider"] == "colab"
