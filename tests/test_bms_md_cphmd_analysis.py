"""Comprehensive tests for constant-pH MD analysis, titration fitting, schema, and collection wiring."""
from __future__ import annotations

import hashlib
import json
import shutil
import sys
from pathlib import Path
from typing import Any

import numpy as np
import pytest
from jsonschema import Draft202012Validator

from scripts.bms_md import analysis, collect_analysis, cphmd_analysis

REPO_ROOT = Path(__file__).resolve().parents[1]
SCHEMA_PATH = REPO_ROOT / "schemas" / "md_analysis_v1.schema.json"



def _artifact_record(path: Path, rel_name: str | None = None) -> dict[str, Any]:
    raw = path.read_bytes()
    return {
        "path": rel_name or path.name,
        "bytes": len(raw),
        "sha256": hashlib.sha256(raw).hexdigest(),
    }


def _hh_exact(ph: float, pka: float, hill_n: float = 1.0) -> float:
    return float(1.0 / (1.0 + 10.0 ** (hill_n * (ph - pka))))


def _write_xvg(path: Path, resname: str, coord_idx: int, times: list[float], values: list[float]) -> dict[str, Any]:
    lines = [
        "# Created by gmx cphmd",
        f'@ title "Constant pH Lambda Coordinate for Lambda {coord_idx}"',
        '@ xaxis label "Time (ps)"',
        '@ yaxis label "Lambda Coordinate"',
        f'@ s0 legend "Atom Collection {resname} {resname}, index ({coord_idx})"',
    ]
    for t, v in zip(times, values):
        lines.append(f"{t:8.4f}  {v:10.4f}")
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return _artifact_record(path)


def test_non_cphmd_manifest_returns_none(tmp_path: Path) -> None:
    manifest_path = tmp_path / "manifest.json"
    manifest = {
        "schema": "bms.md.run.v1",
        "status": "completed",
        "artifacts": {
            "topology": {"path": "topol.gro", "bytes": 10, "sha256": "a" * 64},
        },
    }
    manifest_path.write_text(json.dumps(manifest), encoding="utf-8")
    assert cphmd_analysis.analyze_replica_cphmd(manifest_path, manifest) is None


def test_cphmd_module_does_not_require_scipy(monkeypatch: pytest.MonkeyPatch) -> None:
    src = Path(cphmd_analysis.__file__).read_text(encoding="utf-8")
    assert "import scipy" not in src
    assert "from scipy" not in src
    monkeypatch.setitem(sys.modules, "scipy", None)
    monkeypatch.setitem(sys.modules, "scipy.optimize", None)
    pts = [(ph, _hh_exact(ph, 4.20, 1.0)) for ph in (2.0, 3.0, 4.0, 5.0, 6.0)]
    fit = cphmd_analysis.fit_henderson_hasselbalch(pts)
    assert fit["fit_status"] == "fitted"
    assert fit["pka"] == pytest.approx(4.20, abs=1e-6)


