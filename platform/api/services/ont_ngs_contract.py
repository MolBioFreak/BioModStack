"""ONT/NGS workflow-family and artifact-contract registry.

This module defines product/workflow intent for the BioModStack ONT/NGS
service family. It deliberately separates live device/run-control ownership
from reproducible Nextflow analysis ownership so MK1B/MK1D/MinKNOW work does
not get hidden inside a methylation-era pipeline branch.
"""

from __future__ import annotations

import copy
from dataclasses import dataclass
from functools import lru_cache
import hashlib
import json
import os
import re
from pathlib import Path
from typing import Any, Mapping

from services.sequence_qc_manifest import (
    ARTIFACT_STATES,
    MANIFEST_FILENAME,
    MANIFEST_SCHEMA_VERSION,
)

ONT_NGS_FAMILY_ID = "ont_ngs"
ANALYSIS_OWNER = "nextflow_analysis"
DEVICE_CONTROL_OWNER = "bms_service_api"
MANIFEST_SCHEMA = "sequence_qc.manifest.v1"
DORADO_LOCK_PATH = Path(__file__).resolve().parents[3] / "config" / "ngs" / "dorado_v2.1.2.lock.json"
EPI2ME_LABS_WORKFLOW_IDS = frozenset({
    "wf_bacterial_genomes",
    "wf_amplicon",
    "wf_aav_qc",
    "wf_metagenomics",
    "wf_16s",
    "wf_transcriptomes",
    "wf_single_cell",
    "wf_human_variation",
    "wf_somatic_variation",
})
EPI2ME_LOCK_PATHS: dict[str, Path] = {
    wf_id: Path(__file__).resolve().parents[3] / "config" / "ngs" / "epi2me" / f"{wf_id}.lock.json"
    for wf_id in sorted(EPI2ME_LABS_WORKFLOW_IDS)
}


_IUPAC_NUCLEOTIDE_ALPHABET = frozenset("ACGTURYSWKMBDHVN")
_SAFE_BARCODE_KIT_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,127}$")
_SAFE_MODEL_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:@/-]{0,191}$")


def is_valid_barcode_kit(kit: str | None) -> bool:
    text = str(kit or "").strip()
    return bool(text and _SAFE_BARCODE_KIT_RE.fullmatch(text) and ".." not in text)


def is_valid_explicit_model_id(model_id: str | None) -> bool:
    text = str(model_id or "").strip()
    return bool(
        text
        and _SAFE_MODEL_ID_RE.fullmatch(text)
        and ".." not in text
        and ("_" in text or "@" in text or "/" in text or ":" in text)
    )


def normalized_fasta_sequence_identity(path: Path) -> tuple[str, int]:
    """Return canonical digest and total length across single- or multi-contig IUPAC FASTAs."""
    records: list[tuple[str, list[str]]] = []
    with path.open("r", encoding="utf-8") as handle:
        for raw_line in handle:
            line = raw_line.strip()
            if not line:
                continue
            if line.startswith(">"):
                header = line[1:].strip().split(None, 1)[0] if line[1:].strip() else f"record_{len(records) + 1}"
                records.append((header, []))
                continue
            if not records:
                raise ValueError("reference_fasta sequence appears before its header")
            records[-1][1].append(line.upper())
    if not records:
        raise ValueError("reference_fasta must contain at least one non-empty record")
    normalized_records: list[tuple[str, str]] = []
    total_length = 0
    for header, chunks in records:
        seq = "".join(chunks)
        if not seq:
            raise ValueError(f"reference_fasta record {header!r} is empty")
        invalid = sorted(set(seq) - _IUPAC_NUCLEOTIDE_ALPHABET)
        if invalid:
            raise ValueError(f"reference_fasta contains unsupported symbols: {''.join(invalid)}")
        normalized_records.append((header, seq))
        total_length += len(seq)
    if len(normalized_records) == 1:
        return hashlib.sha256(normalized_records[0][1].encode("ascii")).hexdigest(), total_length
    canonical = chr(10).join(f">{{{idx}}}:{hdr}{chr(10)}{seq}" for idx, (hdr, seq) in enumerate(normalized_records))
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest(), total_length


def normalized_fasta_sequence_sha256(path: Path) -> str:
    """Compatibility wrapper for callers needing only the reference digest."""
    return normalized_fasta_sequence_identity(path)[0]


def effective_expected_plasmid_size(requested: Any, reference_length: int | None = None) -> int | None:
    """Null requests Auto; positive integers are overrides, including historical 7000.

    With no parsed reference yet, leave Auto unresolved. The native tasks resolve
    the same rule from their existing reference index for direct Nextflow calls.
    """
    if requested is None:
        return reference_length
    if isinstance(requested, bool) or not isinstance(requested, int) or requested < 1:
        raise ValueError("expected_plasmid_size must be null (Auto) or a positive integer")
    return requested


def replay_expected_plasmid_size(
    params: Mapping[str, Any], provenance: Mapping[str, Any] | None = None,
    *, mode: str | None = None,
) -> dict[str, Any]:
    """Replay saved Jobs, not new requests, with their historical size semantics.

    New typed requests carry the field (including Auto/null). Older Jobs may
    omit it; prefer their retained native plan value, otherwise the original
    7000 bp default. Never mutate the saved request or inspect result files.
    """
    replay = dict(params)
    workflow = replay.get("ont_workflow_id") or replay.get("ont_request_workflow_id") or replay.get("workflow_id") or mode
    if workflow and resolve_ont_workflow_alias(str(workflow)) not in {
        "ont_fastq_qc", "ont_plasmid_qc", "ont_construct_screening", "wf_clone_validation",
    }:
        return replay
    if "expected_plasmid_size" not in replay:
        # Optional historical observations are not a new replay prerequisite.
        recorded: Any = provenance
        for key in ("execution_plan_approval", "plan", "native_parameters_json", "expected_plasmid_size"):
            recorded = recorded.get(key) if isinstance(recorded, Mapping) else None
        replay["expected_plasmid_size"] = recorded if type(recorded) is int and recorded > 0 else 7000
    return replay


def resolve_expected_plasmid_size(params: dict[str, Any], reference_length: int) -> None:
    """Keep requested intent beside the effective execution value in saved params."""
    requested = params.get("expected_plasmid_size")
    params["requested_expected_plasmid_size"] = requested
    params["expected_plasmid_size"] = effective_expected_plasmid_size(requested, reference_length)


DORADO_DEVICE_ENV = "BMS_ONT_DORADO_DEVICE"
_DORADO_DEVICE = re.compile(r"^(?:cpu|cuda:(?:all|[0-9]+(?:,[0-9]+)*))$")


def installed_dorado_device() -> str:
    """The host's basecalling device: cuda:0 unless the installation selects cpu or other GPUs."""
    value = os.environ.get(DORADO_DEVICE_ENV, "").strip().lower() or ONT_QUALITY_MODE_CONTRACT["default_device"]
    if not _DORADO_DEVICE.fullmatch(value):
        raise ValueError(f"{DORADO_DEVICE_ENV} must be cpu or cuda:<ids>/cuda:all")
    return value


def basecall_device_options(*, execution_target_id: str | None = None) -> dict[str, Any]:
    """Selectable Dorado devices; CUDA is offered only where the host exposes NVIDIA GPUs."""
    if execution_target_id:
        # Placement selects the worker; controller observations and installation
        # defaults say nothing about its GPUs. This is not a hardware admission probe.
        return {"default": "cuda:0", "cuda_available": None, "options": [
            {"value": "cpu", "label": "Worker CPU"},
            {"value": "cuda:0", "label": "Worker CUDA (scheduler assigned)"},
            {"value": "cuda:all", "label": "All assigned worker CUDA GPUs"},
        ]}
    import shutil
    cuda_available = shutil.which("nvidia-smi") is not None or Path("/dev/nvidia0").exists()
    options = [{"value": "cpu", "label": "CPU"}]
    if cuda_available:
        options += [{"value": "cuda:0", "label": "CUDA GPU 0"}, {"value": "cuda:all", "label": "All CUDA GPUs"}]
    return {"default": installed_dorado_device(), "cuda_available": cuda_available, "options": options}


