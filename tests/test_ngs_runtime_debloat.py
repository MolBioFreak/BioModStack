from __future__ import annotations

import gzip
import importlib.util
import json
import struct
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def _load_script(rel: str, name: str):
    spec = importlib.util.spec_from_file_location(name, ROOT / rel)
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    sys.modules[name] = mod
    spec.loader.exec_module(mod)
    return mod


def test_f29_single_invocation_and_skip_image_hash_in_modules() -> None:
    clone_nf = (ROOT / "modules/ngs/clone_validation.nf").read_text(encoding="utf-8")
    assert "--skip-image-hash" in clone_nf
    assert "--emit-container-config wf-clone-container.config" in clone_nf
    assert "--resolve" not in clone_nf
    assert clone_nf.count("${apiPython} ${validator}") == 1

    epi_nf = (ROOT / "modules/ngs/epi2me_workflow.nf").read_text(encoding="utf-8")
    assert "--emit-container-config epi2me-container.config" in epi_nf
    assert "--resolve" not in epi_nf
    assert epi_nf.count("${apiPython} ${validator}") == 1


def test_f30_validate_clone_input_model_is_header_only_non_gating(tmp_path: Path) -> None:
    mod = _load_script("scripts/validate_clone_input_model.py", "validate_clone_input_model_s6")
    bam = tmp_path / "sample.bam"
    header = (
        b"@HD\tVN:1.6\tSO:coordinate\n"
        b"@RG\tID:rg1\tDS:runid=r1 basecall_model=dna_r10.4.1_e8.2_400bps_sup@v5.2.0\n"
        b"@RG\tID:rg1\tDS:duplicate_rg_id_should_not_exit_2\n"
        b"@RG\tDS:missing_id_should_not_exit_2\n"
    )
    with gzip.open(bam, "wb") as gz:
        gz.write(b"BAM" + bytes([1]) + struct.pack("<I", len(header)) + header + struct.pack("<I", 0))

    out_json = tmp_path / "input_model_provenance.json"
    rc = mod.main([
        "--bam", str(bam),
        "--expected-model", "dna_r10.4.1_e8.2_400bps_sup@v5.2.0",
        "--output", str(out_json),
    ])
    assert rc == 0
    payload = json.loads(out_json.read_text(encoding="utf-8"))
    assert payload["status"] == "valid"
    assert payload["header_only"] is True
    assert payload["observed_models"] == ["dna_r10.4.1_e8.2_400bps_sup@v5.2.0"]
    assert "duplicate_rg_id:rg1" in payload["warnings"]
    assert "blank_rg_id_ignored" in payload["warnings"]
    assert "source_bam_sha256" not in payload
    assert payload["source_bam_bytes"] == bam.stat().st_size


def test_f31_dead_finalize_small_igv_report_removed() -> None:
    assert not (ROOT / "scripts/finalize_small_igv_report.py").exists()