def test_fmm_dat_parsing_polarity_censored_frames_and_his_tautomer(tmp_path: Path) -> None:
    # Site 0 (GLUL 7): transitions 1 -> 0 -> 1, plus failed recrossing 1 -> 0.5 -> 1, plus censored inhib=1 spike
    # Site 1 (HISL 15): 2 protonated, 6 deprotonated (4 HSE l_t<0.2, 2 HSD l_t>0.8), 2 unphysical
    rows = [
        "; Propagator: ProtTautPropagator",
        "; num residue: 2 | num buffer 2",
        "; Using unified output lambda as protonation state: 1",
        "; fixed pH:         5.50",
        "; [ time ] [ RorB ] [ site ] [ l_p ] [ l_t ] [ v_p ] [ v_t ] [ f_p ] [ f_t ] [ dhdl_p ] [ dhdl_t ] [ ffcomp_p ] [ ffcomp_t ] [ bias_p ] [ bias_t ] [ constr_p ] [ constr_buff ] [ f_buff ] [ therm ] [ inhib ]",
    ]
    # 10 valid frames (t=0..9) + 1 inhibited frame at t=0.5
    glu_lp = [0.95, 0.90, 0.50, 0.92, 0.50, 0.05, 0.08, 0.55, 0.96, 0.99]
    his_lp = [0.95, 0.92, 0.50, 0.50, 0.05, 0.04, 0.06, 0.03, 0.07, 0.02]
    his_lt = [0.05, 0.95, 0.10, 0.90, 0.05, 0.10, 0.02, 0.15, 0.92, 0.96]

    zeros = " ".join(["0.000000"] * 13)
    for i in range(10):
        t = i * 1.0
        rows.append(f"{t:8.3f} r 0 {glu_lp[i]:.6f} 0.000000 {zeros} 0 0")
        rows.append(f"{t:8.3f} r 1 {his_lp[i]:.6f} {his_lt[i]:.6f} {zeros} 0 0")
        # Buffer rows must be excluded
        rows.append(f"{t:8.3f} b 0 0.500000 0.000000 {zeros} 0 0")
        rows.append(f"{t:8.3f} b 1 0.500000 0.000000 {zeros} 0 0")
    # Censored / inhibited rows must be excluded
    rows.append(f"  10.000 r 0 0.010000 0.000000 {zeros} 0 1")
    rows.append(f"  10.000 r 1 0.010000 0.990000 {zeros} 0 2")

    dat_path = tmp_path / "prod.dat"
    dat_path.write_text("\n".join(rows) + "\n", encoding="utf-8")
    sites_manifest = {
        "schema": "bms.md.cphmd-sites.v1",
        "backend": "fmm",
        "ph": 5.5,
        "sites": [
            {"index": 0, "resname": "GLUL", "resid": 7, "chain": "A", "label": "GLU7"},
            {"index": 1, "resname": "HISL", "resid": 15, "chain": "A", "label": "HIS15"},
        ],
    }
    sites_path = tmp_path / "cphmd_sites_manifest.json"
    sites_path.write_text(json.dumps(sites_manifest), encoding="utf-8")
    manifest_path = tmp_path / "manifest.json"
    manifest = {
        "schema": "bms.md.run.v1",
        "status": "completed",
        "artifacts": {
            "cphmd_lambda_dat": _artifact_record(dat_path),
            "cphmd_sites_manifest": _artifact_record(sites_path),
        },
    }
    manifest_path.write_text(json.dumps(manifest), encoding="utf-8")

    res = cphmd_analysis.analyze_replica_cphmd(manifest_path, manifest, max_points=5)
    assert res is not None
    assert res["schema"] == "bms.md.cphmd-analysis.v1"
    assert res["backend"] == "fmm"
    assert res["ph"] == pytest.approx(5.5)
    assert len(res["sites"]) == 2

    glu = res["sites"][0]
    assert glu["label"] == "GLU7"
    assert glu["sample_count"] == 10  # inhibited frame excluded
    assert glu["protonated_count"] == 5
    assert glu["deprotonated_count"] == 2
    assert glu["unphysical_count"] == 3
    assert glu["protonated_fraction"] == pytest.approx(5 / 7)
    assert glu["deprotonated_fraction"] == pytest.approx(2 / 7)
    assert glu["unphysical_fraction"] == pytest.approx(0.3)
    # Physical sequence for GLU: 1, 1, 1, 0, 0, 1, 1 -> exactly 2 complete crossings (failed 1->0.5->1 ignored)
    assert glu["transition_count"] == 2
    assert glu["tautomer_hse_fraction"] is None
    assert glu["tautomer_hsd_fraction"] is None
    assert glu["block_sem"] is not None and glu["block_sem"] >= 0.0
    assert len(glu["points"]) == 5
    assert glu["points"][0]["time_ps"] == pytest.approx(0.0)
    assert glu["points"][-1]["time_ps"] == pytest.approx(9.0)

    his = res["sites"][1]
    assert his["label"] == "HIS15"
    assert his["sample_count"] == 10
    assert his["protonated_count"] == 2
    assert his["deprotonated_count"] == 6
    assert his["unphysical_count"] == 2
    assert his["protonated_fraction"] == pytest.approx(2 / 8)
    assert his["deprotonated_fraction"] == pytest.approx(6 / 8)
    assert his["transition_count"] == 1
    # On 6 deprotonated frames: 4 have l_t < 0.2 (HSE) and 2 have l_t > 0.8 (HSD)
    assert his["tautomer_hse_fraction"] == pytest.approx(4 / 6)
    assert his["tautomer_hsd_fraction"] == pytest.approx(2 / 6)

    # Verify discard_fraction drops first 20% (first 2 frames of His -> 0 protonated, 6 deprotonated)
    res_disc = cphmd_analysis.analyze_replica_cphmd(manifest_path, manifest, discard_fraction=0.2)
    assert res_disc is not None
    his_disc = res_disc["sites"][1]
    assert his_disc["sample_count"] == 8
    assert his_disc["protonated_count"] == 0
    assert his_disc["deprotonated_count"] == 6
    assert his_disc["protonated_fraction"] == pytest.approx(0.0)


def test_fmm_unified_zero_inverts_histidine_only(tmp_path: Path) -> None:
    zeros = " ".join(["0.0"] * 13)
    rows = [
        "; Using unified output lambda as protonation state: 0",
        "; fixed pH: 4.50",
        "; [ time ] [ RorB ] [ site ] [ l_p ] [ l_t ] [ v_p ] [ v_t ] [ f_p ] [ f_t ] [ dhdl_p ] [ dhdl_t ] [ ffcomp_p ] [ ffcomp_t ] [ bias_p ] [ bias_t ] [ constr_p ] [ constr_buff ] [ f_buff ] [ therm ] [ inhib ]",
    ]
    # In unified=0: Asp l_p=0.95 -> PROTONATED; His l_p=0.05 -> PROTONATED (inverted!)
    for i in range(6):
        rows.append(f"{float(i):.3f} r 0 0.95 0.05 {zeros} 0 0")
        rows.append(f"{float(i):.3f} r 1 0.05 0.05 {zeros} 0 0")
    dat_path = tmp_path / "raw.dat"
    dat_path.write_text("\n".join(rows) + "\n", encoding="utf-8")
    sites_path = tmp_path / "sites.json"
    sites_path.write_text(json.dumps({
        "schema": "bms.md.cphmd-sites.v1",
        "backend": "fmm",
        "ph": 4.5,
        "sites": [
            {"index": 0, "resname": "ASPL", "resid": 18, "chain": "A", "label": "ASP18"},
            {"index": 1, "resname": "HISL", "resid": 15, "chain": "A", "label": "HIS15"},
        ],
    }), encoding="utf-8")
    manifest_path = tmp_path / "manifest.json"
    manifest = {
        "artifacts": {
            "cphmd_lambda_dat": _artifact_record(dat_path),
            "cphmd_sites_manifest": _artifact_record(sites_path),
        },
    }
    res = cphmd_analysis.analyze_replica_cphmd(manifest_path, manifest)
    assert res is not None
    asp, his = res["sites"]
    assert asp["protonated_fraction"] == pytest.approx(1.0)
    assert his["protonated_fraction"] == pytest.approx(1.0)
    assert his["mean_lambda"] == pytest.approx(0.95)
    assert his["tautomer_hse_fraction"] is None  # never deprotonated