ONT_QUALITY_MODE_CONTRACT: dict[str, Any] = {
    "molecule_types": ("dna", "rna"),
    "basecalling_modes": ("simplex", "duplex"),
    "quality_modes": ("fast", "hac", "sup"),
    "default_quality_mode": "sup",
    "default_basecalling_mode": "simplex",
    "default_device": "cuda:0",
    "device_examples": ("cuda:0", "cuda:all", "cpu"),
    "modified_base_models": "dorado_v2.1.2.lock.json models.modified_bases (space-separated per basecaller; one per canonical base)",
    "sample_multiplexing_fields": ("barcode_kit", "sample_sheet"),
}

COMMON_ARTIFACT_KINDS = (
    "raw_reads",
    "basecall_reads",
    "alignment_bam",
    "alignment_bai",
    "reference",
    "reference_index",
    "read_qc_summary",
    "per_base_support",
    "consensus",
    "dorado_preflight",
    "dorado_runtime_provenance",
    "demux_manifest",
    "barcode_units",
)

ONT_SEQUENCE_QC_MANIFEST_CONTRACT: dict[str, Any] = {
    "family_id": ONT_NGS_FAMILY_ID,
    "schema": MANIFEST_SCHEMA,
    "manifest_filename": MANIFEST_FILENAME,
    "artifact_schema_version": MANIFEST_SCHEMA_VERSION,
    "required_top_level_fields": (
        "artifact_schema_version",
        "workflow_id",
        "job_id",
        "input_mode",
        "analysis_status",
        "artifacts",
    ),
    "artifact_states": tuple(sorted(ARTIFACT_STATES)),
    "artifact_kinds": COMMON_ARTIFACT_KINDS
    + (
        "modified_bases",
        "modkit_summary",
        "methylation_bed",
        "plasmid_qc_summary",
        "construct_screening_summary",
        "clone_validation_assembly",
        "clone_validation_adapter",
        "clone_validation_report",
        "clone_validation_runtime_provenance",
        "construct_verification",
        "igv_track_config",
        "igv_report",
        "igv_track",
        "comparison_panel_summary",
        "comparison_panel_alignment_bam",
        "comparison_panel_alignment_bai",
        "epi2me_report",
        "epi2me_adapter_summary",
        "epi2me_runtime_provenance",
        "variant_vcf",
        "assembly_fasta",
        "raw_signal_link",
    ),
    "path_policy": "manifest_relative_only",
    "unavailable_policy": "optional_artifacts_use_state_without_fake_paths",
}


@dataclass(frozen=True)
class OntWorkflowSpec:
    workflow_id: str
    display_name: str
    description: str
    input_modes: tuple[str, ...]
    artifact_kinds: tuple[str, ...]
    lifecycle: str
    artifact_conditions: tuple[tuple[str, tuple[str, ...]], ...] = ()
    family_id: str = ONT_NGS_FAMILY_ID
    analysis_owner: str = ANALYSIS_OWNER
    device_control_owner: str = DEVICE_CONTROL_OWNER
    requires_live_device: bool = False
    manifest_filename: str = MANIFEST_FILENAME
    manifest_schema: str = MANIFEST_SCHEMA
    artifact_schema_version: int = MANIFEST_SCHEMA_VERSION


