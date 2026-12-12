"""Tests for WP-4A / R13-R14: PyTorch Frustratometer single-container multi-structure batching."""
from __future__ import annotations

import base64
import hashlib
import json
import os
import shutil
import stat
import sys
import uuid
from pathlib import Path
from typing import Any

import pytest
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from database import Base, Job
from scripts.lib.frustratometer_contract import (
    BATCH_CONTRACT,
    BATCH_RESULT_CONTRACT,
    CONTRACT,
    DIRECTORY,
    MODEL_ID,
    RESULT_CONTRACT,
    build_cli_commands,
    normalize_batch_manifest,
    normalize_settings,
)
from services.frustratometer import jobs as frustra_jobs
from services.frustratometer import reader as frustra_reader

REPO_ROOT = Path(__file__).resolve().parents[3]
SCRIPTS_DIR = REPO_ROOT / "scripts"
FIXTURE_ROOT = Path(__file__).resolve().parent / "fixtures" / "frustratometer"
REAL_1UBQ_DIR = FIXTURE_ROOT / "real_1ubq"
GAPPED_MULTICHAIN_DIR = FIXTURE_ROOT / "gapped_multichain"

if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

import run_frustratometer as runner_mod  # noqa: E402
import run_frustratometer_parent_fanout as fanout_mod  # noqa: E402