def test_phbuilder_multi_xvg_exact_polarity_3state_his_and_buffer_exclusion(tmp_path: Path) -> None:
    times = [float(i) for i in range(10)]
    # Coord 1: ASPT 18 (single-site): raw < 0.2 is PROTONATED, raw > 0.8 is DEPROTONATED
    # 3 protonated (0.05), 5 deprotonated (0.95), 2 unphysical (0.50); transitions: prot->deprot->prot (2)
    asp_raw = [0.05, 0.08, 0.50, 0.95, 0.92, 0.94, 0.91, 0.96, 0.50, 0.04]
    # Coords 2, 3, 4: HSPT 15 (3-state): c1>0.8 = HSP (prot), c2>0.8 = HSE, c3>0.8 = HSD
    # 4 HSP, 3 HSE, 2 HSD, 1 unphysical (0.5, 0.5, 0.0)
    his_c1 = [0.98, 0.97, 0.50, 0.02, 0.01, 0.03, 0.02, 0.01, 0.96, 0.95]
    his_c2 = [0.01, 0.02, 0.50, 0.96, 0.97, 0.95, 0.02, 0.03, 0.02, 0.03]
    his_c3 = [0.01, 0.01, 0.00, 0.02, 0.02, 0.02, 0.96, 0.96, 0.02, 0.02]
    # Coord 5: GLUT 35 (single-site): 100% PROTONATED (raw ~ 0.02)
    glu_raw = [0.02] * 10
    # Coord 6: BUF (buffer) - MUST BE EXCLUDED
    buf_raw = [0.50] * 10

    artifacts = {
        "cphmd_coord_1": _write_xvg(tmp_path / "cphmd-coord-1.xvg", "ASPT", 1, times, asp_raw),
        "cphmd_coord_2": _write_xvg(tmp_path / "cphmd-coord-2.xvg", "HSPT", 2, times, his_c1),
        "cphmd_coord_3": _write_xvg(tmp_path / "cphmd-coord-3.xvg", "HSPT", 3, times, his_c2),
        "cphmd_coord_4": _write_xvg(tmp_path / "cphmd-coord-4.xvg", "HSPT", 4, times, his_c3),
        "cphmd_coord_5": _write_xvg(tmp_path / "cphmd-coord-5.xvg", "GLUT", 5, times, glu_raw),
        "cphmd_coord_6": _write_xvg(tmp_path / "cphmd-coord-6.xvg", "BUF", 6, times, buf_raw),
    }
    phrecord_path = tmp_path / "phrecord.dat"
    phrecord_path.write_text(
        "LYS     1 A\n"
        "ASPT   18 A 1\n"
        "HSPT   15 A 1\n"
        "GLUT   35 A 1\n"
        "NA   1001\n",
        encoding="utf-8",
    )
    artifacts["cphmd_phrecord"] = _artifact_record(phrecord_path)

    manifest_path = tmp_path / "manifest.json"
    manifest = {
        "config": {"preparation": {"constant_ph": {"backend": "phbuilder", "ph": 6.0}}},
        "artifacts": artifacts,
    }

    # Test 1: phrecord.dat fallback (no sites manifest)
    res = cphmd_analysis.analyze_replica_cphmd(manifest_path, manifest)
    assert res is not None
    assert res["backend"] == "phbuilder"
    assert res["ph"] == pytest.approx(6.0)
    assert len(res["sites"]) == 3  # BUF excluded!

    asp, his, glu = res["sites"]
    assert asp["resname"] == "ASPT" and asp["resid"] == 18
    assert asp["protonated_count"] == 3
    assert asp["deprotonated_count"] == 5
    assert asp["unphysical_count"] == 2
    assert asp["protonated_fraction"] == pytest.approx(3 / 8)
    assert asp["deprotonated_fraction"] == pytest.approx(5 / 8)
    assert asp["transition_count"] == 2
    assert asp["mean_lambda"] == pytest.approx(1.0 - float(np.mean(asp_raw)))
    assert asp["tautomer_hse_fraction"] is None

    assert his["resname"] == "HSPT" and his["resid"] == 15
    assert his["protonated_count"] == 4
    assert his["deprotonated_count"] == 5
    assert his["unphysical_count"] == 1
    assert his["protonated_fraction"] == pytest.approx(4 / 9)
    assert his["deprotonated_fraction"] == pytest.approx(5 / 9)
    assert his["tautomer_hse_fraction"] == pytest.approx(3 / 5)
    assert his["tautomer_hsd_fraction"] == pytest.approx(2 / 5)
    assert his["transition_count"] == 2

    assert glu["resname"] == "GLUT" and glu["resid"] == 35
    assert glu["protonated_fraction"] == pytest.approx(1.0)
    assert glu["deprotonated_fraction"] == pytest.approx(0.0)
    assert glu["mean_lambda"] == pytest.approx(0.98)

    # Test 2: explicit cphmd_sites_manifest (including a stray BUF entry that must be filtered out)
    sites_path = tmp_path / "cphmd_sites_manifest.json"
    sites_path.write_text(json.dumps({
        "schema": "bms.md.cphmd-sites.v1",
        "backend": "phbuilder",
        "ph": 6.0,
        "sites": [
            {"index": 0, "coord_indices": [1], "resname": "ASPT", "resid": 18, "chain": "A", "label": "ASP18", "is_histidine": False},
            {"index": 1, "coord_indices": [2, 3, 4], "resname": "HSPT", "resid": 15, "chain": "A", "label": "HIS15", "is_histidine": True},
            {"index": 2, "coord_indices": [5], "resname": "GLUT", "resid": 35, "chain": "A", "label": "GLU35", "is_histidine": False},
            {"index": 3, "coord_indices": [6], "resname": "BUF", "resid": None, "chain": "", "label": "BUF", "is_histidine": False},
        ],
    }), encoding="utf-8")
    manifest_with_sites = {
        "artifacts": {**artifacts, "cphmd_sites_manifest": _artifact_record(sites_path)},
    }
    res2 = cphmd_analysis.analyze_replica_cphmd(manifest_path, manifest_with_sites)
    assert res2 is not None
    assert [s["label"] for s in res2["sites"]] == ["ASP18", "HIS15", "GLU35"]
    assert res2["sites"][1]["tautomer_hse_fraction"] == pytest.approx(3 / 5)