CANONICAL_ONT_WORKFLOWS: dict[str, OntWorkflowSpec] = {
    "ont_basecall_dna": OntWorkflowSpec(
        workflow_id="ont_basecall_dna",
        display_name="ONT DNA Analysis",
        description="DNA POD5 basecalling or BAM/FASTQ analysis, with optional shared QC and tandem modkit; CPU or CUDA on the selected execution target.",
        input_modes=("pod5", "bam", "fastq"),
        artifact_conditions=(("run_modkit=true", ("modkit_summary", "methylation_bed")),),
        artifact_kinds=(
            "modkit_summary",
            "methylation_bed",
            "raw_reads",
            "basecall_reads",
            "alignment_bam",
            "alignment_bai",
            "read_qc_summary",
            "dorado_preflight",
            "dorado_runtime_provenance",
            "demux_manifest",
            "barcode_units",
        ),
        lifecycle="seed",
    ),
    "ont_basecall_rna": OntWorkflowSpec(
        workflow_id="ont_basecall_rna",
        display_name="ONT RNA Basecalling",
        description="Dorado RNA basecalling from existing POD5 run outputs with RNA-specific model selection and optional modkit tables.",
        input_modes=("pod5",),
        artifact_conditions=(("run_modkit=true", ("modkit_summary", "methylation_bed")),),
        artifact_kinds=(
            "modkit_summary",
            "methylation_bed",
            "raw_reads",
            "basecall_reads",
            "alignment_bam",
            "alignment_bai",
            "read_qc_summary",
            "dorado_preflight",
            "dorado_runtime_provenance",
        ),
        lifecycle="seed",
    ),
    "ont_plasmid_qc": OntWorkflowSpec(
        workflow_id="ont_plasmid_qc",
        display_name="ONT Plasmid QC",
        description="Reference-required plasmid QC supporting POD5/BAM/FASTQ input modes with per-base support, consensus, and evidence artifacts.",
        input_modes=("pod5", "bam", "fastq"),
        artifact_conditions=(("run_modkit=true", ("modkit_summary", "methylation_bed")),),
        artifact_kinds=(
            "modkit_summary",
            "methylation_bed",
            "basecall_reads",
            "alignment_bam",
            "alignment_bai",
            "reference",
            "reference_index",
            "read_qc_summary",
            "per_base_support",
            "consensus",
            "plasmid_qc_summary",
            "igv_track_config",
            "igv_report",
        ),
        lifecycle="seed",
    ),
    "ont_construct_screening": OntWorkflowSpec(
        workflow_id="ont_construct_screening",
        display_name="ONT Construct Screening",
        description="Construct screening aligns ONT POD5/BAM/FASTQ reads and always exposes alignment evidence; optional run_assembly=true adds CloneValidation assembly/report artifacts, while FASTQ run_fastq_qc controls plasmid QC evidence.",
        input_modes=("pod5", "bam", "fastq"),
        artifact_kinds=(
            "raw_reads",
            "basecall_reads",
            "alignment_bam",
            "alignment_bai",
            "reference",
            "reference_index",
            "per_base_support",
            "consensus",
            "clone_validation_assembly",
            "clone_validation_report",
            "construct_screening_summary",
            "plasmid_qc_summary",
            "modkit_summary",
            "methylation_bed",
        ),
        artifact_conditions=(
            ("run_assembly=true", ("clone_validation_assembly", "clone_validation_report")),
            ("run_modkit=true", ("modkit_summary", "methylation_bed")),
        ),
        lifecycle="seed",
    ),
    "ont_methylation_analysis": OntWorkflowSpec(
        workflow_id="ont_methylation_analysis",
        display_name="ONT Methylation Analysis",
        description="Dorado/modkit methylation analysis from POD5/BAM inputs with modified-base tags; FASTQ-only reads do not carry MM/ML tags and are not accepted here.",
        input_modes=("pod5", "bam"),
        artifact_kinds=(
            "raw_reads",
            "basecall_reads",
            "alignment_bam",
            "alignment_bai",
            "reference",
            "modified_bases",
            "modkit_summary",
            "methylation_bed",
            "read_qc_summary",
            "per_base_support",
            "consensus",
        ),
        lifecycle="seed",
    ),
    "wf_clone_validation": OntWorkflowSpec(
        workflow_id="wf_clone_validation",
        display_name="Wf Clone Validation",
        description="EPI2ME wf-clone-validation assembly with optional FASTQ plasmid QC — full plasmid QC pipeline with construct screening via assembly.",
        input_modes=("pod5", "bam", "fastq"),
        artifact_kinds=(
            "raw_reads",
            "basecall_reads",
            "alignment_bam",
            "alignment_bai",
            "reference",
            "reference_index",
            "read_qc_summary",
            "per_base_support",
            "consensus",
            "clone_validation_assembly",
            "clone_validation_adapter",
            "clone_validation_report",
            "clone_validation_runtime_provenance",
            "construct_verification",
            "construct_screening_summary",
            "plasmid_qc_summary",
            "igv_track_config",
            "igv_report",
            "modkit_summary",
            "methylation_bed",
        ),
        artifact_conditions=(("run_modkit=true", ("modkit_summary", "methylation_bed")),),
        lifecycle="seed",
    ),
    "ont_fastq_qc": OntWorkflowSpec(
        workflow_id="ont_fastq_qc",
        display_name="ONT FASTQ QC",
        description="Read-length/Q-score/yield and alignment-optional QC from existing FASTQ inputs.",
        input_modes=("fastq",),
        artifact_kinds=(
            "basecall_reads",
            "alignment_bam",
            "alignment_bai",
            "reference",
            "reference_index",
            "read_qc_summary",
            "per_base_support",
            "consensus",
            "plasmid_qc_summary",
            "igv_track_config",
            "igv_report",
        ),
        lifecycle="seed",
    ),
    "ont_pooled_reference_assignment": OntWorkflowSpec(
        workflow_id="ont_pooled_reference_assignment",
        display_name="ONT Pooled Reference Assignment",
        description=(
            "Competitive assignment of existing FASTQ record occurrences against "
            "an immutable pooled MolBio reference set; execution ends at operator review."
        ),
        input_modes=("fastq",),
        artifact_kinds=(
            "assignment_summary",
            "per_read_assignment",
            "occurrence_map",
            "reference",
            "reference_index",
            "alignment_bam",
            "alignment_bai",
            "igv_track_config",
        ),
        lifecycle="seed",
    ),
    "wf_bacterial_genomes": OntWorkflowSpec(
        workflow_id="wf_bacterial_genomes",
        display_name="EPI2ME Bacterial Genomes",
        description="Lock-driven EPI2ME wf-bacterial-genomes (v2.0.2) assembly, polishing, and QC with BMS POD5/BLOW5 raw-signal provenance and optional Modkit.",
        input_modes=("pod5", "bam", "fastq"),
        artifact_kinds=(
            "raw_reads", "basecall_reads", "alignment_bam", "alignment_bai",
            "variant_vcf", "assembly_fasta", "epi2me_report", "epi2me_adapter_summary",
            "epi2me_runtime_provenance", "igv_track_config", "raw_signal_link",
            "modkit_summary", "methylation_bed",
        ),
        artifact_conditions=(("run_modkit=true", ("modkit_summary", "methylation_bed")),),
        lifecycle="seed",
    ),
    "wf_amplicon": OntWorkflowSpec(
        workflow_id="wf_amplicon",
        display_name="EPI2ME Amplicon",
        description="Lock-driven EPI2ME wf-amplicon (v1.2.2) consensus, variant calling, and QC with BMS POD5/BLOW5 raw-signal provenance and optional Modkit.",
        input_modes=("pod5", "bam", "fastq"),
        artifact_kinds=(
            "raw_reads", "basecall_reads", "alignment_bam", "alignment_bai",
            "variant_vcf", "assembly_fasta", "epi2me_report", "epi2me_adapter_summary",
            "epi2me_runtime_provenance", "igv_track_config", "raw_signal_link",
            "modkit_summary", "methylation_bed",
        ),
        artifact_conditions=(("run_modkit=true", ("modkit_summary", "methylation_bed")),),
        lifecycle="seed",
    ),
    "wf_aav_qc": OntWorkflowSpec(
        workflow_id="wf_aav_qc",
        display_name="EPI2ME AAV QC",
        description="Lock-driven EPI2ME wf-aav-qc (v1.3.2) AAV ITR/transgene truncation and packaging QC with BMS POD5/BLOW5 raw-signal provenance and optional Modkit.",
        input_modes=("pod5", "bam", "fastq"),
        artifact_kinds=(
            "raw_reads", "basecall_reads", "alignment_bam", "alignment_bai",
            "variant_vcf", "assembly_fasta", "epi2me_report", "epi2me_adapter_summary",
            "epi2me_runtime_provenance", "igv_track_config", "raw_signal_link",
            "modkit_summary", "methylation_bed",
        ),
        artifact_conditions=(("run_modkit=true", ("modkit_summary", "methylation_bed")),),
        lifecycle="seed",
    ),
    "wf_metagenomics": OntWorkflowSpec(
        workflow_id="wf_metagenomics",
        display_name="EPI2ME Metagenomics",
        description="Lock-driven EPI2ME wf-metagenomics (v2.14.2) Kraken2/minimap2 taxonomic classification and optional AMR screening with BMS POD5/BLOW5 raw-signal provenance.",
        input_modes=("pod5", "bam", "fastq"),
        artifact_kinds=(
            "raw_reads", "basecall_reads", "alignment_bam", "alignment_bai",
            "epi2me_report", "epi2me_adapter_summary", "epi2me_runtime_provenance",
            "igv_track_config", "raw_signal_link", "modkit_summary", "methylation_bed",
        ),
        artifact_conditions=(("run_modkit=true", ("modkit_summary", "methylation_bed")),),
        lifecycle="seed",
    ),
    "wf_16s": OntWorkflowSpec(
        workflow_id="wf_16s",
        display_name="EPI2ME 16S",
        description="Lock-driven EPI2ME wf-16s (v1.6.1) 16S/18S amplicon taxonomic classification with BMS POD5/BLOW5 raw-signal provenance.",
        input_modes=("pod5", "bam", "fastq"),
        artifact_kinds=(
            "raw_reads", "basecall_reads", "alignment_bam", "alignment_bai",
            "epi2me_report", "epi2me_adapter_summary", "epi2me_runtime_provenance",
            "igv_track_config", "raw_signal_link", "modkit_summary", "methylation_bed",
        ),
        artifact_conditions=(("run_modkit=true", ("modkit_summary", "methylation_bed")),),
        lifecycle="seed",
    ),
    "wf_transcriptomes": OntWorkflowSpec(
        workflow_id="wf_transcriptomes",
        display_name="EPI2ME Transcriptomes",
        description="Lock-driven EPI2ME wf-transcriptomes (v2.0.3) cDNA/direct-RNA isoform discovery and quantification with BMS POD5/BLOW5 raw-signal provenance.",
        input_modes=("pod5", "bam", "fastq"),
        artifact_kinds=(
            "raw_reads", "basecall_reads", "alignment_bam", "alignment_bai",
            "assembly_fasta", "epi2me_report", "epi2me_adapter_summary",
            "epi2me_runtime_provenance", "igv_track_config", "raw_signal_link",
            "modkit_summary", "methylation_bed",
        ),
        artifact_conditions=(("run_modkit=true", ("modkit_summary", "methylation_bed")),),
        lifecycle="seed",
    ),
    "wf_single_cell": OntWorkflowSpec(
        workflow_id="wf_single_cell",
        display_name="EPI2ME Single Cell",
        description="Lock-driven EPI2ME wf-single-cell (v3.3.4) 10x single-cell barcode/UMI isoform and gene quantification with BMS POD5/BLOW5 raw-signal provenance.",
        input_modes=("pod5", "bam", "fastq"),
        artifact_kinds=(
            "raw_reads", "basecall_reads", "alignment_bam", "alignment_bai",
            "epi2me_report", "epi2me_adapter_summary", "epi2me_runtime_provenance",
            "igv_track_config", "raw_signal_link", "modkit_summary", "methylation_bed",
        ),
        artifact_conditions=(("run_modkit=true", ("modkit_summary", "methylation_bed")),),
        lifecycle="seed",
    ),
    "wf_human_variation": OntWorkflowSpec(
        workflow_id="wf_human_variation",
        display_name="EPI2ME Human Variation",
        description="Lock-driven EPI2ME wf-human-variation (v2.8.1) SNP, SV, CNV, STR, and modified-base calling with BMS POD5/BLOW5 raw-signal provenance.",
        input_modes=("pod5", "bam", "fastq"),
        artifact_kinds=(
            "raw_reads", "basecall_reads", "alignment_bam", "alignment_bai",
            "variant_vcf", "epi2me_report", "epi2me_adapter_summary",
            "epi2me_runtime_provenance", "igv_track_config", "raw_signal_link",
            "modkit_summary", "methylation_bed",
        ),
        artifact_conditions=(("run_modkit=true", ("modkit_summary", "methylation_bed")),),
        lifecycle="seed",
    ),
    "wf_somatic_variation": OntWorkflowSpec(
        workflow_id="wf_somatic_variation",
        display_name="EPI2ME Somatic Variation",
        description="Lock-driven EPI2ME wf-somatic-variation (v1.5.1) tumor/normal or tumor-only somatic SNV, SV, and methylation calling with BMS POD5/BLOW5 raw-signal provenance.",
        input_modes=("pod5", "bam", "fastq"),
        artifact_kinds=(
            "raw_reads", "basecall_reads", "alignment_bam", "alignment_bai",
            "variant_vcf", "epi2me_report", "epi2me_adapter_summary",
            "epi2me_runtime_provenance", "igv_track_config", "raw_signal_link",
            "modkit_summary", "methylation_bed",
        ),
        artifact_conditions=(("run_modkit=true", ("modkit_summary", "methylation_bed")),),
        lifecycle="seed",
    ),
}

