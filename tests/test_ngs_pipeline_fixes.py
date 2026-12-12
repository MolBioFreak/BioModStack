from __future__ import annotations

import datetime
import gzip
import importlib.util
import json
import stat
import struct
import subprocess
import sys
import uuid
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]


def _load_script(rel: str, name: str):
    spec = importlib.util.spec_from_file_location(name, ROOT / rel)
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    sys.modules[name] = mod
    spec.loader.exec_module(mod)
    return mod


def _extract_between(text: str, start_marker: str, end_marker: str) -> str:
    s_idx = text.index(start_marker) + len(start_marker)
    e_idx = text.index(end_marker, s_idx)
    return text[s_idx:e_idx]


def _unescape_nf(src: str) -> str:
    bs = chr(92)
    return (
        src.replace(bs * 2 + "t", bs + "t")
        .replace(bs * 2 + "n", bs + "n")
        .replace(bs * 2 + ".", bs + ".")
        .replace(bs + "$", "$")
    )


def test_f14_validate_modified_base_bam_handles_multimod_legacy_implicit_and_unmapped() -> None:
    nf = (ROOT / "modules/ngs/modkit_pileup.nf").read_text(encoding="utf-8")
    assert "samtools view -F 4" in nf
    assert "samtools idxstats" in nf
    assert "ln -sf" in nf

    bs = chr(92)
    start_m = "tagged_records=" + bs + "$(samtools view -F 4 \"${bam}\" | awk -F '" + bs * 2 + "t' '"
    end_m = "\n    ')"
    awk_raw = _extract_between(nf, start_m, end_m)
    awk_src = _unescape_nf(awk_raw)

    sam_rows = "\n".join([
        "r_multimod\t0\tchr1\t10\t60\t10M\t*\t0\t0\tACGTACGTAC\tIIIIIIIIII\tMM:Z:C+h?;C+m?,5,12;\tML:B:C,240,12",
        "r_legacy\t0\tchr1\t20\t60\t10M\t*\t0\t0\tACGTACGTAC\tIIIIIIIIII\tMm:Z:C+m,0;\tMl:B:C,250",
        "r_implicit\t0\tchr1\t30\t60\t10M\t*\t0\t0\tACGTACGTAC\tIIIIIIIIII\tMM:Z:C+m.;",
        "r_untagged\t0\tchr1\t40\t60\t10M\t*\t0\t0\tACGTACGTAC\tIIIIIIIIII",
        "r_missing_ml\t0\tchr1\t50\t60\t10M\t*\t0\t0\tACGTACGTAC\tIIIIIIIIII\tMM:Z:C+m?,0;",
    ]) + "\n"
    proc = subprocess.run(["awk", "-F", "\t", awk_src], input=sam_rows, text=True, capture_output=True, check=True)
    assert int(proc.stdout.strip()) == 3

    untagged_only = "r_only\t0\tchr1\t1\t60\t4M\t*\t0\t0\tACGT\tIIII\n"
    proc2 = subprocess.run(["awk", "-F", "\t", awk_src], input=untagged_only, text=True, capture_output=True, check=True)
    assert int(proc2.stdout.strip()) == 0


def test_f15_modkit_summary_uses_threads_filter_threshold_and_sampling() -> None:
    nf = (ROOT / "modules/ngs/modkit_summary.nf").read_text(encoding="utf-8")
    assert "--threads ${task.cpus}" in nf
    assert "--filter-threshold" in nf
    assert "--no-sampling" in nf
    assert "--seed" in nf


def test_f16_dorado_align_rna_spliced_preset_and_multicontig_u_to_t(tmp_path: Path) -> None:
    nf = (ROOT / "modules/ngs/dorado_align.nf").read_text(encoding="utf-8")
    assert "-x splice -uf -k14" in nf
    assert "--mm2-opts" in nf
    assert "records < 1 || !has_seq || seq_len == 0" in nf

    awk_raw = _extract_between(
        nf,
        "    awk '",
        "    ' reference.snapshot.fasta || {",
    )
    awk_src = _unescape_nf(awk_raw)
    fa = tmp_path / "rna_multi.fa"
    fa.write_text(">tx1 desc\nAUGCryn\n>tx2\nUUUUacgt\n", encoding="utf-8")
    subprocess.run(["awk", awk_src, str(fa)], cwd=tmp_path, text=True, capture_output=True, check=True)
    assert (tmp_path / "reference.align.fasta").read_text(encoding="utf-8") == ">tx1 desc\nATGCRYN\n>tx2\nTTTTACGT\n"
    assert (tmp_path / "reference.norm.seq").read_text(encoding="utf-8") == "ATGCRYNTTTTACGT"