def test_real_4lzt_format_fmm_and_phbuilder_outputs(tmp_path: Path) -> None:
    """Exercise authentic 4LZT FMM .dat and phbuilder phrecord/xvg output layouts."""
    nl = chr(10)
    fmm_work = tmp_path / "fmm"
    fmm_work.mkdir()
    fmm_lines = [
        "; Propagator: ProtTautPropagator",
        "; num residue: 10 | num buffer 10",
        "; Using unified output lambda as protonation state: 1",
        "; fixed pH: 4.50",
        "; [ time ] [ RorB ] [ site ] [ l_p ] [ l_t ] [ v_p ] [ v_t ] [ f_p ] [ f_t ] [ dhdl_p ] [ dhdl_t ] [ ffcomp_p ] [ ffcomp_t ] [ bias_p ] [ bias_t ] [ constr_p ] [ constr_buff ] [ f_buff ] [ therm ] [ inhib ]",
    ]
    tail_zeros = " ".join(["0.0"] * 13) + " 0 0"
    for frame in range(25):
        t_ps = frame * 0.1
        for site in range(10):
            lp = 0.99 if site in (1, 3, 5, 8) else 0.01
            lt = 0.45
            fmm_lines.append(f"{t_ps:.3f} r {site} {lp:.6f} {lt:.6f} {tail_zeros}")
        fmm_lines.append(f"{t_ps:.3f} b 0 0.000000 0.000000 {tail_zeros}")
    fmm_dst = fmm_work / "prod.dat"
    fmm_dst.write_text(nl.join(fmm_lines) + nl, encoding="utf-8")
    sites_manifest = fmm_work / "cphmd_sites_manifest.json"
    sites_payload = {
        "schema": "bms.md.cphmd-sites.v1",
        "backend": "fmm",
        "ph": 4.5,
        "sites": [
            {"index": 0, "resname": "GLUL", "resid": 7, "chain": "A", "label": "GLUL 7"},
            {"index": 1, "resname": "HISL", "resid": 15, "chain": "A", "label": "HISL 15"},
            {"index": 2, "resname": "ASPL", "resid": 18, "chain": "A", "label": "ASPL 18"},
            {"index": 3, "resname": "GLUL", "resid": 35, "chain": "A", "label": "GLUL 35"},
            {"index": 4, "resname": "ASPL", "resid": 48, "chain": "A", "label": "ASPL 48"},
            {"index": 5, "resname": "ASPL", "resid": 52, "chain": "A", "label": "ASPL 52"},
            {"index": 6, "resname": "ASPL", "resid": 66, "chain": "A", "label": "ASPL 66"},
            {"index": 7, "resname": "ASPL", "resid": 87, "chain": "A", "label": "ASPL 87"},
            {"index": 8, "resname": "ASPL", "resid": 101, "chain": "A", "label": "ASPL 101"},
            {"index": 9, "resname": "ASPL", "resid": 119, "chain": "A", "label": "ASPL 119"},
        ],
    }
    sites_manifest.write_text(json.dumps(sites_payload), encoding="utf-8")
    fmm_manifest = {
        "artifacts": {
            "cphmd_lambda_dat": _artifact_record(fmm_dst),
            "cphmd_sites_manifest": _artifact_record(sites_manifest),
        }
    }
    fmm_res = cphmd_analysis.analyze_replica_cphmd(fmm_work / "manifest.json", fmm_manifest)
    assert fmm_res is not None
    assert fmm_res["backend"] == "fmm"
    assert fmm_res["ph"] == pytest.approx(4.5)
    assert len(fmm_res["sites"]) == 10
    assert fmm_res["sites"][1]["resname"] == "HISL"
    assert fmm_res["sites"][1]["sample_count"] == 25
    assert fmm_res["sites"][1]["protonated_fraction"] == pytest.approx(1.0)
    assert fmm_res["sites"][1]["tautomer_hse_fraction"] is None

    hess_work = tmp_path / "hess"
    hess_work.mkdir()
    phrec_lines = [
        "GLUT    7 A 1 ",
        "HSPT   15 A 1 ",
        "ASPT   18 A 1 ",
        "GLUT   35 A 1 ",
        "ASPT   48 A 1 ",
        "ASPT   52 A 1 ",
        "ASPT   66 A 1 ",
        "ASPT   87 A 1 ",
        "ASPT  101 A 1 ",
        "ASPT  119 A 1 ",
        "BUF  6350     ",
    ]
    phrec_dst = hess_work / "phrecord.dat"
    phrec_dst.write_text(nl.join(phrec_lines) + nl, encoding="utf-8")
    times = [i * 0.1 for i in range(25)]
    artifacts: dict[str, Any] = {"cphmd_phrecord": _artifact_record(phrec_dst)}
    coord_defs = [
        (1, "GLUT", [0.95] * 25),
        (2, "HSPT", [0.99] * 25),
        (3, "HSPT", [0.01] * 25),
        (4, "HSPT", [0.00] * 25),
        (5, "ASPT", [0.98] * 25),
        (6, "GLUT", [0.05] * 10 + [0.95] * 15),
        (7, "ASPT", [0.99] * 25),
        (8, "ASPT", [0.96] * 25),
        (9, "ASPT", [0.99] * 25),
        (10, "ASPT", [0.99] * 25),
        (11, "ASPT", [0.98] * 25),
        (12, "ASPT", [0.99] * 25),
        (13, "BUF", [0.48] * 25),
    ]
    for cid, rname, vals in coord_defs:
        dst = hess_work / f"cphmd-coord-{cid}.xvg"
        artifacts[f"cphmd_coord_{cid}"] = _write_xvg(dst, rname, cid, times, vals)
    hess_manifest = {
        "config": {"preparation": {"constant_ph": {"backend": "phbuilder", "ph": 4.5}}},
        "artifacts": artifacts,
    }
    hess_res = cphmd_analysis.analyze_replica_cphmd(hess_work / "manifest.json", hess_manifest)
    assert hess_res is not None
    assert hess_res["backend"] == "phbuilder"
    assert hess_res["ph"] == pytest.approx(4.5)
    assert len(hess_res["sites"]) == 10
    assert hess_res["sites"][1]["resname"] == "HSPT"
    assert hess_res["sites"][1]["protonated_fraction"] == pytest.approx(1.0)
    assert hess_res["sites"][3]["resname"] == "GLUT"
    assert hess_res["sites"][3]["protonated_fraction"] == pytest.approx(10.0 / 25.0)
    assert hess_res["sites"][3]["transition_count"] == 1