CANONICAL_ONT_WORKFLOW_IDS = tuple(CANONICAL_ONT_WORKFLOWS)

ONT_WORKFLOW_ALIASES = {
    "basecall_dna": "ont_basecall_dna",
    "basecall_rna": "ont_basecall_rna",
    "plasmid_qc": "ont_plasmid_qc",
    "construct_screening": "ont_construct_screening",
    "methylation_analysis": "ont_methylation_analysis",
    "fastq_qc": "ont_fastq_qc",
    "pooled_reference_assignment": "ont_pooled_reference_assignment",
    "pooled-reference-assignment": "ont_pooled_reference_assignment",
    "wf_clone": "wf_clone_validation",
    "clone_validation": "wf_clone_validation",
    "bacterial_genomes": "wf_bacterial_genomes",
    "wf-bacterial-genomes": "wf_bacterial_genomes",
    "amplicon": "wf_amplicon",
    "wf-amplicon": "wf_amplicon",
    "aav_qc": "wf_aav_qc",
    "wf-aav-qc": "wf_aav_qc",
    "metagenomics": "wf_metagenomics",
    "wf-metagenomics": "wf_metagenomics",
    "16s": "wf_16s",
    "wf-16s": "wf_16s",
    "transcriptomes": "wf_transcriptomes",
    "wf-transcriptomes": "wf_transcriptomes",
    "single_cell": "wf_single_cell",
    "wf-single-cell": "wf_single_cell",
    "human_variation": "wf_human_variation",
    "wf-human-variation": "wf_human_variation",
    "somatic_variation": "wf_somatic_variation",
    "wf-somatic-variation": "wf_somatic_variation",
}


WF_CLONE_MODEL_CONTRACT = json.loads((Path(__file__).resolve().parents[3] / "config/ngs/wf_clone_validation_v1.8.4.lock.json").read_text())["models"]

WF_CLONE_DEFAULTS: dict[str, Any] = {
    "wf_clone_assembly_tool": "flye",
    "wf_clone_basecaller_model": WF_CLONE_MODEL_CONTRACT["default"],
    "wf_clone_large_construct": False,
    "wf_clone_approx_size": 7000,
    "wf_clone_assm_coverage": 60,
    "wf_clone_trim_length": 0,
    "wf_clone_min_quality": 9,
    "wf_clone_flye_quality": "nano-hq",
    "wf_clone_non_uniform_coverage": False,
    "wf_clone_canu_fast": False,
    "wf_clone_cutsite_mismatch": 1,
    "wf_clone_primer_mismatch": 2,
    "wf_clone_expected_coverage": 95.0,
    "wf_clone_expected_identity": 99.0,
}


WORKFLOW_DEFAULTS: dict[str, dict[str, Any]] = {
    "ont_basecall_dna": {
        "ont_molecule_type": "dna",
        "run_modkit": False,
        "run_fastq_qc": False,
        "modified_bases": "none",
    },
    "ont_basecall_rna": {
        "ont_molecule_type": "rna",
        "run_modkit": False,
        "run_fastq_qc": False,
        "modified_bases": "none",
    },
    "ont_plasmid_qc": {
        "ont_molecule_type": "dna",
        "run_modkit": False,
        "run_fastq_qc": True,
        "fastq_minimap2_preset": "map-ont",
        "modified_bases": "none",
    },
    "ont_construct_screening": {
        "ont_molecule_type": "dna",
        "run_modkit": False,
        "run_fastq_qc": True,
        "run_assembly": False,
        "fastq_minimap2_preset": "map-ont",
        "modified_bases": "none",
    },
    "ont_methylation_analysis": {
        "ont_molecule_type": "dna",
        "dorado_quality_mode": "hac",
        # The named methylation workflow runs its methylation stage unless the
        # caller switches it off, and calls the same modifications the form
        # preselects. Both stay independently settable.
        "run_modkit": True,
        "run_fastq_qc": True,
        "modified_bases": "5mC_5hmC 6mA",
    },
    "ont_fastq_qc": {
        "ont_molecule_type": "dna",
        "run_modkit": False,
        "run_fastq_qc": True,
        "fastq_minimap2_preset": "map-ont",
        "modified_bases": "none",
    },
    "wf_clone_validation": {
        "ont_molecule_type": "dna",
        "run_modkit": False,
        "run_fastq_qc": True,
        "run_assembly": True,
        "modified_bases": "none",
        **WF_CLONE_DEFAULTS,
    },
    "wf_bacterial_genomes": {
        "ont_molecule_type": "dna",
        "run_modkit": False,
        "run_fastq_qc": False,
        "modified_bases": "none",
        "epi2me_include_optional_containers": False,
        "epi2me_isolate": True,
        "epi2me_run_prokka": False,
        "epi2me_run_bakta": False,
        "epi2me_run_amr": False,
        "epi2me_run_mlst": False,
    },
    "wf_amplicon": {
        "ont_molecule_type": "dna",
        "run_modkit": False,
        "run_fastq_qc": False,
        "modified_bases": "none",
        "epi2me_include_optional_containers": False,
        "epi2me_min_len": 100,
        "epi2me_max_len": 10000,
        "epi2me_min_qscore": 10,
        "epi2me_variant_calling": True,
    },
    "wf_aav_qc": {
        "ont_molecule_type": "dna",
        "run_modkit": False,
        "run_fastq_qc": False,
        "modified_bases": "none",
        "epi2me_include_optional_containers": False,
        "epi2me_itr1_start": 1,
        "epi2me_itr1_end": 145,
        "epi2me_itr2_start": 2000,
        "epi2me_itr2_end": 2145,
    },
    "wf_metagenomics": {
        "ont_molecule_type": "dna",
        "run_modkit": False,
        "run_fastq_qc": False,
        "modified_bases": "none",
        "epi2me_include_optional_containers": False,
        "epi2me_classifier": "kraken2",
        "epi2me_run_amr": False,
    },
    "wf_16s": {
        "ont_molecule_type": "dna",
        "run_modkit": False,
        "run_fastq_qc": False,
        "modified_bases": "none",
        "epi2me_include_optional_containers": False,
        "epi2me_classifier": "kraken2",
        "epi2me_database_set": "ncbi_16s_18s",
    },
    "wf_transcriptomes": {
        "ont_molecule_type": "dna",
        "run_modkit": False,
        "run_fastq_qc": False,
        "modified_bases": "none",
        "epi2me_include_optional_containers": False,
        "epi2me_direct_rna": False,
    },
    "wf_single_cell": {
        "ont_molecule_type": "dna",
        "run_modkit": False,
        "run_fastq_qc": False,
        "modified_bases": "none",
        "epi2me_include_optional_containers": False,
        "epi2me_kit_name": "3prime",
        "epi2me_kit_version": "v3",
        "epi2me_expected_cells": 500,
    },
    "wf_human_variation": {
        "ont_molecule_type": "dna",
        "run_modkit": False,
        "run_fastq_qc": False,
        "modified_bases": "none",
        "epi2me_include_optional_containers": False,
        "epi2me_snp": True,
        "epi2me_sv": True,
        "epi2me_cnv": False,
        "epi2me_str": False,
        "epi2me_mod": False,
    },
    "wf_somatic_variation": {
        "ont_molecule_type": "dna",
        "run_modkit": False,
        "run_fastq_qc": False,
        "modified_bases": "none",
        "epi2me_include_optional_containers": False,
        "epi2me_tumor_only": False,
        "epi2me_sv": True,
        "epi2me_mod": False,
    },
}