def test_f18_and_f28_preflight_synthetic_pod5_warnings_duplex_and_single_probe(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    pod5 = pytest.importorskip("pod5")
    np = pytest.importorskip("numpy")
    mod = _load_script("scripts/dorado_p4_preflight.py", "dorado_p4_preflight_s5")
    lock_path = ROOT / "config/ngs/dorado_v1.3.1.lock.json"

    pod5_dir = tmp_path / "pod5"
    pod5_dir.mkdir()
    ts = datetime.datetime(2025, 1, 1, tzinfo=datetime.timezone.utc)

    def _write_pod5(out_file: Path, *, acq: str, rate: int, product: str, kit: str) -> None:
        ri = pod5.RunInfo(
            acquisition_id=acq,
            acquisition_start_time=ts,
            adc_max=2047,
            adc_min=-2048,
            context_tags={},
            experiment_name="EXP1",
            flow_cell_id="FLG001",
            flow_cell_product_code=product,
            protocol_name="proto",
            protocol_run_id="pr-1",
            protocol_start_time=ts,
            sample_id="s1",
            sample_rate=rate,
            sequencing_kit=kit,
            sequencer_position="MN1",
            sequencer_position_type="MinION",
            software="MinKNOW",
            system_name="sys",
            system_type="MinION",
            tracking_id={},
        )
        read = pod5.Read(
            read_id=uuid.uuid4(),
            end_reason=pod5.EndReason(pod5.EndReasonEnum.SIGNAL_POSITIVE, False),
            calibration=pod5.Calibration(0.0, 1.0),
            pore=pod5.Pore(1, 1, "not_set"),
            run_info=ri,
            read_number=1,
            start_sample=0,
            median_before=0.0,
            signal=np.zeros(16, dtype=np.int16),
        )
        with pod5.Writer(out_file) as writer:
            writer.add_read(read)

    _write_pod5(pod5_dir / "a.pod5", acq="run-a", rate=4000, product="FLO-FLG114", kit="")
    _write_pod5(pod5_dir / "b.pod5", acq="run-b", rate=4000, product="FLO-PRO114", kit="")

    payload = mod.build_preflight(
        lock_path=lock_path,
        pod5_root=pod5_dir,
        molecule="dna",
        quality="hac",
        mode="duplex",
        model_root=tmp_path,
        runtime_sif=tmp_path / "dorado.sif",
        pairs=None,
        verify_assets=False,
    )
    assert payload["inputs"]["read_count"] == 2
    assert payload["pairs"] is None
    assert payload["selection"]["stereo_model_id"] == "dna_r10.4.1_e8.2_5khz_stereo@v1.4"
    warnings = payload["inputs"]["compatibility_warnings"]
    assert any("sample rate" in w for w in warnings)
    assert any("flow-cell product codes" in w for w in warnings)
    assert any("sequencing kit" in w for w in warnings)
    assert any("acquisition run IDs" in w for w in warnings)

    counter_file = tmp_path / "apptainer_calls.txt"
    fake_apptainer = tmp_path / "apptainer"
    fake_apptainer.write_text(
        "#!/bin/sh\n"
        f"echo call >> {counter_file}\n"
        "shift\n"
        "shift\n"
        "exec \"$@\"\n",
        encoding="utf-8",
    )
    fake_apptainer.chmod(fake_apptainer.stat().st_mode | stat.S_IXUSR)
    monkeypatch.setattr(mod, "container_executable", lambda _name: str(fake_apptainer))

    bundled = mod._probe_container_bundle(
        tmp_path / "dorado.sif",
        {
            "dorado_version": ["printf", "2.1.2\n"],
            "sci:samtools": ["printf", "samtools 1.25\n"],
            "sci:modkit": ["printf", "modkit 0.6.4\n"],
            "help:basecaller": ["printf", "%s\n", "--batchsize --device"],
        },
        timeout=30,
    )
    assert len(counter_file.read_text(encoding="utf-8").splitlines()) == 1
    assert bundled["dorado_version"] == (0, "2.1.2")
    assert bundled["sci:samtools"] == (0, "samtools 1.25")
    assert bundled["sci:modkit"] == (0, "modkit 0.6.4")
    assert bundled["help:basecaller"][0] == 0 and "--batchsize" in bundled["help:basecaller"][1]


def test_f18_dorado_basecall_nf_duplex_allows_mixed_dx_reads() -> None:
    nf = (ROOT / "modules/ngs/dorado_basecall.nf").read_text(encoding="utf-8")
    assert "duplex_dx1 == read_count" not in nf
    assert "(( read_count > 0 && duplex_dx1 > 0 ))" in nf
    assert "simplex_dx0" in nf
    assert "simplex_parent_dx_neg1" in nf
    assert "convert_fast5_to_pod5.py" in nf


def test_convert_fast5_to_pod5_cli_with_mock_pod5(tmp_path: Path) -> None:
    mod = _load_script("scripts/convert_fast5_to_pod5.py", "convert_fast5_to_pod5_s5")
    in_dir = tmp_path / "fast5_in"
    in_dir.mkdir()
    (in_dir / "sample1.fast5").write_bytes(b"FAKE_FAST5_DATA_1")
    out_dir = tmp_path / "pod5_out"
    manifest_path = tmp_path / "manifest.json"

    fake_pod5 = tmp_path / "fake_pod5"
    fake_pod5.write_text(
        "#!/bin/sh\n"
        "out=\"\"\n"
        "while [ $# -gt 0 ]; do\n"
        "  if [ \"$1\" = \"--output\" ]; then shift; out=\"$1\"; fi\n"
        "  shift\n"
        "done\n"
        "mkdir -p \"$(dirname \"$out\")\"\n"
        "printf 'POD5_BYTES' > \"$out\"\n",
        encoding="utf-8",
    )
    fake_pod5.chmod(fake_pod5.stat().st_mode | stat.S_IXUSR)
    manifest = mod.convert_fast5_to_pod5(
        in_dir,
        out_dir,
        pod5_cmd=[str(fake_pod5)],
        provenance_path=manifest_path,
    )
    assert manifest["schema"] == "bms.ngs.fast5-to-pod5.v1"
    assert manifest["fast5_file_count"] == 1
    assert manifest["fast5_files"][0]["relative_path"] == "sample1.fast5"
    assert (out_dir / "converted.pod5").exists()
    assert json.loads(manifest_path.read_text(encoding="utf-8"))["output_pod5_bytes"] == len(b"POD5_BYTES")


def test_f19_f21_f22_f24_f25_f26_workflow_and_module_contracts(tmp_path: Path) -> None:
    bam_nf = (ROOT / "modules/ngs/bam_prepare.nf").read_text(encoding="utf-8")
    assert "def isUnalignedBam(" in bam_nf
    assert "samtools idxstats" in bam_nf
    assert "input BAM has no mapped reads" not in bam_nf
    assert "BAM header lacks @SQ M5" not in bam_nf

    ubam = tmp_path / "u.bam"
    header = b"@HD\tVN:1.6\tSO:unknown\n"
    with gzip.open(ubam, "wb") as gz:
        gz.write(b"BAM" + bytes([1]) + struct.pack("<I", len(header)) + header + struct.pack("<I", 0))
    with gzip.open(ubam, "rb") as gz:
        raw = gz.read()
    assert raw[:4] == b"BAM" + bytes([1])
    l_text = struct.unpack("<I", raw[4:8])[0]
    assert struct.unpack("<I", raw[8 + l_text : 12 + l_text])[0] == 0

    meth_nf = (ROOT / "workflows/ngs/ont_methylation_analysis.nf").read_text(encoding="utf-8")
    assert "DoradoAlign as BamDoradoAlign" in meth_nf
    assert "isUnalignedBam(bam_input)" in meth_nf
    assert "if (has_reference && !runModkit)" in meth_nf

    plasmid_nf = (ROOT / "workflows/ngs/ont_plasmid_qc.nf").read_text(encoding="utf-8")
    assert "isUnalignedBam(bam_input)" in plasmid_nf
    assert "if (has_reference && !bamNeedsAlign)" in plasmid_nf

    screen_nf = (ROOT / "workflows/ngs/ont_construct_screening.nf").read_text(encoding="utf-8")
    assert "isUnalignedBam(bam_input)" in screen_nf

    clone_nf = (ROOT / "workflows/ngs/wf_clone_validation.nf").read_text(encoding="utf-8")
    assert "isUnalignedBam(bam_input)" in clone_nf

    basecall_wf = (ROOT / "workflows/ngs/ont_basecall_dna.nf").read_text(encoding="utf-8")
    assert "cannot be combined with --reference_fasta" in basecall_wf

    epi_wf = (ROOT / "workflows/ngs/epi2me_workflow.nf").read_text(encoding="utf-8")
    assert "requiresAlignedBam" in epi_wf
    assert "wf_somatic_variation requires BAM or POD5 input" in epi_wf
    assert "isUnalignedBam(bam_input)" in epi_wf

    epi_mod = (ROOT / "modules/ngs/epi2me_workflow.nf").read_text(encoding="utf-8")
    assert "wf_somatic_variation requires aligned BAM input" in epi_mod
    assert "isDirectory()" in epi_mod

    fq_align = (ROOT / "modules/ngs/fastq_align.nf").read_text(encoding="utf-8")
    assert "if (declaredReferenceSha256 && !(declaredReferenceSha256 ==~ /[0-9a-f]{64}/))" in fq_align

    fq_qc = (ROOT / "workflows/ngs/ont_fastq_qc.nf").read_text(encoding="utf-8")
    dimer_idx = fq_qc.index("FastqDimerAnalysis(")
    gate_idx = fq_qc.rindex("if (runFastqQc)", 0, dimer_idx)
    assert gate_idx < dimer_idx