def test_henderson_hasselbalch_fit_accuracy_and_edge_statuses() -> None:
    # Case 1: synthetic pKa=4.20, n=1.0 with slight realistic noise
    phs_1 = [2.0, 3.0, 3.8, 4.2, 4.6, 5.2, 6.2, 7.0]
    noise_1 = [0.002, -0.004, 0.005, -0.003, 0.004, -0.002, 0.001, -0.001]
    pts_1 = [{"ph": ph, "protonated_fraction": min(1.0, max(0.0, _hh_exact(ph, 4.20, 1.0) + eps))} for ph, eps in zip(phs_1, noise_1)]
    fit_1 = cphmd_analysis.fit_henderson_hasselbalch(pts_1)
    assert fit_1["fit_status"] == "fitted"
    assert abs(fit_1["pka"] - 4.20) < 0.02
    assert abs(fit_1["hill_n"] - 1.0) < 0.03
    assert abs(fit_1["pka_fixed_hill"] - 4.20) < 0.02
    assert fit_1["pka_stderr"] is not None and fit_1["pka_stderr"] > 0.0
    assert fit_1["hill_n_stderr"] is not None and fit_1["hill_n_stderr"] > 0.0
    assert fit_1["pka_fixed_hill_stderr"] is not None and fit_1["pka_fixed_hill_stderr"] > 0.0
    assert fit_1["r_squared"] is not None and fit_1["r_squared"] > 0.999

    # Case 2: synthetic pKa=6.35, n=0.85 with slight realistic noise
    phs_2 = [4.0, 5.0, 5.8, 6.35, 6.9, 7.5, 8.5, 9.5]
    noise_2 = [-0.002, 0.003, -0.004, 0.002, -0.003, 0.004, -0.002, 0.001]
    pts_2 = [{"ph": ph, "protonated_fraction": min(1.0, max(0.0, _hh_exact(ph, 6.35, 0.85) + eps))} for ph, eps in zip(phs_2, noise_2)]
    fit_2 = cphmd_analysis.fit_henderson_hasselbalch(pts_2)
    assert fit_2["fit_status"] == "fitted"
    assert abs(fit_2["pka"] - 6.35) < 0.02
    assert abs(fit_2["hill_n"] - 0.85) < 0.03
    assert abs(fit_2["pka_fixed_hill"] - 6.35) < 0.05
    assert fit_2["r_squared"] is not None and fit_2["r_squared"] > 0.999

    # Case 3: monotonic_outside_range (all protonated / all deprotonated)
    fit_prot = cphmd_analysis.fit_henderson_hasselbalch([(3.0, 1.0), (4.0, 0.99), (5.0, 0.98), (6.0, 0.96)])
    assert fit_prot["fit_status"] == "monotonic_outside_range"
    assert fit_prot["pka"] is None

    fit_deprot = cphmd_analysis.fit_henderson_hasselbalch([(5.0, 0.04), (6.0, 0.02), (7.0, 0.01), (8.0, 0.0)])
    assert fit_deprot["fit_status"] == "monotonic_outside_range"
    assert fit_deprot["pka"] is None

    # Case 4: insufficient_points
    fit_few = cphmd_analysis.fit_henderson_hasselbalch([(4.0, 0.8), (6.0, 0.2)])
    assert fit_few["fit_status"] == "insufficient_points"
    assert fit_few["pka"] is None

    # Case 5: failed (anti-titration curve increasing with pH)
    fit_inv = cphmd_analysis.fit_henderson_hasselbalch([(3.0, 0.1), (5.0, 0.35), (7.0, 0.65), (9.0, 0.9)])
    assert fit_inv["fit_status"] == "failed"
    assert fit_inv["pka"] is None