def resolve_ont_workflow_alias(workflow_id: str) -> str:
    """Normalize legacy/current ONT workflow names to canonical registry IDs."""
    normalized = str(workflow_id or "").strip()
    return ONT_WORKFLOW_ALIASES.get(normalized, normalized)


def get_ont_workflow_spec(workflow_id: str) -> OntWorkflowSpec:
    """Return a canonical ONT workflow spec, accepting legacy aliases."""
    canonical_id = resolve_ont_workflow_alias(workflow_id)
    try:
        return CANONICAL_ONT_WORKFLOWS[canonical_id]
    except KeyError as exc:
        raise KeyError(f"unknown ONT/NGS workflow: {workflow_id!r}") from exc


def _normalize_wf_clone_controls(normalized: dict[str, Any]) -> None:
    """Normalize the one shared bounded wf-clone operator contract in place."""
    for key, default in WF_CLONE_DEFAULTS.items():
        normalized.setdefault(key, default)
    normalized.pop("wf_clone_analyse_unclassified", None)

    assembly_tool = str(normalized.get("wf_clone_assembly_tool") or "").strip()
    if assembly_tool not in {"flye", "canu"}:
        raise ValueError("wf_clone_assembly_tool must preserve an exact supported value: flye or canu")
    model_id = str(normalized.get("wf_clone_basecaller_model") or "").strip()
    if not model_id or not _SAFE_MODEL_ID_RE.fullmatch(model_id) or ".." in model_id:
        raise ValueError("wf_clone_basecaller_model must be a valid Medaka/basecaller model identifier")
    normalized["wf_clone_assembly_tool"] = assembly_tool
    normalized["wf_clone_basecaller_model"] = model_id

    def clone_bool(name: str) -> bool:
        value = normalized.get(name, WF_CLONE_DEFAULTS[name])
        if not isinstance(value, bool):
            raise ValueError(f"{name} must be boolean")
        return value

    def clone_int(name: str, minimum: int, maximum: int | None = None) -> int:
        value = normalized.get(name, WF_CLONE_DEFAULTS[name])
        if (
            isinstance(value, bool)
            or not isinstance(value, int)
            or value < minimum
            or (maximum is not None and value > maximum)
        ):
            if maximum is None:
                raise ValueError(f"{name} must be an integer greater than or equal to {minimum}")
            raise ValueError(f"{name} must be an integer from {minimum} through {maximum}")
        return value

    def clone_number(name: str, minimum: float, maximum: float) -> float:
        value = normalized.get(name, WF_CLONE_DEFAULTS[name])
        if isinstance(value, bool) or not isinstance(value, (int, float)) or not minimum <= value <= maximum:
            raise ValueError(f"{name} must be a number from {minimum:g} through {maximum:g}")
        return float(value)

    flye_quality = str(normalized.get("wf_clone_flye_quality") or "").strip()
    if flye_quality not in {"nano-hq", "nano-corr", "nano-raw"}:
        raise ValueError("wf_clone_flye_quality must be nano-hq, nano-corr, or nano-raw")
    normalized["wf_clone_flye_quality"] = flye_quality
    normalized["wf_clone_large_construct"] = clone_bool("wf_clone_large_construct")
    normalized["wf_clone_non_uniform_coverage"] = clone_bool("wf_clone_non_uniform_coverage")
    normalized["wf_clone_canu_fast"] = clone_bool("wf_clone_canu_fast")
    normalized["wf_clone_approx_size"] = clone_int("wf_clone_approx_size", 1)
    normalized["wf_clone_assm_coverage"] = clone_int("wf_clone_assm_coverage", 1)
    normalized["wf_clone_trim_length"] = clone_int("wf_clone_trim_length", 0)
    normalized["wf_clone_min_quality"] = clone_int("wf_clone_min_quality", 0, 60)
    normalized["wf_clone_cutsite_mismatch"] = clone_int("wf_clone_cutsite_mismatch", 0, 10)
    normalized["wf_clone_primer_mismatch"] = clone_int("wf_clone_primer_mismatch", 0, 10)
    normalized["wf_clone_expected_coverage"] = clone_number("wf_clone_expected_coverage", 0, 100)
    normalized["wf_clone_expected_identity"] = clone_number("wf_clone_expected_identity", 0, 100)

    primers = str(normalized.get("wf_clone_primers") or "").strip()
    insert_reference = str(normalized.get("wf_clone_insert_reference") or "").strip()
    host_reference = str(normalized.get("wf_clone_host_reference") or "").strip()
    regions_bedfile = str(normalized.get("wf_clone_regions_bedfile") or "").strip()
    if insert_reference and not primers:
        raise ValueError("wf_clone_insert_reference requires wf_clone_primers")
    if regions_bedfile and not host_reference:
        raise ValueError("wf_clone_regions_bedfile requires wf_clone_host_reference")
    for key, value in (
        ("wf_clone_primers", primers),
        ("wf_clone_insert_reference", insert_reference),
        ("wf_clone_host_reference", host_reference),
        ("wf_clone_regions_bedfile", regions_bedfile),
    ):
        if value:
            normalized[key] = value
        else:
            normalized.pop(key, None)


_FASTQ_QC_SCHEMA_PATH = Path(__file__).resolve().parents[3] / "schemas/ngs_molbio/ngs-ont-fastq_qc-v1.schema.json"