def _sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _write_request(
    req_path: Path,
    input_path: Path,
    settings: dict[str, Any],
    *,
    sha_override: str | None = None,
) -> dict[str, Any]:
    doc = {
        "contract": CONTRACT,
        "settings": normalize_settings(settings),
        "source": {
            "requested_path": str(input_path),
            "filename": input_path.name,
            "sha256": sha_override if sha_override is not None else _sha256(input_path),
            "size_bytes": input_path.stat().st_size,
            "source_kind": "test_fixture",
        },
    }
    req_path.parent.mkdir(parents=True, exist_ok=True)
    req_path.write_text(json.dumps(doc, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    return doc


def _make_stub_frustratometer_cli(
    tmp_path: Path,
    *,
    fixture_map: dict[str, tuple[Path, str]],
    default_fixture: tuple[Path, str],
    fail_stems: set[str] | None = None,
    omit_stems: set[str] | None = None,
) -> tuple[Path, Path]:
    """Create an executable Python stub emulating pytorch_frustratometer==0.1.0 CLI.

    Supports both single-file and directory `-s` inputs, writes `<stem>.done/FrustrationData`
    honoring `-m`, `--DMFS`, and `--no-pdb-write`, and logs every CLI call to JSONL.
    """
    log_file = tmp_path / "cli_calls.jsonl"
    cfg_file = tmp_path / "stub_cfg.json"
    cfg = {
        "log_file": str(log_file),
        "fixture_map": {k: [str(p), prefix] for k, (p, prefix) in fixture_map.items()},
        "default_fixture": [str(default_fixture[0]), default_fixture[1]],
        "fail_stems": sorted(fail_stems or set()),
        "omit_stems": sorted(omit_stems or set()),
    }
    cfg_file.write_text(json.dumps(cfg), encoding="utf-8")

    stub_script = tmp_path / "fake_pytorch_frustratometer.py"
    stub_script.write_text(
        f"""#!{sys.executable}
import json, shutil, sys
from pathlib import Path

cfg = json.loads(Path({str(cfg_file)!r}).read_text(encoding='utf-8'))
args = sys.argv[1:]
src = Path(args[args.index('-s') + 1])
out_dir = Path(args[args.index('-o') + 1])
out_dir.mkdir(parents=True, exist_ok=True)

modes = [args[i + 1] for i, a in enumerate(args) if a == '-m']
dmfs = '--DMFS' in args
no_pdb = '--no-pdb-write' in args
batch_size = args[args.index('--batch-size') + 1] if '--batch-size' in args else None

files = sorted(p for p in src.iterdir() if p.is_file()) if src.is_dir() else [src]
record = {{
    'argv': args,
    'src': str(src),
    'is_dir': src.is_dir(),
    'files': [p.name for p in files],
    'modes': modes,
    'dmfs': dmfs,
    'no_pdb_write': no_pdb,
    'batch_size': batch_size,
}}
with Path(cfg['log_file']).open('a', encoding='utf-8') as fh:
    fh.write(json.dumps(record) + '\\n')

fail_stems = set(cfg['fail_stems'])
omit_stems = set(cfg['omit_stems'])
for f in files:
    if f.stem in fail_stems:
        sys.stderr.write(f'Simulated crash on malformed structure {{f.name}}\\n')
        raise SystemExit(2)

for f in files:
    if f.stem in omit_stems:
        continue
    stem = f.stem
    ext = f.suffix.lstrip('.')
    key = f'{{stem}}.{{ext}}'
    fixture_fd_str, orig_prefix = cfg['fixture_map'].get(
        key,
        cfg['fixture_map'].get(stem, cfg['default_fixture']),
    )
    fixture_fd = Path(fixture_fd_str)
    dest_fd = out_dir / f'{{stem}}.done' / 'FrustrationData'
    dest_fd.mkdir(parents=True, exist_ok=True)
    for item in sorted(fixture_fd.iterdir()):
        if not item.is_file() or item.name.endswith('.excerpt'):
            continue
        new_name = item.name.replace(orig_prefix, f'{{stem}}.{{ext}}')
        if no_pdb and new_name in {{
            f'{{stem}}.{{ext}}',
            f'{{stem}}.{{ext}}.repair_map.tsv',
            f'{{stem}}.{{ext}}.repair.log',
        }}:
            continue
        if not dmfs and new_name.endswith('_mutations'):
            continue
        if 'singleresidue' not in modes and '_singleresidue' in new_name:
            continue
        if 'mutational' not in modes and '_mutational' in new_name:
            continue
        if 'configurational' not in modes and '_configurational' in new_name:
            continue
        if 'smooth' not in modes and '_smooth' in new_name:
            continue
        shutil.copy2(item, dest_fd / new_name)
""",
        encoding="utf-8",
    )
    stub_script.chmod(stub_script.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)
    return stub_script, log_file


def _stub_mmcif_source_map(monkeypatch: pytest.MonkeyPatch) -> None:
    """Stub _write_mmcif_source_residue_map using the real golden gapped_multichain TSV."""
    gapped_map = GAPPED_MULTICHAIN_DIR / "cif" / DIRECTORY / "source_residue_map.tsv"
    assert gapped_map.is_file()

    def _fake_map(cif_path: Path, out_tsv: Path, chains: list[str] | None) -> Path:
        if "1UBQ" in cif_path.stem or "ubq" in cif_path.stem.lower():
            rows = ["orig_idx\tauth_asym_id\tauth_seq_id\tins_code\tlabel_asym_id\tlabel_seq_id\tres_name"]
            for idx in range(76):
                rows.append(f"{idx}\tA\t{idx + 1}\t\tA\t{idx + 1}\tALA")
            out_tsv.write_text("\n".join(rows) + "\n", encoding="utf-8")
        else:
            shutil.copy2(gapped_map, out_tsv)
        return out_tsv

    monkeypatch.setattr(runner_mod, "_write_mmcif_source_residue_map", _fake_map)


# ---------------------------------------------------------------------------
# 1. Batch manifest contract & build_cli_commands --batch-size tests (R13)
# ---------------------------------------------------------------------------


def test_batch_manifest_contract_and_cli_batch_size():
    assert BATCH_CONTRACT == "bms.pytorch_frustratometer.batch.v1"
    assert BATCH_RESULT_CONTRACT == "bms.pytorch_frustratometer.batch_result.v1"

    manifest = normalize_batch_manifest({
        "contract": BATCH_CONTRACT,
        "settings": {"modes": ["singleresidue", "mutational"]},
        "items": [
            {
                "candidate_id": "cand_01",
                "request_path": "items/000_cand_01/prepared_request.json",
                "input_path": "items/000_cand_01/1UBQ.pdb",
                "output_root": "frustratometer_candidates/cand_01",
                "candidate_meta": {"candidate_id": "cand_01", "rank": 1},
                "receipt_out": "candidate_receipts/receipt_000_cand_01.json",
            }
        ],
        "metadata": {"parent_job_id": "job-1"},
    })
    assert manifest["contract"] == BATCH_CONTRACT
    assert manifest["settings"] == normalize_settings({})
    assert manifest["items"][0]["candidate_id"] == "cand_01"
    assert manifest["metadata"] == {"parent_job_id": "job-1"}

    # Reject wrong contract, empty items, duplicate IDs, traversal IDs, missing paths
    with pytest.raises(ValueError, match="contract"):
        normalize_batch_manifest({"contract": CONTRACT, "settings": {}, "items": []})
    with pytest.raises(ValueError, match="non-empty"):
        normalize_batch_manifest({"contract": BATCH_CONTRACT, "settings": {}, "items": []})
    with pytest.raises(ValueError, match="Duplicate candidate_id"):
        normalize_batch_manifest({
            "contract": BATCH_CONTRACT,
            "settings": {},
            "items": [
                {"candidate_id": "dup", "request_path": "r1", "input_path": "i1", "output_root": "o1"},
                {"candidate_id": "dup", "request_path": "r2", "input_path": "i2", "output_root": "o2"},
            ],
        })
    for bad_id in ("", "  ", ".", "..", "../escape", "a/b", "a\\b", "foo..bar", "bad id"):
        with pytest.raises(ValueError, match="candidate_id"):
            normalize_batch_manifest({
                "contract": BATCH_CONTRACT,
                "settings": {},
                "items": [
                    {"candidate_id": bad_id, "request_path": "r", "input_path": "i", "output_root": "o"},
                ],
            })
    with pytest.raises(ValueError, match="request_path"):
        normalize_batch_manifest({
            "contract": BATCH_CONTRACT,
            "settings": {},
            "items": [
                {"candidate_id": "c1", "request_path": "", "input_path": "i", "output_root": "o"},
            ],
        })

    # build_cli_commands backward-compatibility vs explicit batch_size
    settings = normalize_settings({})
    single_cmds = build_cli_commands("/in/1UBQ.pdb", ["/tmp/p1", "/tmp/p2"], settings)
    assert all("--batch-size" not in c["argv"] for c in single_cmds)

    batch_cmds = build_cli_commands("/in/dir", ["/tmp/p1", "/tmp/p2"], settings, batch_size=1)
    for c in batch_cmds:
        idx = c["argv"].index("--batch-size")
        assert c["argv"][idx + 1] == "1"

    batch_cmds_4 = build_cli_commands("/in/dir", ["/tmp/p1", "/tmp/p2"], settings, batch_size=4)
    assert all(c["argv"][c["argv"].index("--batch-size") + 1] == "4" for c in batch_cmds_4)

    for bad_bs in (0, -1, True):
        with pytest.raises(ValueError, match="batch_size"):
            build_cli_commands("/in/dir", ["/tmp/p1", "/tmp/p2"], settings, batch_size=bad_bs)


# ---------------------------------------------------------------------------
# 2. 5-structure batch: 2 CLI passes + parity vs single-structure (C13a, C13b, C13d)
# ---------------------------------------------------------------------------


def test_five_structure_batch_executes_two_cli_passes_and_matches_single_structure(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
):
    _stub_mmcif_source_map(monkeypatch)
    settings = normalize_settings({})

    src_1ubq_pdb = REAL_1UBQ_DIR / "pdb" / "1UBQ.done" / "FrustrationData" / "1UBQ.pdb"
    src_gapped_pdb = GAPPED_MULTICHAIN_DIR / "source_structures" / "gapped_multichain.pdb"
    src_gapped_cif = GAPPED_MULTICHAIN_DIR / "source_structures" / "gapped_multichain.cif"

    inputs_dir = tmp_path / "inputs"
    inputs_dir.mkdir()
    p_ubq = inputs_dir / "real_1ubq_a.pdb"
    p_gap_pdb = inputs_dir / "gapped_b.pdb"
    p_gap_cif = inputs_dir / "gapped_c.cif"
    p_extra_1 = inputs_dir / "design_d.pdb"
    p_extra_2 = inputs_dir / "design_e.cif"
    shutil.copy2(src_1ubq_pdb, p_ubq)
    shutil.copy2(src_gapped_pdb, p_gap_pdb)
    shutil.copy2(src_gapped_cif, p_gap_cif)
    shutil.copy2(src_1ubq_pdb, p_extra_1)
    shutil.copy2(src_gapped_cif, p_extra_2)

    ubq_pdb_fd = REAL_1UBQ_DIR / "pdb" / "1UBQ.done" / "FrustrationData"
    gap_pdb_fd = GAPPED_MULTICHAIN_DIR / "pdb" / DIRECTORY / "gapped_multichain.done" / "FrustrationData"
    gap_cif_fd = GAPPED_MULTICHAIN_DIR / "cif" / DIRECTORY / "gapped_multichain.done" / "FrustrationData"

    stub_cli, cli_log = _make_stub_frustratometer_cli(
        tmp_path,
        fixture_map={
            "real_1ubq_a.pdb": (ubq_pdb_fd, "1UBQ.pdb"),
            "gapped_b.pdb": (gap_pdb_fd, "gapped_multichain.pdb"),
            "gapped_c.cif": (gap_cif_fd, "gapped_multichain.cif"),
            "design_d.pdb": (ubq_pdb_fd, "1UBQ.pdb"),
            "design_e.cif": (gap_cif_fd, "gapped_multichain.cif"),
        },
        default_fixture=(ubq_pdb_fd, "1UBQ.pdb"),
    )

    batch_dir = tmp_path / "batch_run"
    batch_dir.mkdir()
    manifest_items = []
    candidates = [
        ("cand_ubq", p_ubq),
        ("cand_gap_pdb", p_gap_pdb),
        ("cand_gap_cif", p_gap_cif),
        ("cand_d", p_extra_1),
        ("cand_e", p_extra_2),
    ]
    for idx, (cid, struct_path) in enumerate(candidates):
        req_path = batch_dir / "requests" / f"{cid}.json"
        _write_request(req_path, struct_path, settings)
        manifest_items.append({
            "candidate_id": cid,
            "request_path": str(req_path),
            "input_path": str(struct_path),
            "output_root": f"frustratometer_candidates/{cid}",
            "receipt_out": f"candidate_receipts/receipt_{idx:03d}_{cid}.json",
            "candidate_meta": {"candidate_id": cid, "ordinal": idx},
        })

    manifest_path = batch_dir / "batch_manifest.json"
    manifest_path.write_text(
        json.dumps({"contract": BATCH_CONTRACT, "settings": settings, "items": manifest_items}, indent=2),
        encoding="utf-8",
    )
    batch_receipt_path = batch_dir / "batch_receipt.json"

    receipt = runner_mod.run_frustratometer_batch(
        manifest_path,
        executable=str(stub_cli),
        accelerator="cpu",
        devices="1",
        num_workers=0,
        batch_size=1,
        batch_receipt_out=batch_receipt_path,
    )

    # C13(a): 5 unique structures -> 1 sub-batch -> exactly 2 CLI passes (1 container!)
    cli_calls = [json.loads(line) for line in cli_log.read_text(encoding="utf-8").splitlines()]
    assert len(cli_calls) == 2
    assert all(call["is_dir"] is True for call in cli_calls)
    assert all(call["batch_size"] == "1" for call in cli_calls)
    assert cli_calls[0]["modes"] == ["singleresidue"] and cli_calls[0]["dmfs"] is True and cli_calls[0]["no_pdb_write"] is False
    assert cli_calls[1]["modes"] == ["mutational"] and cli_calls[1]["dmfs"] is False and cli_calls[1]["no_pdb_write"] is True
    assert len(cli_calls[0]["files"]) == 5

    assert receipt["contract"] == BATCH_RESULT_CONTRACT
    assert receipt["status"] == "completed"
    assert receipt["item_count"] == 5
    assert receipt["completed_count"] == 5
    assert receipt["failed_count"] == 0
    assert receipt["subbatch_count"] == 1
    assert receipt["cli_pass_count"] == 2
    assert json.loads(batch_receipt_path.read_text(encoding="utf-8")) == receipt

    # C13(b) & C13(d): Compare batch outputs against single-structure runs + reader parity
    for cid, struct_path in candidates[:3]:
        single_out = tmp_path / f"single_{cid}"
        single_req = batch_dir / "requests" / f"{cid}.json"
        single_receipt = runner_mod.run_frustratometer(
            single_req,
            struct_path,
            single_out,
            executable=str(stub_cli),
            accelerator="cpu",
            devices="1",
            num_workers=0,
        )
        batch_out = batch_dir / "frustratometer_candidates" / cid

        # Both must pass read_frustratometer_result and reader.read_summary/read_residues cleanly
        single_parsed = frustra_jobs.read_frustratometer_result(single_out)
        batch_parsed = frustra_jobs.read_frustratometer_result(batch_out)
        assert batch_parsed["receipt"]["contract"] == RESULT_CONTRACT
        for key in ("contract", "model_id", "settings", "source", "done_dir", "frustration_data_dir", "source_residue_map", "artifacts"):
            assert batch_parsed["receipt"][key] == single_parsed["receipt"][key]
        b_sum = {k: v for k, v in batch_parsed["summary"].items() if k not in {"passes", "artifacts"}}
        s_sum = {k: v for k, v in single_parsed["summary"].items() if k not in {"passes", "artifacts"}}
        assert b_sum == s_sum
        b_art = [a for a in batch_parsed["summary"]["artifacts"] if a["relative_path"] != "run_receipt.json"]
        s_art = [a for a in single_parsed["summary"]["artifacts"] if a["relative_path"] != "run_receipt.json"]
        assert b_art == s_art
        b_pass_shape = [(x["pass_index"], x["modes"], x["dmfs"], x["no_pdb_write"]) for x in batch_parsed["summary"]["passes"]]
        s_pass_shape = [(x["pass_index"], x["modes"], x["dmfs"], x["no_pdb_write"]) for x in single_parsed["summary"]["passes"]]
        assert b_pass_shape == s_pass_shape
        assert frustra_reader.read_residues(batch_out / DIRECTORY) == frustra_reader.read_residues(single_out / DIRECTORY)

        # Byte-for-byte comparison of every produced FrustrationData file and source_residue_map.tsv
        for rel in single_receipt["artifacts"]:
            b_file = batch_out / DIRECTORY / rel
            s_file = single_out / DIRECTORY / rel
            assert b_file.read_bytes() == s_file.read_bytes(), f"Mismatch in {cid}:{rel}"

    # Verify mmCIF candidates produced source_residue_map.tsv and PDB candidates did not
    assert (batch_dir / "frustratometer_candidates" / "cand_gap_cif" / DIRECTORY / "source_residue_map.tsv").is_file()
    assert not (batch_dir / "frustratometer_candidates" / "cand_ubq" / DIRECTORY / "source_residue_map.tsv").exists()


# ---------------------------------------------------------------------------
# 3. Duplicate-stem collision-free sub-batching (C13c)
# ---------------------------------------------------------------------------


def test_duplicate_stems_partition_into_minimum_subbatches_without_renaming(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
):
    _stub_mmcif_source_map(monkeypatch)
    settings = normalize_settings({})
    src_pdb = GAPPED_MULTICHAIN_DIR / "source_structures" / "gapped_multichain.pdb"
    src_cif = GAPPED_MULTICHAIN_DIR / "source_structures" / "gapped_multichain.cif"
    gap_pdb_fd = GAPPED_MULTICHAIN_DIR / "pdb" / DIRECTORY / "gapped_multichain.done" / "FrustrationData"
    gap_cif_fd = GAPPED_MULTICHAIN_DIR / "cif" / DIRECTORY / "gapped_multichain.done" / "FrustrationData"

    # 3 candidates share stem "model_0" (two .pdb + one .cif), plus 2 unique stems -> 3 sub-batches
    specs = [
        ("c_dup_1", "model_0.pdb", src_pdb),
        ("c_uniq_1", "model_1.pdb", src_pdb),
        ("c_dup_2", "model_0.cif", src_cif),
        ("c_uniq_2", "model_2.pdb", src_pdb),
        ("c_dup_3", "model_0.pdb", src_pdb),
    ]
    stub_cli, cli_log = _make_stub_frustratometer_cli(
        tmp_path,
        fixture_map={
            "model_0.pdb": (gap_pdb_fd, "gapped_multichain.pdb"),
            "model_1.pdb": (gap_pdb_fd, "gapped_multichain.pdb"),
            "model_2.pdb": (gap_pdb_fd, "gapped_multichain.pdb"),
            "model_0.cif": (gap_cif_fd, "gapped_multichain.cif"),
        },
        default_fixture=(gap_pdb_fd, "gapped_multichain.pdb"),
    )

    batch_dir = tmp_path / "dup_batch"
    manifest_items = []
    for idx, (cid, fname, src_file) in enumerate(specs):
        idir = batch_dir / "in" / cid
        idir.mkdir(parents=True)
        dest = idir / fname
        shutil.copy2(src_file, dest)
        req_path = idir / "prepared_request.json"
        _write_request(req_path, dest, settings)
        manifest_items.append({
            "candidate_id": cid,
            "request_path": str(req_path.relative_to(batch_dir)),
            "input_path": str(dest.relative_to(batch_dir)),
            "output_root": f"frustratometer_candidates/{cid}",
            "receipt_out": f"candidate_receipts/receipt_{idx:03d}_{cid}.json",
        })

    manifest_path = batch_dir / "batch_manifest.json"
    manifest_path.write_text(
        json.dumps({"contract": BATCH_CONTRACT, "settings": settings, "items": manifest_items}, indent=2),
        encoding="utf-8",
    )

    receipt = runner_mod.run_frustratometer_batch(
        manifest_path,
        executable=str(stub_cli),
        accelerator="cpu",
        devices="1",
        num_workers=0,
    )
    assert receipt["subbatch_count"] == 3
    assert receipt["cli_pass_count"] == 6
    assert [sb["candidate_ids"] for sb in receipt["subbatches"]] == [
        ["c_dup_1", "c_uniq_1", "c_uniq_2"],
        ["c_dup_2"],
        ["c_dup_3"],
    ]

    cli_calls = [json.loads(line) for line in cli_log.read_text(encoding="utf-8").splitlines()]
    assert len(cli_calls) == 6
    # All 3 duplicate-stem candidates retain their original `model_0.done` naming without renaming
    for cid, expected_stem, expect_cif in (
        ("c_dup_1", "model_0", False),
        ("c_dup_2", "model_0", True),
        ("c_dup_3", "model_0", False),
        ("c_uniq_1", "model_1", False),
        ("c_uniq_2", "model_2", False),
    ):
        parsed = frustra_jobs.read_frustratometer_result(batch_dir / "frustratometer_candidates" / cid)
        assert parsed["receipt"]["done_dir"] == f"{expected_stem}.done"
        assert (parsed["receipt"]["source_residue_map"] == "source_residue_map.tsv") is expect_cif


# ---------------------------------------------------------------------------
# 4. Failure isolation & fail-fast manifest validation (R13)
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("failure_mode", ["cli_crash", "missing_output"])
def test_batch_failure_isolation_recovers_valid_siblings_and_reports_offending_candidate(
    tmp_path: Path,
    failure_mode: str,
):
    settings = normalize_settings({})
    src_pdb = GAPPED_MULTICHAIN_DIR / "source_structures" / "gapped_multichain.pdb"
    gap_pdb_fd = GAPPED_MULTICHAIN_DIR / "pdb" / DIRECTORY / "gapped_multichain.done" / "FrustrationData"

    stub_cli, _ = _make_stub_frustratometer_cli(
        tmp_path,
        fixture_map={},
        default_fixture=(gap_pdb_fd, "gapped_multichain.pdb"),
        fail_stems={"bad_struct"} if failure_mode == "cli_crash" else set(),
        omit_stems={"bad_struct"} if failure_mode == "missing_output" else set(),
    )

    batch_dir = tmp_path / f"iso_{failure_mode}"
    manifest_items = []
    for idx, (cid, fname) in enumerate([
        ("cand_ok_1", "ok_one.pdb"),
        ("cand_bad", "bad_struct.pdb"),
        ("cand_ok_2", "ok_two.pdb"),
    ]):
        idir = batch_dir / "in" / cid
        idir.mkdir(parents=True)
        dest = idir / fname
        shutil.copy2(src_pdb, dest)
        req_path = idir / "prepared_request.json"
        _write_request(req_path, dest, settings)
        manifest_items.append({
            "candidate_id": cid,
            "request_path": str(req_path.relative_to(batch_dir)),
            "input_path": str(dest.relative_to(batch_dir)),
            "output_root": f"frustratometer_candidates/{cid}",
            "receipt_out": f"candidate_receipts/receipt_{idx:03d}_{cid}.json",
        })

    manifest_path = batch_dir / "batch_manifest.json"
    manifest_path.write_text(
        json.dumps({"contract": BATCH_CONTRACT, "settings": settings, "items": manifest_items}, indent=2),
        encoding="utf-8",
    )
    batch_receipt_path = batch_dir / "batch_receipt.json"

    with pytest.raises(RuntimeError, match="cand_bad"):
        runner_mod.run_frustratometer_batch(
            manifest_path,
            executable=str(stub_cli),
            accelerator="cpu",
            devices="1",
            num_workers=0,
            batch_receipt_out=batch_receipt_path,
        )

    # Valid siblings succeeded cleanly via isolation without corruption
    for ok_cid in ("cand_ok_1", "cand_ok_2"):
        parsed = frustra_jobs.read_frustratometer_result(batch_dir / "frustratometer_candidates" / ok_cid)
        assert parsed["receipt"]["contract"] == RESULT_CONTRACT
        assert parsed["summary"]["model_id"] == MODEL_ID

    # Offending candidate left no corrupt output dir or receipt behind
    assert not (batch_dir / "frustratometer_candidates" / "cand_bad" / DIRECTORY).exists()
    assert not (batch_dir / "candidate_receipts" / "receipt_001_cand_bad.json").exists()

    batch_receipt = json.loads(batch_receipt_path.read_text(encoding="utf-8"))
    assert batch_receipt["status"] == "failed"
    assert batch_receipt["completed_count"] == 2
    assert batch_receipt["failed_count"] == 1
    assert batch_receipt["subbatches"][0]["isolated_fallback"] is True
    by_cid = {row["candidate_id"]: row for row in batch_receipt["items"]}
    assert by_cid["cand_bad"]["status"] == "failed" and by_cid["cand_bad"]["error"]
    assert by_cid["cand_ok_1"]["status"] == "completed"
    assert by_cid["cand_ok_2"]["status"] == "completed"


def test_batch_fails_fast_on_sha256_or_settings_mismatch(tmp_path: Path):
    src_pdb = GAPPED_MULTICHAIN_DIR / "source_structures" / "gapped_multichain.pdb"
    gap_pdb_fd = GAPPED_MULTICHAIN_DIR / "pdb" / DIRECTORY / "gapped_multichain.done" / "FrustrationData"
    stub_cli, cli_log = _make_stub_frustratometer_cli(
        tmp_path, fixture_map={}, default_fixture=(gap_pdb_fd, "gapped_multichain.pdb")
    )

    # Case 1: SHA-256 mismatch fails before invoking CLI
    d1 = tmp_path / "bad_sha"
    d1.mkdir()
    struct = d1 / "s1.pdb"
    shutil.copy2(src_pdb, struct)
    req = d1 / "req.json"
    _write_request(req, struct, {}, sha_override="0" * 64)
    m1 = d1 / "batch_manifest.json"
    m1.write_text(
        json.dumps({
            "contract": BATCH_CONTRACT,
            "settings": normalize_settings({}),
            "items": [{"candidate_id": "c1", "request_path": "req.json", "input_path": "s1.pdb", "output_root": "out/c1"}],
        }),
        encoding="utf-8",
    )
    with pytest.raises(ValueError, match="sha256"):
        runner_mod.run_frustratometer_batch(m1, executable=str(stub_cli))
    assert not cli_log.exists()

    # Case 2: Request settings differ from batch manifest settings
    d2 = tmp_path / "bad_settings"
    d2.mkdir()
    struct2 = d2 / "s2.pdb"
    shutil.copy2(src_pdb, struct2)
    req2 = d2 / "req.json"
    _write_request(req2, struct2, {"modes": ["singleresidue"], "singleresidue_scan": False})
    m2 = d2 / "batch_manifest.json"
    m2.write_text(
        json.dumps({
            "contract": BATCH_CONTRACT,
            "settings": normalize_settings({}),
            "items": [{"candidate_id": "c2", "request_path": "req.json", "input_path": "s2.pdb", "output_root": "out/c2"}],
        }),
        encoding="utf-8",
    )
    with pytest.raises(ValueError, match="settings differ"):
        runner_mod.run_frustratometer_batch(m2, executable=str(stub_cli))
    assert not cli_log.exists()


def test_run_frustratometer_cli_supports_both_single_and_batch_modes(tmp_path: Path):
    settings = normalize_settings({})
    src_pdb = GAPPED_MULTICHAIN_DIR / "source_structures" / "gapped_multichain.pdb"
    gap_pdb_fd = GAPPED_MULTICHAIN_DIR / "pdb" / DIRECTORY / "gapped_multichain.done" / "FrustrationData"
    stub_cli, _ = _make_stub_frustratometer_cli(
        tmp_path, fixture_map={}, default_fixture=(gap_pdb_fd, "gapped_multichain.pdb")
    )

    struct = tmp_path / "s.pdb"
    shutil.copy2(src_pdb, struct)
    req = tmp_path / "req.json"
    _write_request(req, struct, settings)

    # Single-structure CLI mode unchanged
    single_out = tmp_path / "single_cli_out"
    assert runner_mod.main([
        "--request", str(req),
        "--input", str(struct),
        "--out", str(single_out),
        "--executable", str(stub_cli),
        "--accelerator", "cpu",
    ]) == 0
    assert (single_out / DIRECTORY / "run_receipt.json").is_file()

    # Batch CLI mode
    manifest_path = tmp_path / "batch_manifest.json"
    manifest_path.write_text(
        json.dumps({
            "contract": BATCH_CONTRACT,
            "settings": settings,
            "items": [{
                "candidate_id": "cli_cand",
                "request_path": str(req),
                "input_path": str(struct),
                "output_root": str(tmp_path / "batch_cli_out" / "cli_cand"),
            }],
        }),
        encoding="utf-8",
    )
    batch_receipt = tmp_path / "cli_batch_receipt.json"
    assert runner_mod.main([
        "--batch-manifest", str(manifest_path),
        "--batch-receipt-out", str(batch_receipt),
        "--executable", str(stub_cli),
        "--accelerator", "cpu",
    ]) == 0
    assert json.loads(batch_receipt.read_text(encoding="utf-8"))["status"] == "completed"

    # Reject conflicting flags
    with pytest.raises(SystemExit):
        runner_mod.main(["--batch-manifest", str(manifest_path), "--request", str(req)])


# ---------------------------------------------------------------------------
# 5. Remote parent fan-out batching + API candidate readback (R14 / C14)
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_remote_parent_fanout_batch_prep_run_finalize_and_api_readback(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
):
    _stub_mmcif_source_map(monkeypatch)
    src_pdb = GAPPED_MULTICHAIN_DIR / "source_structures" / "gapped_multichain.pdb"
    src_cif = GAPPED_MULTICHAIN_DIR / "source_structures" / "gapped_multichain.cif"
    gap_pdb_fd = GAPPED_MULTICHAIN_DIR / "pdb" / DIRECTORY / "gapped_multichain.done" / "FrustrationData"
    gap_cif_fd = GAPPED_MULTICHAIN_DIR / "cif" / DIRECTORY / "gapped_multichain.done" / "FrustrationData"

    custom_settings = normalize_settings({
        "modes": ["singleresidue", "mutational"],
        "singleresidue_scan": True,
        "mutational_contact_scan": False,
        "min_seq_sep": 4,
    })
    settings_b64 = base64.b64encode(json.dumps(custom_settings).encode("utf-8")).decode("ascii")

    # Stage 5 candidates exactly like StageFrustratometerParentCandidate
    staged_root = tmp_path / "staged"
    staged_dirs: list[str] = []
    candidate_specs = [
        ("cand_01", "pred_1.pdb", src_pdb),
        ("cand_02", "pred_2.pdb", src_pdb),
        ("cand_03", "pred_3.cif", src_cif),
        ("cand_04", "pred_4.pdb", src_pdb),
        ("cand_05", "pred_5.cif", src_cif),
    ]
    for cid, fname, src_file in candidate_specs:
        cdir = staged_root / f"candidate_{cid}"
        cdir.mkdir(parents=True)
        shutil.copy2(src_file, cdir / fname)
        (cdir / "candidate_meta.json").write_text(
            json.dumps({"candidate_id": cid, "parent_job_id": "parent-job-remote-5"}),
            encoding="utf-8",
        )
        staged_dirs.append(str(cdir))

    # Step 1: prepare-remote-batch
    work_out = tmp_path / "batch_work"
    assert fanout_mod.main([
        "--mode", "prepare-remote-batch",
        "--parent-job-id", "parent-job-remote-5",
        "--parent-workflow-id", "structure_prediction",
        "--settings-base64", settings_b64,
        "--work-out", str(work_out),
        "--candidate-dirs", *staged_dirs,
    ]) == 0
    manifest_file = work_out / "batch_manifest.json"
    manifest = json.loads(manifest_file.read_text(encoding="utf-8"))
    assert manifest["contract"] == BATCH_CONTRACT
    assert len(manifest["items"]) == 5

    # Step 2: RunPyTorchFrustratometerBatch (single container, 2 CLI passes for 5 unique stems)
    stub_cli, cli_log = _make_stub_frustratometer_cli(
        tmp_path,
        fixture_map={
            "pred_3.cif": (gap_cif_fd, "gapped_multichain.cif"),
            "pred_5.cif": (gap_cif_fd, "gapped_multichain.cif"),
        },
        default_fixture=(gap_pdb_fd, "gapped_multichain.pdb"),
    )
    batch_receipt_file = work_out / "batch_receipt.json"
    assert runner_mod.main([
        "--batch-manifest", str(manifest_file),
        "--batch-receipt-out", str(batch_receipt_file),
        "--executable", str(stub_cli),
        "--accelerator", "cpu",
    ]) == 0
    cli_calls = [json.loads(line) for line in cli_log.read_text(encoding="utf-8").splitlines()]
    assert len(cli_calls) == 2

    # Step 3: FinalizeRemoteFrustratometerParent
    cand_receipts = sorted(str(p) for p in (work_out / "candidate_receipts").glob("*.json"))
    assert len(cand_receipts) == 5
    pub_out_dir = tmp_path / "published_parent"
    pub_out_dir.mkdir()
    shutil.copytree(work_out / "frustratometer_candidates", pub_out_dir / "frustratometer_candidates")
    parent_receipt_path = pub_out_dir / "frustratometer_parent_receipt.json"
    assert fanout_mod.main([
        "--mode", "finalize-remote",
        "--parent-job-id", "parent-job-remote-5",
        "--parent-workflow-id", "structure_prediction",
        "--settings-base64", settings_b64,
        "--receipt-out", str(parent_receipt_path),
        "--candidate-receipts", *cand_receipts,
    ]) == 0

    parent_receipt = json.loads(parent_receipt_path.read_text(encoding="utf-8"))
    assert parent_receipt["schema_name"] == "bms_frustratometer_parent_receipt"
    assert parent_receipt["schema_version"] == 1
    assert parent_receipt["execution_mode"] == "remote"
    assert parent_receipt["candidate_count"] == 5

    # Step 4: Verify API list_published_candidates & load_frustratometer_job_output_root
    monkeypatch.setenv("BMS_DATA", str(tmp_path))
    monkeypatch.setenv("BMS_RESULTS_DIR", str(tmp_path))
    engine = create_async_engine("sqlite+aiosqlite:///:memory:")
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    session_factory = async_sessionmaker(engine, expire_on_commit=False)
    try:
        async with session_factory() as session:
            parent_job = Job(
                id="parent-job-remote-5",
                name="Remote Batched Parent",
                model_id="boltz2",
                mode="predict",
                status="completed",
                params={"run_frustratometer": True, "frustratometer_settings": custom_settings},
                output_dir=str(pub_out_dir),
            )
            session.add(parent_job)
            await session.commit()

            listed = await frustra_jobs.list_published_candidates(session, "parent-job-remote-5")
            assert listed["job_id"] == "parent-job-remote-5"
            assert [c["candidate_id"] for c in listed["candidates"]] == [
                "cand_01", "cand_02", "cand_03", "cand_04", "cand_05"
            ]
            assert all(c["status"] == "completed" for c in listed["candidates"])

            for cid, _, _ in candidate_specs:
                resolved_job, cand_root = await frustra_jobs.load_frustratometer_job_output_root(
                    session, "parent-job-remote-5", candidate_id=cid
                )
                assert resolved_job.id == "parent-job-remote-5"
                parsed = frustra_jobs.read_frustratometer_result(cand_root)
                assert parsed["receipt"]["contract"] == RESULT_CONTRACT
                assert parsed["receipt"]["settings"] == custom_settings
                assert parsed["summary"]["model_id"] == MODEL_ID
    finally:
        await engine.dispose()


# ---------------------------------------------------------------------------
# 6. Nextflow module wiring & D3 guardrail tests (R14 / D3)
# ---------------------------------------------------------------------------


def test_nextflow_modules_wire_remote_batch_and_preserve_local_fanout():
    frustra_nf = (REPO_ROOT / "modules" / "frustratometer.nf").read_text(encoding="utf-8")
    parent_nf = (REPO_ROOT / "modules" / "frustratometer_parent.nf").read_text(encoding="utf-8")

    # Single-structure & single-candidate processes remain intact
    assert "process RunPyTorchFrustratometer {" in frustra_nf
    assert "process RunPyTorchFrustratometerCandidate {" in frustra_nf
    assert "process RunPyTorchFrustratometerBatch {" in frustra_nf
    assert "publishDir \"${params.out_dir}\", mode: 'copy', pattern: 'frustratometer_candidates/*'" in frustra_nf
    assert "--batch-manifest batch_manifest.json --batch-receipt-out batch_receipt.json" in frustra_nf

    # Remote parent fan-out uses batch prep + single-container batch; local stays untouched
    assert "process PrepareRemoteFrustratometerBatch {" in parent_nf
    assert "process SubmitAndWaitFrustratometerChildren {" in parent_nf
    assert "PrepareRemoteFrustratometerBatch(" in parent_nf
    assert "RunPyTorchFrustratometerBatch(PrepareRemoteFrustratometerBatch.out.batch_input)" in parent_nf
    assert "RunPyTorchFrustratometerBatch.out.candidate_receipts" in parent_nf
    assert "FinalizeRemoteFrustratometerParent(" in parent_nf
    assert "SubmitAndWaitFrustratometerChildren(" in parent_nf


# ---------------------------------------------------------------------------
# 7. Cohort batch manifest helper in jobs.py (R14)
# ---------------------------------------------------------------------------


def test_jobs_prepare_batch_manifest_roundtrip_and_containment(tmp_path: Path):
    src_pdb = GAPPED_MULTICHAIN_DIR / "source_structures" / "gapped_multichain.pdb"
    gap_pdb_fd = GAPPED_MULTICHAIN_DIR / "pdb" / DIRECTORY / "gapped_multichain.done" / "FrustrationData"
    stub_cli, cli_log = _make_stub_frustratometer_cli(
        tmp_path, fixture_map={}, default_fixture=(gap_pdb_fd, "gapped_multichain.pdb")
    )

    allowed = tmp_path / "allowed"
    allowed.mkdir()
    outside = tmp_path / "outside.pdb"
    shutil.copy2(src_pdb, outside)

    s1 = allowed / "cohort_1.pdb"
    s2 = allowed / "cohort_2.pdb"
    s3 = allowed / "cohort_3.pdb"
    for target in (s1, s2, s3):
        shutil.copy2(src_pdb, target)

    # Reject path escaping allowed roots
    with pytest.raises(ValueError):
        frustra_jobs.prepare_batch_manifest(
            [{"candidate_id": "esc", "target_pdb": str(outside)}],
            {},
            allowed / "bad_batch",
            allowed_roots=[allowed],
        )
    assert not (allowed / "bad_batch").exists()

    # Reject duplicate candidate IDs before writing directory
    with pytest.raises(ValueError, match="Duplicate candidate_id"):
        frustra_jobs.prepare_batch_manifest(
            [
                {"candidate_id": "dup", "target_pdb": str(s1)},
                {"candidate_id": "dup", "target_pdb": str(s2)},
            ],
            {},
            allowed / "dup_batch",
            allowed_roots=[allowed],
        )
    assert not (allowed / "dup_batch").exists()

    # Valid cohort preparation + single-container execution + native reader verification
    batch_dir = allowed / "cohort_batch"
    prepared = frustra_jobs.prepare_batch_manifest(
        [
            {"candidate_id": "m1", "target_pdb": str(s1), "candidate_meta": {"rank": 1}},
            {"candidate_id": "m2", "target_pdb": str(s2), "candidate_meta": {"rank": 2}},
            {"candidate_id": "m3", "target_pdb": str(s3), "candidate_meta": {"rank": 3}},
        ],
        {"modes": ["singleresidue", "mutational"]},
        batch_dir,
        allowed_roots=[allowed],
        parent_job_id="cohort-job-1",
    )
    manifest_path = Path(prepared["manifest_path"])
    assert manifest_path.is_file()
    assert not (manifest_path.stat().st_mode & 0o222)  # immutable 0o444

    receipt = runner_mod.run_frustratometer_batch(
        manifest_path,
        executable=str(stub_cli),
        accelerator="cpu",
    )
    assert receipt["status"] == "completed"
    assert receipt["item_count"] == 3
    assert receipt["subbatch_count"] == 1
    assert receipt["cli_pass_count"] == 2
    assert len(cli_log.read_text(encoding="utf-8").splitlines()) == 2

    for cid in ("m1", "m2", "m3"):
        parsed = frustra_jobs.read_frustratometer_result(batch_dir / "frustratometer_candidates" / cid)
        assert parsed["receipt"]["contract"] == RESULT_CONTRACT
        assert parsed["summary"]["model_id"] == MODEL_ID