def test_constant_ph_report_validates_against_md_analysis_v1_schema(tmp_path: Path) -> None:
    schema = json.loads(SCHEMA_PATH.read_text(encoding="utf-8"))
    validator = Draft202012Validator(schema)

    zeros = " ".join(["0.0"] * 13)
    dat_path = tmp_path / "prod.dat"
    dat_path.write_text(
        "; Using unified output lambda as protonation state: 1\n"
        "; fixed pH: 4.50\n"
        f"0.000 r 0 0.95 0.05 {zeros} 0 0\n"
        f"1.000 r 0 0.05 0.05 {zeros} 0 0\n",
        encoding="utf-8",
    )
    manifest_path = tmp_path / "manifest.json"
    manifest = {"artifacts": {"cphmd_lambda_dat": _artifact_record(dat_path)}}
    cphmd_payload = cphmd_analysis.analyze_replica_cphmd(manifest_path, manifest)
    assert cphmd_payload is not None

    sha = "a" * 64
    report: dict[str, Any] = {
        "schema": "bms.md.analysis.v1",
        "status": "completed",
        "method": "md_backbone_rmsd_v1",
        "job_id": "job-cphmd-test",
        "created_at": "2026-12-04T00:00:00+00:00",
        "inputs": {
            "manifest_sha256": sha,
            "topology_sha256": sha,
            "trajectory_sha256": sha,
            "atom_order_manifest_sha256": sha,
            "atom_order_identity": f"sha256:{sha}",
        },
        "tool": {
            "name": "MDAnalysis",
            "version": "2.9.0",
            "implementation_sha256": analysis._implementation_sha256(),
            "runtime_sif_sha256": sha,
        },
        "replica": 0,
        "selection": "protein and backbone",
        "reference": "first_admitted_frame",
        "policy": {
            "pbc": "nojump_then_center_protein",
            "alignment": "mass_weighted_backbone_fit",
            "exclusions": "non_protein_and_non_backbone",
            "requested_stride": 1,
            "effective_stride": 1,
            "max_points": 2000,
        },
        "policy_sha256": sha,
        "frame_admission": {
            "source_frame_count": 2,
            "admitted_frame_count": 2,
            "first_source_frame": 0,
            "last_source_frame": 1,
            "first_time_ps": 0.0,
            "last_time_ps": 1.0,
        },
        "units": {"time": "ps", "rmsd": "angstrom"},
        "points": [
            {"replica": 0, "time_ps": 0.0, "source_frame": 0, "rmsd_angstrom": 0.0, "radius_of_gyration_angstrom": 12.0},
            {"replica": 0, "time_ps": 1.0, "source_frame": 1, "rmsd_angstrom": 0.5, "radius_of_gyration_angstrom": 12.1},
        ],
        "summary": {"count": 2, "min": 0.0, "mean": 0.25, "max": 0.5, "final": 0.5},
        "residue_metrics": [
            {"segid": "A", "resid": 1, "resname": "ALA", "backbone_rmsf_angstrom": 0.2, "backbone_atom_count": 4}
        ],
        "block_statistics": [
            {"block": 0, "count": 2, "source_frame_start": 0, "source_frame_stop": 1, "time_ps_start": 0.0, "time_ps_stop": 1.0, "mean_rmsd_angstrom": 0.25, "mean_radius_of_gyration_angstrom": 12.05}
        ],
        "evidence": {
            "status": "insufficient_evidence",
            "reason": "per-replica trace",
            "statistical_unit": "replica",
            "frames_are_independent_replicates": False,
        },
        "observables": {
            "backbone_rmsd": "completed",
            "backbone_rmsf": "completed",
            "radius_of_gyration": "completed",
            "sasa": "unavailable_validated_backend",
        },
        "specialized_analyzers": [],
        "derived_artifacts": {
            "timeseries": {"path": "md_analysis_replica_0.timeseries.parquet", "bytes": 64, "sha256": sha},
            "residue_metrics": {"path": "md_analysis_replica_0.residue_metrics.parquet", "bytes": 64, "sha256": sha},
        },
        "constant_ph": cphmd_payload,
    }
    report["analysis_identity_sha256"] = analysis.analysis_identity_sha256(report)
    validator.validate(report)

    # Implementation hash must match API expected_analysis_implementation_sha256
    from services.md.results import expected_analysis_implementation_sha256
    assert analysis._implementation_sha256() == expected_analysis_implementation_sha256()