@lru_cache(maxsize=8)
def _cached_samtools_consensus_setting(path_str: str, mtime_ns: int, size: int) -> dict[str, Any]:
    del mtime_ns, size
    return json.loads(Path(path_str).read_text(encoding="utf-8"))["properties"]["samtools_consensus_config"]


def samtools_consensus_setting() -> dict[str, Any]:
    st = _FASTQ_QC_SCHEMA_PATH.stat()
    return copy.deepcopy(_cached_samtools_consensus_setting(str(_FASTQ_QC_SCHEMA_PATH), st.st_mtime_ns, st.st_size))


@lru_cache(maxsize=8)
def _cached_dorado_lock(path_str: str, mtime_ns: int, size: int) -> tuple[dict[str, Any], str]:
    del mtime_ns, size
    raw = Path(path_str).read_bytes()
    return json.loads(raw), hashlib.sha256(raw).hexdigest()


def _load_dorado_lock() -> tuple[dict[str, Any], str]:
    st = DORADO_LOCK_PATH.stat()
    return _cached_dorado_lock(str(DORADO_LOCK_PATH), st.st_mtime_ns, st.st_size)


def accepted_barcode_kits() -> frozenset[str]:
    """The kits the Dorado lock lists; every other place follows this list."""
    lock, _sha = _load_dorado_lock()
    return frozenset(lock["barcoding"]["accepted_kits"])