def test_attach_constant_ph_helper_skips_non_cphmd_and_attaches_cphmd(tmp_path: Path) -> None:
    plain_report: dict[str, Any] = {"status": "completed"}
    plain_manifest = {"artifacts": {}}
    analysis._attach_constant_ph(plain_report, tmp_path / "manifest.json", plain_manifest, max_points=100)
    assert "constant_ph" not in plain_report

    zeros = " ".join(["0.0"] * 13)
    dat_path = tmp_path / "prod.dat"
    dat_path.write_text(
        "; Using unified output lambda as protonation state: 1\n"
        "; fixed pH: 6.00\n"
        f"0.000 r 0 0.95 0.05 {zeros} 0 0\n",
        encoding="utf-8",
    )
    cphmd_report: dict[str, Any] = {"status": "completed"}
    cphmd_manifest = {"artifacts": {"cphmd_lambda_dat": _artifact_record(dat_path)}}
    analysis._attach_constant_ph(cphmd_report, tmp_path / "manifest.json", cphmd_manifest, max_points=100)
    assert cphmd_report["constant_ph"]["schema"] == "bms.md.cphmd-analysis.v1"
    assert cphmd_report["constant_ph"]["ph"] == pytest.approx(6.0)


def test_collect_analysis_emits_cphmd_titration_and_manifest_record(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("BMS_COMPONENT_RUNTIME", raising=False)
    parent_root = tmp_path / "parent"
    ph_ladder = [2.5, 3.5, 4.5, 5.5, 6.5, 7.5]
    # 2 replicates per pH window = 12 replicas
    replica_entries = []
    child_dirs = []
    child_ids = []
    replica_idx = 0
    for ph in ph_ladder:
        for rep_offset in (-0.005, 0.005):
            replica_dir = parent_root / "replicas" / f"replica_{replica_idx}"
            replica_dir.mkdir(parents=True)
            replica_bytes = json.dumps({"replica": replica_idx, "config": {"schema": "bms.md.job.v3"}}).encode("utf-8")
            (replica_dir / "manifest.json").write_bytes(replica_bytes)
            replica_sha = hashlib.sha256(replica_bytes).hexdigest()
            replica_entries.append({"replica_index": replica_idx})

            asp_f = min(1.0, max(0.0, _hh_exact(ph, 4.20, 1.0) + rep_offset))
            his_f = min(1.0, max(0.0, _hh_exact(ph, 6.35, 0.85) + rep_offset))
            report = {
                "schema": "bms.md.analysis.v1",
                "status": "completed",
                "replica": replica_idx,
                "constant_ph": {
                    "schema": "bms.md.cphmd-analysis.v1",
                    "backend": "fmm",
                    "ph": ph,
                    "cutoff_deprotonated": 0.2,
                    "cutoff_protonated": 0.8,
                    "discard_fraction": 0.0,
                    "sites": [
                        {
                            "site_index": 0, "label": "ASP18", "resname": "ASPL", "resid": 18, "chain": "A",
                            "sample_count": 100, "protonated_count": int(round(asp_f * 100)),
                            "deprotonated_count": 100 - int(round(asp_f * 100)), "unphysical_count": 0,
                            "protonated_fraction": asp_f, "deprotonated_fraction": 1.0 - asp_f,
                            "unphysical_fraction": 0.0, "transition_count": 10,
                            "mean_lambda": asp_f, "block_sem": 0.01,
                            "tautomer_hse_fraction": None, "tautomer_hsd_fraction": None, "points": [],
                        },
                        {
                            "site_index": 1, "label": "HIS15", "resname": "HISL", "resid": 15, "chain": "A",
                            "sample_count": 100, "protonated_count": int(round(his_f * 100)),
                            "deprotonated_count": 100 - int(round(his_f * 100)), "unphysical_count": 0,
                            "protonated_fraction": his_f, "deprotonated_fraction": 1.0 - his_f,
                            "unphysical_fraction": 0.0, "transition_count": 8,
                            "mean_lambda": his_f, "block_sem": 0.01,
                            "tautomer_hse_fraction": 0.7, "tautomer_hsd_fraction": 0.3, "points": [],
                        },
                        {
                            "site_index": 2, "label": "LYS1", "resname": "LYSL", "resid": 1, "chain": "A",
                            "sample_count": 100, "protonated_count": 100,
                            "deprotonated_count": 0, "unphysical_count": 0,
                            "protonated_fraction": 1.0, "deprotonated_fraction": 0.0,
                            "unphysical_fraction": 0.0, "transition_count": 0,
                            "mean_lambda": 1.0, "block_sem": 0.0,
                            "tautomer_hse_fraction": None, "tautomer_hsd_fraction": None, "points": [],
                        },
                    ],
                },
            }
            child_dir = tmp_path / f"child_{replica_idx}"
            child_dir.mkdir()
            report_name = f"md_analysis_replica_{replica_idx}.json"
            report_bytes = json.dumps(report).encode("utf-8")
            (child_dir / report_name).write_bytes(report_bytes)
            sidecar = {
                "schema": "bms.md.analysis-artifacts.v1",
                "status": "completed",
                "job_id": "job-cphmd-titration",
                "replica": replica_idx,
                "input_manifest_sha256": replica_sha,
                "artifacts": {
                    "analysis_report": {
                        "path": report_name,
                        "bytes": len(report_bytes),
                        "sha256": hashlib.sha256(report_bytes).hexdigest(),
                        "semantic_role": "md_analysis_report",
                    }
                },
            }
            (child_dir / f"md_analysis_replica_{replica_idx}.artifacts.json").write_text(
                json.dumps(sidecar), encoding="utf-8"
            )
            child_dirs.append(str(child_dir))
            child_ids.append(f"child-{replica_idx}")
            replica_idx += 1

    aggregate_manifest = parent_root / "manifest.json"
    aggregate_manifest.write_text(
        json.dumps({
            "schema": "bms.md.aggregate.v1",
            "status": "completed",
            "job_id": "job-cphmd-titration",
            "replicas": replica_entries,
        }),
        encoding="utf-8",
    )
    child_status = tmp_path / "child_status.json"
    child_status.write_text(
        json.dumps({"child_output_dirs": child_dirs, "child_ids": child_ids, "failed": 0, "cancelled": 0}),
        encoding="utf-8",
    )

    collection = collect_analysis.collect_analysis(child_status, aggregate_manifest, parent_root)
    assert collection["status"] == "completed"
    assert "cphmd_titration" in collection
    titration_record = collection["cphmd_titration"]
    assert titration_record["path"] == "cphmd_titration.json"
    assert titration_record["status"] == "completed"

    titration_path = parent_root / "analysis" / "cphmd_titration.json"
    assert titration_path.is_file()
    raw = titration_path.read_bytes()
    assert titration_record["bytes"] == len(raw)
    assert titration_record["sha256"] == hashlib.sha256(raw).hexdigest()

    titration = json.loads(raw.decode("utf-8"))
    assert titration["schema"] == "bms.md.cphmd-titration.v1"
    assert titration["status"] == "completed"
    assert titration["backend"] == "fmm"
    assert titration["ph_values"] == ph_ladder
    assert len(titration["sites"]) == 3

    asp, his, lys = titration["sites"]
    assert asp["fit_status"] == "fitted"
    assert abs(asp["pka"] - 4.20) < 0.02
    assert abs(asp["hill_n"] - 1.0) < 0.02
    assert all(pt["n_replicates"] == 2 and pt["sem"] is not None for pt in asp["points"])

    assert his["fit_status"] == "fitted"
    assert abs(his["pka"] - 6.35) < 0.02
    assert abs(his["hill_n"] - 0.85) < 0.02

    assert lys["fit_status"] == "monotonic_outside_range"
    assert lys["pka"] is None

    # Persisted manifest.json must contain the same cphmd_titration record
    persisted_manifest = json.loads((parent_root / "analysis" / "manifest.json").read_text(encoding="utf-8"))
    assert persisted_manifest["cphmd_titration"] == titration_record


def test_aggregate_single_ph_reports_insufficient_windows() -> None:
    report = {
        "schema": "bms.md.cphmd-analysis.v1",
        "backend": "phbuilder",
        "ph": 4.5,
        "sites": [
            {"site_index": 0, "label": "GLU35", "resname": "GLUT", "resid": 35, "chain": "A", "protonated_fraction": 0.5, "block_sem": 0.02}
        ],
    }
    titration = cphmd_analysis.aggregate_cphmd_titration([report])
    assert titration is not None
    assert titration["status"] == "insufficient_windows"
    assert titration["ph_values"] == [4.5]
    assert titration["sites"][0]["fit_status"] == "insufficient_points"
    assert titration["sites"][0]["points"][0]["sem"] == pytest.approx(0.02)


def test_cphmd_artifact_path_escape_and_checksum_mismatch_rejected(tmp_path: Path) -> None:
    outside = tmp_path / "escape.dat"
    outside.write_text("0.0 r 0 0.9 0.0\n", encoding="utf-8")
    sub = tmp_path / "replica_0"
    sub.mkdir()
    manifest_path = sub / "manifest.json"

    with pytest.raises(ValueError):
        cphmd_analysis.analyze_replica_cphmd(
            manifest_path,
            {"artifacts": {"cphmd_lambda_dat": {"path": "../escape.dat"}}},
        )

    good = sub / "prod.dat"
    good.write_text("; fixed pH: 5.0\n0.0 r 0 0.9 0.0\n", encoding="utf-8")
    with pytest.raises(ValueError, match="sha256 mismatch"):
        cphmd_analysis.analyze_replica_cphmd(
            manifest_path,
            {"artifacts": {"cphmd_lambda_dat": {"path": "prod.dat", "bytes": good.stat().st_size, "sha256": "0" * 64}}},
        )