def normalize_ont_launch_params(workflow_id: str, params: Mapping[str, Any] | None) -> dict[str, Any]:
    """Apply canonical ONT product/quality defaults without mutating caller params."""
    canonical_id = resolve_ont_workflow_alias(workflow_id)
    spec = get_ont_workflow_spec(canonical_id)
    normalized: dict[str, Any] = dict(WORKFLOW_DEFAULTS.get(canonical_id, {}))
    normalized.update(dict(params or {}))
    # Historical direct native requests predate the descriptive input identity.
    # Derive it only from one selected native input; never overwrite an explicit
    # choice or turn absent observations into an additional admission condition.
    if not (normalized.get("ont_input_mode") or normalized.get("input_mode")):
        selected_inputs = [mode for mode, keys in (("pod5", ("pod5_dir",)), ("bam", ("bam_path", "bam_input")), ("fastq", ("fastq_path", "fastq_input")))
                           if any(normalized.get(key) for key in keys)]
        if len(selected_inputs) == 1:
            normalized["ont_input_mode"] = selected_inputs[0]
    if canonical_id in {"ont_basecall_dna", "ont_fastq_qc", "ont_plasmid_qc", "ont_construct_screening", "wf_clone_validation"}:
        normalized["expected_plasmid_size"] = effective_expected_plasmid_size(normalized.get("expected_plasmid_size"))
        consensus_setting = samtools_consensus_setting()
        consensus_config = normalized.setdefault("samtools_consensus_config", consensus_setting["default"])
        if consensus_config not in consensus_setting["enum"]:
            raise ValueError("samtools_consensus_config must be an installed samtools preset or null (unchanged)")

    def setting_bool(name: str, default: bool) -> bool:
        value = normalized.get(name, default)
        if not isinstance(value, bool):
            raise ValueError(f"{name} must be boolean")
        return value

    def setting_int(name: str, default: int, minimum: int, maximum: int) -> int:
        value = normalized.get(name, default)
        if isinstance(value, bool) or not isinstance(value, int) or not minimum <= value <= maximum:
            raise ValueError(f"{name} must be an integer from {minimum} through {maximum}")
        return value

    if canonical_id == "ont_fastq_qc":
        normalized["ont_workflow_id"] = spec.workflow_id
        normalized["enable_rotating_reference_frames"] = setting_bool("enable_rotating_reference_frames", True)
        normalized["rotation_scan_step_bp"] = setting_int("rotation_scan_step_bp", 1, 1, 10_000)
        normalized["single_ref_split_min_mapq"] = setting_int("single_ref_split_min_mapq", 20, 0, 60)
        normalized["single_ref_split_min_segment_bp"] = setting_int("single_ref_split_min_segment_bp", 250, 1, 1_000_000)
        normalized["single_ref_split_max_query_gap_bp"] = setting_int("single_ref_split_max_query_gap_bp", 500, 0, 1_000_000)
        normalized["manifest_contract"] = MANIFEST_SCHEMA
        for key in list(normalized):
            if (
                key.startswith(("dorado_", "gpu_", "msa_", "anarcii_"))
                or key in {
                    "basecalling_mode", "barcode_kit", "barcode_both_ends", "sample_sheet", "duplex_pairs",
                    "modified_bases", "min_qscore", "pinned_gpu", "pinned_gpus",
                    "cuda_visible_devices", "cpus_per_gpu",
                    # Tail length is estimated while basecalling, so only a POD5 run carries it.
                    "estimate_poly_a", "poly_a_context", "poly_a_front_flank", "poly_a_rear_flank",
                }
            ):
                normalized.pop(key, None)
        return normalized

    lock, current_lock_sha256 = _load_dorado_lock()
    submitted_lock_sha256 = str(normalized.get("dorado_lock_sha256") or "").strip().lower()
    cached_resume = bool(normalized.get("resume_job_id"))
    submitted_model_id = str(normalized.get("dorado_resolved_model_id") or "").strip()
    supplied_model = str(normalized.get("dorado_model") or "").strip()
    quality_mode = str(normalized.get("dorado_quality_mode") or "").strip().lower()
    explicit_model_id: str | None = None
    if supplied_model:
        if supplied_model in ONT_QUALITY_MODE_CONTRACT["quality_modes"]:
            if quality_mode and quality_mode != supplied_model:
                raise ValueError("dorado_model and dorado_quality_mode must preserve one exact quality choice")
            quality_mode = supplied_model
        elif is_valid_explicit_model_id(supplied_model):
            explicit_model_id = supplied_model
            if not quality_mode:
                lowered = supplied_model.lower()
                for candidate_q in ("sup", "hac", "fast"):
                    if f"_{candidate_q}" in lowered or f"@{candidate_q}" in lowered:
                        quality_mode = candidate_q
                        break
        elif supplied_model != submitted_model_id:
            raise ValueError("dorado_model must be fast, hac, sup, or a valid explicit Dorado model ID")
    if not quality_mode:
        quality_mode = ONT_QUALITY_MODE_CONTRACT["default_quality_mode"]
    if quality_mode not in ONT_QUALITY_MODE_CONTRACT["quality_modes"]:
        raise ValueError("dorado quality must be fast, hac, or sup")

    basecall_mode = str(
        normalized.get("dorado_basecall_mode")
        or normalized.get("basecalling_mode")
        or ONT_QUALITY_MODE_CONTRACT["default_basecalling_mode"]
    ).strip()
    if not basecall_mode:
        basecall_mode = ONT_QUALITY_MODE_CONTRACT["default_basecalling_mode"]
    if basecall_mode not in ONT_QUALITY_MODE_CONTRACT["basecalling_modes"]:
        raise ValueError("dorado_basecall_mode must be simplex or duplex")

    required_molecule = "rna" if canonical_id == "ont_basecall_rna" else "dna"
    molecule_type = str(normalized.get("ont_molecule_type") or required_molecule).strip().lower()
    if molecule_type != required_molecule:
        raise ValueError(f"{canonical_id} requires ont_molecule_type={required_molecule}")
    if molecule_type == "rna" and basecall_mode == "duplex":
        raise ValueError("RNA duplex is unsupported")
    if molecule_type == "rna" and normalized.get("trim_adapters") is False:
        raise ValueError("Dorado RNA always trims adapters; trim_adapters=false is unsupported")
    if basecall_mode == "duplex" and normalized.get("trim_adapters") is False:
        raise ValueError("locked Dorado duplex lacks an adapter-trim control; trim_adapters=false is unsupported")

    barcode_kit = str(normalized.get("barcode_kit") or "").strip() or None
    if barcode_kit and not is_valid_barcode_kit(barcode_kit):
        raise ValueError("barcode_kit contains invalid characters")
    if barcode_kit and basecall_mode == "duplex":
        raise ValueError("barcode classification is incompatible with duplex basecalling")
    sample_sheet = str(normalized.get("sample_sheet") or "").strip() or None
    if sample_sheet and not barcode_kit:
        raise ValueError("sample_sheet requires barcode_kit")
    # Rapid kits carry a barcode on one end; native/dual-ended kits accept barcode_both_ends.
    both_ends = normalized.pop("barcode_both_ends", False)
    if not isinstance(both_ends, bool):
        raise ValueError("barcode_both_ends must be boolean")
    if both_ends and barcode_kit and (
        barcode_kit in lock["barcoding"].get("both_ends_kits", ())
        or not barcode_kit.upper().startswith("SQK-RBK")
    ):
        normalized["barcode_both_ends"] = True
    duplex_pairs = str(normalized.get("duplex_pairs") or "").strip() or None
    if basecall_mode == "duplex" and not duplex_pairs:
        raise ValueError("duplex mode requires duplex_pairs")
    if basecall_mode == "simplex" and duplex_pairs:
        raise ValueError("duplex_pairs is only valid in duplex mode")

    from scripts.dorado_p4_preflight import canonical_modified_bases, resolve_modified_bases

    modified_bases = canonical_modified_bases(resolve_modified_bases(
        lock, molecule_type, quality_mode, basecall_mode, normalized.get("modified_bases")))

    raw_batch = normalized.get("dorado_batch_size")
    if raw_batch in (None, ""):
        batch_size = int(lock["policy"]["default_batch_size"][basecall_mode])
    elif isinstance(raw_batch, bool) or not (
        isinstance(raw_batch, int) or (isinstance(raw_batch, str) and re.fullmatch(r"[0-9]+", raw_batch.strip()))
    ):
        raise ValueError("dorado_batch_size must be an integer")
    else:
        batch_size = int(raw_batch)
    if batch_size < int(lock["policy"]["batch_size_min"]):
        raise ValueError("dorado_batch_size must be a non-negative integer (0 = native auto)")
    raw_qscore = normalized.get("min_qscore", 10)
    if isinstance(raw_qscore, bool) or not (
        isinstance(raw_qscore, int) or (isinstance(raw_qscore, str) and re.fullmatch(r"[0-9]+", raw_qscore.strip()))
    ):
        raise ValueError("min_qscore must be an integer")
    min_qscore = int(raw_qscore)
    if min_qscore < 0 or min_qscore > 30:
        raise ValueError("min_qscore must be an integer from 0 through 30")
    if explicit_model_id:
        resolved_model = explicit_model_id
    elif cached_resume and submitted_model_id:
        resolved_model = submitted_model_id
    elif submitted_model_id and is_valid_explicit_model_id(submitted_model_id):
        resolved_model = submitted_model_id
    else:
        resolved_model = lock["models"][molecule_type][quality_mode]["id"]

    normalized["ont_workflow_id"] = spec.workflow_id
    normalized["ont_molecule_type"] = molecule_type
    normalized["dorado_quality_mode"] = quality_mode
    normalized["dorado_model"] = resolved_model
    normalized["dorado_resolved_model_id"] = resolved_model
    normalized["dorado_basecall_mode"] = basecall_mode
    if basecall_mode == "duplex":
        if not cached_resume or not normalized.get("dorado_stereo_model"):
            normalized["dorado_stereo_model"] = lock["models"]["stereo"]["id"]
    else:
        normalized.pop("dorado_stereo_model", None)
    normalized["dorado_batch_size"] = batch_size
    normalized["min_qscore"] = min_qscore
    normalized["modified_bases"] = modified_bases
    for key, value in (("barcode_kit", barcode_kit), ("sample_sheet", sample_sheet), ("duplex_pairs", duplex_pairs)):
        if value is None:
            normalized.pop(key, None)
        else:
            normalized[key] = value
    normalized["dorado_lock_sha256"] = submitted_lock_sha256 if cached_resume and submitted_lock_sha256 else current_lock_sha256
    requested_device = str(normalized.get("dorado_device") or "").strip().lower()
    if requested_device and not _DORADO_DEVICE.fullmatch(requested_device):
        raise ValueError("dorado_device must be cpu, cuda:<ids> or cuda:all")
    normalized["dorado_device"] = requested_device or installed_dorado_device()
    normalized["manifest_contract"] = MANIFEST_SCHEMA
    raw_emit_moves = normalized.get("emit_moves", basecall_mode == "simplex")
    if not isinstance(raw_emit_moves, bool):
        raise ValueError("emit_moves must be boolean")
    if basecall_mode == "duplex" and raw_emit_moves:
        raise ValueError("emit_moves is unavailable for duplex until move-tag semantics are qualified")
    normalized["emit_moves"] = raw_emit_moves
    raw_allow_runs = normalized.get("allow_multiple_pod5_runs", False)
    if not isinstance(raw_allow_runs, bool):
        raise ValueError("allow_multiple_pod5_runs must be boolean")
    normalized["allow_multiple_pod5_runs"] = raw_allow_runs
    # Dorado's own poly(A) estimate: one pt value per read. Off unless asked for.
    estimate_poly_a = normalized.get("estimate_poly_a", False)
    if not isinstance(estimate_poly_a, bool):
        raise ValueError("estimate_poly_a must be boolean")
    if estimate_poly_a and basecall_mode == "duplex":
        raise ValueError("poly(A) estimation is a simplex basecalling option")
    poly_a_context = str(normalized.get("poly_a_context") or "molecule_end").strip()
    flanks = {key: re.sub(r"\s+", "", str(normalized.get(key) or "")).upper()
              for key in ("poly_a_front_flank", "poly_a_rear_flank")}
    for key in ("poly_a_context", *flanks):
        normalized.pop(key, None)
    normalized["estimate_poly_a"] = estimate_poly_a
    if estimate_poly_a:
        if poly_a_context not in {"molecule_end", "plasmid"}:
            raise ValueError("poly_a_context must be molecule_end or plasmid")
        normalized["poly_a_context"] = poly_a_context
        if poly_a_context == "plasmid":
            if molecule_type != "dna":
                raise ValueError("a tail inside a plasmid is a DNA option")
            if any(re.fullmatch(r"[ACGT]{6,200}", value) is None for value in flanks.values()):
                raise ValueError("a tail inside a plasmid needs the sequence just before and just after it (6 to 200 bases, ACGT)")
            normalized.update(flanks)

    # A missing declaration on newly basecalled POD5 can use its exact native
    # profile. Never replace an explicit/saved declaration, or infer read origin
    # for imported BAM/FASTQ. FAST has no current native Medaka auto-mapping.
    clone_selected = canonical_id == "wf_clone_validation" or (
        canonical_id == "ont_construct_screening" and normalized.get("run_assembly") is True)
    if (clone_selected and normalized.get("pod5_dir") and "wf_clone_basecaller_model" not in (params or {})
            and resolved_model in WF_CLONE_MODEL_CONTRACT["accepted_upstream_ids"]):
        normalized["wf_clone_basecaller_model"] = resolved_model

    if canonical_id == "ont_construct_screening":
        run_assembly = normalized.get("run_assembly", False)
        if not isinstance(run_assembly, bool):
            raise ValueError("run_assembly must be boolean")
        normalized["run_assembly"] = run_assembly
        if run_assembly:
            _normalize_wf_clone_controls(normalized)
    elif canonical_id == "wf_clone_validation":
        normalized["run_assembly"] = True
        _normalize_wf_clone_controls(normalized)
    elif canonical_id in EPI2ME_LABS_WORKFLOW_IDS:
        normalized["epi2me_workflow_id"] = canonical_id
        normalized["epi2me_include_optional_containers"] = setting_bool("epi2me_include_optional_containers", False)
        if canonical_id == "wf_bacterial_genomes":
            for flag, default in (("epi2me_isolate", True), ("epi2me_run_prokka", False), ("epi2me_run_bakta", False), ("epi2me_run_amr", False), ("epi2me_run_mlst", False)):
                normalized[flag] = setting_bool(flag, default)
            if normalized.get("epi2me_flye_genome_size") is not None:
                raw_size = str(normalized["epi2me_flye_genome_size"]).strip()
                if raw_size and not re.fullmatch(r"[0-9]+(?:\.[0-9]+)?[kKmMgG]?", raw_size):
                    raise ValueError("epi2me_flye_genome_size must be a positive size like 5m or 5000000")
                if raw_size:
                    normalized["epi2me_flye_genome_size"] = raw_size
                else:
                    normalized.pop("epi2me_flye_genome_size", None)
        elif canonical_id == "wf_amplicon":
            min_len = setting_int("epi2me_min_len", 100, 0, 1_000_000)
            max_len = setting_int("epi2me_max_len", 10000, 1, 10_000_000)
            if min_len > max_len:
                raise ValueError("epi2me_min_len must be less than or equal to epi2me_max_len")
            normalized["epi2me_min_len"] = min_len
            normalized["epi2me_max_len"] = max_len
            normalized["epi2me_min_qscore"] = setting_int("epi2me_min_qscore", 10, 0, 60)
            normalized["epi2me_variant_calling"] = setting_bool("epi2me_variant_calling", True)
        elif canonical_id == "wf_aav_qc":
            itr1_start = setting_int("epi2me_itr1_start", 1, 0, 1_000_000)
            itr1_end = setting_int("epi2me_itr1_end", 145, 1, 1_000_000)
            itr2_start = setting_int("epi2me_itr2_start", 2000, 0, 1_000_000)
            itr2_end = setting_int("epi2me_itr2_end", 2145, 1, 1_000_000)
            if itr1_start >= itr1_end:
                raise ValueError("epi2me_itr1_start must be less than epi2me_itr1_end")
            if itr2_start >= itr2_end:
                raise ValueError("epi2me_itr2_start must be less than epi2me_itr2_end")
            normalized["epi2me_itr1_start"] = itr1_start
            normalized["epi2me_itr1_end"] = itr1_end
            normalized["epi2me_itr2_start"] = itr2_start
            normalized["epi2me_itr2_end"] = itr2_end
        elif canonical_id in {"wf_metagenomics", "wf_16s"}:
            classifier = str(normalized.get("epi2me_classifier") or "kraken2").strip().lower()
            if classifier not in {"kraken2", "minimap2"}:
                raise ValueError("epi2me_classifier must be kraken2 or minimap2")
            normalized["epi2me_classifier"] = classifier
            for str_key in ("epi2me_database_set", "epi2me_database_dir"):
                if normalized.get(str_key) is not None:
                    cleaned = str(normalized[str_key]).strip()
                    if cleaned:
                        normalized[str_key] = cleaned
                    else:
                        normalized.pop(str_key, None)
            if canonical_id == "wf_metagenomics":
                normalized["epi2me_run_amr"] = setting_bool("epi2me_run_amr", False)
        elif canonical_id == "wf_transcriptomes":
            direct_rna = setting_bool("epi2me_direct_rna", False)
            normalized["epi2me_direct_rna"] = direct_rna
            if direct_rna:
                normalized["ont_molecule_type"] = "rna"
            if normalized.get("epi2me_ref_annotation") is not None:
                cleaned = str(normalized["epi2me_ref_annotation"]).strip()
                if cleaned:
                    normalized["epi2me_ref_annotation"] = cleaned
                else:
                    normalized.pop("epi2me_ref_annotation", None)
        elif canonical_id == "wf_single_cell":
            kit_name = str(normalized.get("epi2me_kit_name") or "3prime").strip().lower()
            if kit_name not in {"3prime", "5prime", "multiome"}:
                raise ValueError("epi2me_kit_name must be 3prime, 5prime, or multiome")
            normalized["epi2me_kit_name"] = kit_name
            kit_version = str(normalized.get("epi2me_kit_version") or "v3").strip()
            if not re.fullmatch(r"[A-Za-z0-9._-]+", kit_version):
                raise ValueError("epi2me_kit_version must be a valid kit version identifier")
            normalized["epi2me_kit_version"] = kit_version
            normalized["epi2me_expected_cells"] = setting_int("epi2me_expected_cells", 500, 1, 1_000_000)
            for str_key in ("epi2me_database_dir", "epi2me_ref_annotation"):
                if normalized.get(str_key) is not None:
                    cleaned = str(normalized[str_key]).strip()
                    if cleaned:
                        normalized[str_key] = cleaned
                    else:
                        normalized.pop(str_key, None)
        elif canonical_id == "wf_human_variation":
            for flag, default in (("epi2me_snp", True), ("epi2me_sv", True), ("epi2me_cnv", False), ("epi2me_str", False), ("epi2me_mod", False)):
                normalized[flag] = setting_bool(flag, default)
            if not any(normalized[f] for f in ("epi2me_snp", "epi2me_sv", "epi2me_cnv", "epi2me_str", "epi2me_mod")):
                raise ValueError("wf_human_variation requires at least one analysis enabled (epi2me_snp, epi2me_sv, epi2me_cnv, epi2me_str, or epi2me_mod)")
        elif canonical_id == "wf_somatic_variation":
            tumor_only = setting_bool("epi2me_tumor_only", False)
            normalized["epi2me_tumor_only"] = tumor_only
            normalized["epi2me_sv"] = setting_bool("epi2me_sv", True)
            normalized["epi2me_mod"] = setting_bool("epi2me_mod", False)
            bam_normal = str(normalized.get("epi2me_bam_normal") or "").strip()
            if bam_normal:
                if tumor_only:
                    raise ValueError("epi2me_bam_normal cannot be combined with epi2me_tumor_only=true")
                normalized["epi2me_bam_normal"] = bam_normal
            else:
                normalized.pop("epi2me_bam_normal", None)

    reference_topology = normalized.get("reference_topology")
    if reference_topology in (None, ""):
        normalized.pop("reference_topology", None)
    elif reference_topology not in {"linear", "circular"}:
        raise ValueError("reference_topology must be linear or circular")
    dimer_workflows = {"ont_plasmid_qc", "ont_construct_screening", "ont_fastq_qc", "wf_clone_validation"}
    if canonical_id in dimer_workflows:
        normalized["enable_rotating_reference_frames"] = setting_bool("enable_rotating_reference_frames", True)
        if normalized.get("reference_topology") == "linear":
            # A linear construct has no origin to rotate through. Junction and concatemer screening stay on.
            normalized["enable_rotating_reference_frames"] = False
        normalized["rotation_scan_step_bp"] = setting_int("rotation_scan_step_bp", 1, 1, 10_000)
        normalized["single_ref_split_min_mapq"] = setting_int("single_ref_split_min_mapq", 20, 0, 60)
        normalized["single_ref_split_min_segment_bp"] = setting_int("single_ref_split_min_segment_bp", 250, 1, 1_000_000)
        normalized["single_ref_split_max_query_gap_bp"] = setting_int("single_ref_split_max_query_gap_bp", 500, 0, 1_000_000)

    return normalized
