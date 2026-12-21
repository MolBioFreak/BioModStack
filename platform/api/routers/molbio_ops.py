"""
Molecular biology operations API.
Provides digest, PCR, ligation, mutagenesis, Gibson, and Golden Gate workflows.
"""

from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException, Request, Header, Query
from pydantic import BaseModel, ConfigDict, Field, StrictBool, model_serializer, model_validator, TypeAdapter, AliasChoices
from typing import Any, Dict, List, Literal, Optional
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import load_only
from sqlalchemy import select, func, or_
from sqlalchemy.exc import IntegrityError
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace
from starlette.concurrency import run_in_threadpool
import hashlib
import json
import os
import uuid
from Bio.SeqUtils import MeltingTemp as mt, gc_fraction

from molbio_database import get_molbio_session
from molbio_models import (
    MolecularDocument,
    MolecularOperation,
    MolecularOperationInput,
    MolecularOperationOutput,
    MolecularRevision,
    NucleotideSequence,
    PCRExperiment,
    PCRExperimentRevision,
    Primer,
)
from services.molbio_persistence import (
    IdempotencyConflictError,
    begin_immediate_molbio_write,
    canonical_request_fingerprint,
    create_operation,
    add_operation_edges,
    current_molecular_revision,
    get_pcr_by_idempotency_key,
    persist_pcr_experiment,
    record_generated_sequence,
    record_primer_revision,
    revise_pcr_review_state,
    sequence_snapshot,
    resolve_sequence_operation_params,
    tm_model_revision_identity,
)
from services.molbio_sequence_import import (
    SequenceImportInputError,
    SequenceImportRequest,
    build_sequence_import_preview,
    commit_sequence_import,
)
from services.assembly.common import fragment_provenance_payload, orient_fragment, reverse_complement_end
from services.assembly.gibson import simulate_gibson
from services.assembly.physical_ends import with_unphosphorylated_blunt_ends, write_physical_ends
from services.assembly.product_content import (
    FragmentSource,
    inline_original_length,
    map_product_features,
    pcr_product_content,
    slice_coordinates,
)
from services.assembly.golden_gate import (
    GoldenGateAnalysisLimitError,
    GoldenGateCatalogDigestMismatchError,
    GoldenGateCatalogNotFoundError,
    GoldenGateInvalidDNAError,
    golden_gate_options as catalog_golden_gate_options,
    resolve_golden_gate_enzyme,
    simulate_golden_gate,
)
from services.assembly.junction_sites import observe_junction_sites
from services.assembly.ligation import simulate_ligation
from services.assembly.pydna_gibson import design_gibson
from services.assembly.dnaweaver_gibson import DnaWeaverGibsonPlan, plan_vendor_gibson
from services.assembly.types import (
    AssemblyError,
    AssemblyFragment,
    AssemblyJunction,
    AssemblyProduct,
    FragmentEnd,
    GibsonDesignResult,
    JunctionSpec,
)
from services.assembly.ligation_schemas import (
    AssemblyFragmentEndSchema,
    AssemblyFragmentSchema,
    LigationAssemblyRequest,
)
from services.molbio_primers import (
    DEFAULT_TM_SETTINGS_BY_SEQUENCE_TYPE,
    PrimerDesignCandidateResponse,
    PrimerDesignPairResponse,
    PrimerDesignRequest,
    PrimerDesignResponse,
    PrimerDesignSearchProfile,
    PrimerTmBatchRequest,
    PrimerTmInput,
    PrimerTmOption,
    PrimerTmOptionsResponse,
    PrimerTmResult,
    PrimerTmSaltCorrectionOption,
    PrimerTmSettings,
    SequenceInput,
    TM_ALGORITHM_DEFS,
    TM_SALT_CORRECTION_DEFS,
    _design_candidate,
    _gc_clamp,
    _linear_segment,
    _max_homopolymer_run,
    calculate_gc_percent,
    calculate_primer_tm_result,
    clean_inline_sequence,
    clean_primer_sequence,
    default_tm_settings_for_sequence_type,
    design_primer_pairs_for_request,
    infer_primer_sequence_type,
    normalize_sequence_type,
    tm_algorithm_capabilities,
)
from services.molbio_ops import pcr_product, apply_mutations, reverse_complement, clean_sequence
from services.primer_thermo import PrimerThermoError, PrimerThermoRequest, PrimerThermoResponse, analyze_primer_thermo
from services.primer_qc import evaluate_primer_pair_qc, evaluate_primer_qc, _evaluate_primer_qc_canonical, PrimerQcProfile, PRIMER_QC_PROFILE
from services.nucleotide_validation import canonicalize_nucleotide_sequence
from services.annotation_sources import (
    AnnotationSourceAmbiguityError,
    AnnotationSourceAuthenticationError,
    AnnotationSourceConfigurationError,
    AnnotationSourceError,
    AnnotationSourceResponseError,
    AnnotationSourceValidationError,
    fetch_addgene_genbank,
    fetch_ncbi_genbank,
)
from services.sequence_alignment import (
    AlignmentSettings,
    SequenceAlignmentError,
    align_sequences,
)
from database import Job, MolBioNgsReceipt, NgsComparisonPanelReceipt, get_session
from services.job_result_roots import resolve_persisted_job_result_root
from services.molbio_ngs_workup import project_ngs_workup, safe_comparison_panel_root
from services.molbio_ngs_receipts import (
    _snapshot_sequence,
    consume_molbio_ngs_receipt,
    issue_molbio_ngs_receipt,
    serialize_molbio_ngs_receipt,
    validate_molbio_ngs_receipt,
)
from services.ngs_comparison_panels import issue_comparison_panel_receipt, list_approved_panels, seed_approved_panel
from services.sequence_qc_manifest import (
    SequenceQcManifestError,
    find_canonical_fastq_manifest,
    find_manifest_in_result_root,
    load_sequence_qc_manifest,
    read_manifest_json_nofollow,
)


router = APIRouter(prefix="/api/molbio", tags=["molbio"])


def _load_job_sequence_qc_manifest(job: Any, result_root: Path) -> dict[str, Any]:
    params = job.params if isinstance(job.params, dict) else {}
    workflow_id = str(
        params.get("ont_workflow_id")
        or params.get("ont_request_workflow_id")
        or params.get("workflow_id")
        or ""
    )
    manifest_path = (
        find_canonical_fastq_manifest(result_root)
        if workflow_id == "ont_fastq_qc"
        else find_manifest_in_result_root(result_root)
    )
    _document, manifest_bytes, _digest, _size = read_manifest_json_nofollow(manifest_path)
    return load_sequence_qc_manifest(
        manifest_path,
        raw_bytes=manifest_bytes,
        expected_job_id=str(job.id),
        expected_workflow_id=workflow_id,
        expected_input_mode=str(params.get("ont_input_mode") or params.get("input_mode") or ""),
        expected_analysis_status="completed",
    )


class ApprovedPanelEntryRequest(BaseModel):
    sequence_id: str = Field(min_length=1)
    revision_id: str = Field(min_length=1)
    role: Literal["host", "plasmid_decoy"]


class ApprovedPanelSeedRequest(BaseModel):
    entries: list[ApprovedPanelEntryRequest] = Field(min_length=1, max_length=64)


class ComparisonPanelReceiptRequest(BaseModel):
    expected_receipt_id: str = Field(min_length=1)


class NgsReceiptRequest(BaseModel):
    """Require an explicit historical revision or an explicit current-head choice."""

    model_config = ConfigDict(extra="forbid", strict=True, hide_input_in_errors=True)

    revision_id: str | None = Field(default=None, min_length=1, max_length=255)
    use_current_revision: StrictBool = False

    @model_validator(mode="after")
    def require_explicit_revision_selector(self) -> "NgsReceiptRequest":
        if bool(self.revision_id) == bool(self.use_current_revision):
            raise ValueError(
                "provide exactly one of revision_id or use_current_revision=true"
            )
        return self


class MolecularRevisionSummaryResponse(BaseModel):
    model_config = ConfigDict(extra="forbid")

    id: str
    revision_id: str
    sequence_id: str
    revision_number: int
    change_kind: str
    content_sha256: str
    content_length: int
    topology: Literal["circular", "linear"]
    created_at: datetime
    created_by: str | None
    is_current: bool


class MolecularRevisionDetailResponse(MolecularRevisionSummaryResponse):
    snapshot: dict[str, Any]
    provenance: dict[str, Any]
    operation_id: str | None


def _require_panel_seed_authority(value: str | None) -> str:
    configured = os.getenv("BMS_NGS_PANEL_SEED_KEY", "")
    if not configured or value != configured:
        raise HTTPException(status_code=403, detail="approved comparison-panel seeding is disabled or unauthorized")
    return "restricted_data_seed"


@router.get("/ngs-comparison-panels")
async def get_approved_ngs_comparison_panels(session: AsyncSession = Depends(get_session)) -> dict[str, Any]:
    """Normal operators receive opaque approved IDs and server labels only."""
    panels = await list_approved_panels(session)
    return {"schema": "bms.ngs.approved-comparison-panels.v1", "panels": [
        {"id": panel.id, "version": panel.version, "status": panel.status, "label": panel.label,
         "snapshot_sha256": panel.snapshot_sha256}
        for panel in panels
    ], "absence_label": "No approved comparison panels are available." if not panels else None}


@router.post("/admin/ngs-comparison-panels", status_code=201)
async def seed_approved_ngs_comparison_panel(
    payload: ApprovedPanelSeedRequest,
    x_bms_ngs_panel_seed_key: str | None = Header(default=None),
    molbio_session: AsyncSession = Depends(get_molbio_session),
    session: AsyncSession = Depends(get_session),
) -> dict[str, Any]:
    actor = _require_panel_seed_authority(x_bms_ngs_panel_seed_key)
    entries: list[dict[str, Any]] = []
    for entry in payload.entries:
        revision = await molbio_session.get(MolecularRevision, entry.revision_id)
        sequence = await molbio_session.get(NucleotideSequence, entry.sequence_id)
        if revision is None or sequence is None or revision.document_id != sequence.id:
            raise HTTPException(status_code=422, detail="panel entries must name a saved sequence and its immutable revision")
        entries.append({"sequence_id": sequence.id, "revision": revision, "role": entry.role, "sequence_name": sequence.name})
    try:
        panel = await seed_approved_panel(session, entries=entries, actor=actor)
        await session.commit()
    except ValueError as exc:
        await session.rollback()
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    return {"id": panel.id, "version": panel.version, "status": panel.status, "label": panel.label,
            "snapshot_sha256": panel.snapshot_sha256}


@router.post("/ngs-comparison-panels/{panel_id}/receipts", status_code=201)
async def issue_ngs_comparison_panel_receipt(
    panel_id: str,
    payload: ComparisonPanelReceiptRequest,
    session: AsyncSession = Depends(get_session),
) -> dict[str, Any]:
    try:
        # Panel issuance proves the expected receipt without consuming it. Only
        # atomic final job creation may burn either one-time authority.
        await validate_molbio_ngs_receipt(
            session, receipt_id=payload.expected_receipt_id
        )
        receipt = await issue_comparison_panel_receipt(session, panel_id=panel_id, expected_receipt_id=payload.expected_receipt_id)
        await session.commit()
    except ValueError as exc:
        await session.rollback()
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    return {"schema": "bms.ngs.comparison-panel-receipt.v1", "receipt_id": receipt.id,
            "panel_id": receipt.panel_id, "panel_version": receipt.panel_version,
            "panel_snapshot_sha256": receipt.panel_snapshot_sha256, "expires_at": receipt.expires_at.isoformat() + "Z"}


@router.post("/sequences/import/preview")
async def preview_sequence_import(payload: SequenceImportRequest) -> dict[str, Any]:
    """Parse a bounded import source without mutating either MolBio data plane."""

    try:
        return await run_in_threadpool(build_sequence_import_preview, payload)
    except ValueError as exc:
        # Request-model validation handles shape errors. This guard covers only
        # bounded canonicalization failures raised while building the report.
        raise HTTPException(status_code=422, detail="sequence import preview failed validation") from exc


class SaveNgsConsensusRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    job_id: str = Field(min_length=1, max_length=128)
    project_id: str | None = Field(default=None, max_length=128)
    name: str | None = Field(default=None, max_length=255)
    description: str | None = Field(default=None, max_length=2000)
    topology: Literal["circular", "linear"] | None = None
    include_plannotate_annotations: bool = True
    consensus_source: str | None = Field(default=None, max_length=255)
    record_name: str | None = Field(default=None, max_length=255)


def _safe_confined_file(root: Path, relative: Path) -> Path | None:
    """Return an existing regular file confined inside root without traversing symlinks."""
    if relative.is_absolute() or ".." in relative.parts:
        return None
    cursor = root
    for part in relative.parts:
        cursor = cursor / part
        if cursor.is_symlink():
            return None
    if not cursor.is_file():
        return None
    try:
        resolved = cursor.resolve(strict=True)
        resolved.relative_to(root.resolve(strict=True))
    except (OSError, ValueError):
        return None
    return resolved


def _find_confined_match(root: Path, directory: str, suffix: str) -> Path | None:
    base = root / directory
    if not base.is_dir() or base.is_symlink():
        return None
    try:
        children = sorted(p for p in base.iterdir() if p.name.endswith(suffix) and not p.is_symlink() and p.is_file())
    except OSError:
        return None
    if not children:
        return None
    return _safe_confined_file(root, children[0].relative_to(root))


def _parse_plannotate_gbk(path: Path) -> tuple[str, str, str | None, list[dict[str, Any]]]:
    """Parse consensus sequence, name, topology, and pLannotate features from a GenBank file."""
    from Bio import SeqIO

    record = next(iter(SeqIO.parse(str(path), "genbank")), None)
    if record is None:
        return "", "", None, []
    seq = clean_sequence(str(record.seq))
    seq_len = len(seq)
    rec_name = str(record.name or record.id or "").strip()
    raw_topo = str(record.annotations.get("topology") or "").strip().lower()
    topo = raw_topo if raw_topo in {"circular", "linear"} else None
    features: list[dict[str, Any]] = []
    for idx, feat in enumerate(getattr(record, "features", []) or [], start=1):
        ftype = str(getattr(feat, "type", "misc_feature") or "misc_feature")
        if ftype.lower() == "source":
            continue
        loc = getattr(feat, "location", None)
        if loc is None:
            continue
        parts = list(getattr(loc, "parts", None) or [loc])
        segments: list[dict[str, int]] = []
        for part in parts:
            try:
                s = max(0, min(seq_len, int(part.start)))
                e = max(0, min(seq_len, int(part.end)))
            except (TypeError, ValueError, AttributeError):
                continue
            if e > s:
                segments.append({"start": s, "end": e})
        if not segments:
            continue
        quals = {
            str(k): [str(v) for v in vals] if isinstance(vals, (list, tuple)) else [str(vals)]
            for k, vals in (getattr(feat, "qualifiers", {}) or {}).items()
        }
        label = (
            (quals.get("label") or [None])[0]
            or (quals.get("gene") or [None])[0]
            or (quals.get("product") or [None])[0]
            or (quals.get("note") or [None])[0]
            or ftype
        )
        raw_strand = getattr(loc, "strand", 1)
        strand = -1 if raw_strand == -1 else 1
        features.append({
            "id": f"plannotate-{idx}",
            "name": str(label)[:200],
            "type": ftype,
            "start": min(seg["start"] for seg in segments),
            "end": max(seg["end"] for seg in segments),
            "strand": strand,
            "segments": segments,
            "qualifiers": quals,
            "provenance": {"source": "plannotate_gbk", "filename": path.name},
        })
    return seq, rec_name, topo, features


def _parse_bed_or_gff_features(path: Path, seq_len: int) -> list[dict[str, Any]]:
    features: list[dict[str, Any]] = []
    is_gff = path.name.lower().endswith((".gff", ".gff3"))
    for idx, raw_line in enumerate(path.read_text(encoding="utf-8", errors="replace").splitlines(), start=1):
        line = raw_line.strip()
        if not line or line.startswith("#"):
            continue
        cols = line.split("\t")
        if is_gff and len(cols) >= 9:
            try:
                start = max(0, int(cols[3]) - 1)
                end = min(seq_len, int(cols[4]))
            except ValueError:
                continue
            if end <= start:
                continue
            ftype = cols[2] or "misc_feature"
            strand = -1 if cols[6].strip() == "-" else 1
            attrs = {}
            for pair in cols[8].split(";"):
                if "=" in pair:
                    k, v = pair.split("=", 1)
                    attrs[k.strip()] = v.strip()
            name = attrs.get("Name") or attrs.get("gene") or attrs.get("ID") or ftype
            features.append({
                "id": f"plannotate-gff-{idx}",
                "name": name[:200],
                "type": ftype,
                "start": start,
                "end": end,
                "strand": strand,
                "segments": [{"start": start, "end": end}],
                "provenance": {"source": "plannotate_gff", "filename": path.name},
            })
        elif not is_gff and len(cols) >= 4:
            try:
                start = max(0, int(cols[1]))
                end = min(seq_len, int(cols[2]))
            except ValueError:
                continue
            if end <= start:
                continue
            strand = -1 if len(cols) > 5 and cols[5].strip() == "-" else (-1 if len(cols) > 4 and cols[4].strip() == "-" else 1)
            features.append({
                "id": f"plannotate-bed-{idx}",
                "name": cols[3].strip()[:200] or "misc_feature",
                "type": "misc_feature",
                "start": start,
                "end": end,
                "strand": strand,
                "segments": [{"start": start, "end": end}],
                "provenance": {"source": "plannotate_bed", "filename": path.name},
            })
    return features


def _extract_ngs_consensus_for_molbio(
    result_root: Path,
    *,
    include_plannotate_annotations: bool,
    preferred_consensus_source: str | None = None,
    record_name: str | None = None,
) -> dict[str, Any]:
    """Extract consensus sequence, topology, and optional pLannotate annotations from a job root."""
    from services.sequence_alignment import parse_fasta_records

    summary_doc: dict[str, Any] | None = None
    summary_rel_path: str | None = None
    for rel in ("assembly/adapter/plasmid_summary/summary.json", "fastq_qc/plasmid_summary/summary.json"):
        candidate = _safe_confined_file(result_root, Path(rel))
        if candidate is not None:
            try:
                parsed = json.loads(candidate.read_text(encoding="utf-8"))
                if isinstance(parsed, dict):
                    summary_doc = parsed
                    summary_rel_path = rel
                    break
            except (OSError, ValueError):
                pass

    gbk_path = (
        _find_confined_match(result_root, "assembly/wf_clone_out", ".annotations.gbk")
        or _find_confined_match(result_root, "assembly/wf_clone_out", ".gbk")
        or _find_confined_match(result_root, "fastq_qc", ".annotations.gbk")
    )
    fasta_path = (
        _find_confined_match(result_root, "assembly/wf_clone_out", ".final.fasta")
        or _safe_confined_file(result_root, Path("fastq_qc/fastq_consensus.fasta"))
        or _find_confined_match(result_root, "assembly/adapter", ".consensus.fasta")
        or _find_confined_match(result_root, "fastq_qc", ".consensus.fasta")
    )
    bed_or_gff_path = (
        _find_confined_match(result_root, "assembly/wf_clone_out", ".annotations.bed")
        or _find_confined_match(result_root, "assembly/wf_clone_out", ".annotations.gff3")
        or _find_confined_match(result_root, "assembly/wf_clone_out", ".annotations.gff")
        or _find_confined_match(result_root, "fastq_qc", ".annotations.bed")
    )

    sequence = ""
    detected_name = ""
    detected_topology: str | None = None
    features: list[dict[str, Any]] = []
    features_source = "none"
    consensus_source = ""

    def _select_fasta_record(records: list[tuple[str, str]]) -> tuple[str, str]:
        if record_name:
            target = record_name.strip()
            for header, raw_seq in records:
                token = header.split()[0] if header else ""
                if header.strip() == target or token == target:
                    return header, raw_seq
        return records[0]

    # Honor explicit consensus_source selection pin if provided and confined
    if preferred_consensus_source:
        pinned_rel = preferred_consensus_source.strip()
        if pinned_rel in {"plasmid_summary/summary.json", summary_rel_path} and summary_doc is not None:
            consensus_block = summary_doc.get("consensus") if isinstance(summary_doc.get("consensus"), dict) else {}
            if isinstance(consensus_block.get("sequence"), str):
                sequence = clean_sequence(consensus_block["sequence"])
                if sequence:
                    consensus_source = "plasmid_summary/summary.json"
                    detected_name = str(summary_doc.get("sample") or consensus_block.get("name") or "").strip()
                    if summary_doc.get("topology") in {"circular", "linear"}:
                        detected_topology = str(summary_doc["topology"])
        else:
            pinned_file = _safe_confined_file(result_root, Path(pinned_rel))
            if pinned_file is not None:
                lower_name = pinned_file.name.lower()
                if lower_name.endswith((".gbk", ".gb")):
                    try:
                        gbk_seq, gbk_name, gbk_topo, gbk_features = _parse_plannotate_gbk(pinned_file)
                        if gbk_seq:
                            sequence = gbk_seq
                            detected_name = gbk_name
                            detected_topology = gbk_topo
                            consensus_source = str(pinned_file.relative_to(result_root))
                        if include_plannotate_annotations and gbk_features:
                            features = gbk_features
                            features_source = "plannotate_gbk"
                    except Exception:
                        pass
                elif lower_name.endswith(".json"):
                    try:
                        parsed = json.loads(pinned_file.read_text(encoding="utf-8"))
                        if isinstance(parsed, dict):
                            consensus_block = parsed.get("consensus") if isinstance(parsed.get("consensus"), dict) else {}
                            if isinstance(consensus_block.get("sequence"), str):
                                sequence = clean_sequence(consensus_block["sequence"])
                                if sequence:
                                    consensus_source = str(pinned_file.relative_to(result_root))
                                    detected_name = str(parsed.get("sample") or consensus_block.get("name") or "").strip()
                                    if parsed.get("topology") in {"circular", "linear"}:
                                        detected_topology = str(parsed["topology"])
                    except (OSError, ValueError):
                        pass
                else:
                    try:
                        records = parse_fasta_records(pinned_file.read_text(encoding="utf-8", errors="replace"))
                        if records:
                            header, raw_seq = _select_fasta_record(records)
                            sequence = clean_sequence(raw_seq)
                            detected_name = header.split()[0] if header else pinned_file.stem
                            consensus_source = str(pinned_file.relative_to(result_root))
                    except OSError:
                        pass

    # Prefer plasmid_summary/summary.json consensus.sequence FIRST (matching AlignmentPanel preview)
    if not sequence and summary_doc is not None:
        consensus_block = summary_doc.get("consensus") if isinstance(summary_doc.get("consensus"), dict) else {}
        if isinstance(consensus_block.get("sequence"), str):
            candidate_seq = clean_sequence(consensus_block["sequence"])
            if candidate_seq:
                sequence = candidate_seq
                consensus_source = "plasmid_summary/summary.json"
        if not detected_name:
            detected_name = str(summary_doc.get("sample") or consensus_block.get("name") or "").strip()
        if detected_topology is None and summary_doc.get("topology") in {"circular", "linear"}:
            detected_topology = str(summary_doc["topology"])

    if gbk_path is not None:
        try:
            gbk_seq, gbk_name, gbk_topo, gbk_features = _parse_plannotate_gbk(gbk_path)
            if not sequence and gbk_seq:
                sequence = gbk_seq
                detected_name = detected_name or gbk_name
                detected_topology = detected_topology or gbk_topo
                consensus_source = str(gbk_path.relative_to(result_root))
            if include_plannotate_annotations and not features and gbk_features and (not sequence or not gbk_seq or len(gbk_seq) == len(sequence)):
                features = gbk_features
                features_source = "plannotate_gbk"
        except Exception:
            pass

    if not sequence and fasta_path is not None:
        try:
            records = parse_fasta_records(fasta_path.read_text(encoding="utf-8", errors="replace"))
            if records:
                header, raw_seq = _select_fasta_record(records)
                sequence = clean_sequence(raw_seq)
                detected_name = detected_name or (header.split()[0] if header else fasta_path.stem)
                consensus_source = str(fasta_path.relative_to(result_root))
        except OSError:
            pass

    if summary_doc is not None:
        consensus_block = summary_doc.get("consensus") if isinstance(summary_doc.get("consensus"), dict) else {}
        if not detected_name:
            detected_name = str(summary_doc.get("sample") or consensus_block.get("name") or "").strip()
        if detected_topology is None and summary_doc.get("topology") in {"circular", "linear"}:
            detected_topology = str(summary_doc["topology"])
        if include_plannotate_annotations and not features and isinstance(summary_doc.get("features"), list) and sequence:
            seq_len = len(sequence)
            for idx, feat in enumerate(summary_doc["features"], start=1):
                if not isinstance(feat, dict):
                    continue
                try:
                    start = max(0, int(feat["start"]))
                    end = min(seq_len, int(feat["end"]))
                except (KeyError, TypeError, ValueError):
                    continue
                if end <= start:
                    continue
                features.append({
                    "id": f"plannotate-summary-{idx}",
                    "name": str(feat.get("name") or "misc_feature")[:200],
                    "type": str(feat.get("type") or "misc_feature"),
                    "start": start,
                    "end": end,
                    "strand": -1 if feat.get("strand") == -1 else 1,
                    "segments": [{"start": start, "end": end}],
                    "provenance": {"source": "plasmid_summary", "features_source": summary_doc.get("features_source")},
                })
            if features:
                features_source = "plasmid_summary"

    if include_plannotate_annotations and not features and bed_or_gff_path is not None and sequence:
        try:
            parsed_feats = _parse_bed_or_gff_features(bed_or_gff_path, len(sequence))
            if parsed_feats:
                features = parsed_feats
                features_source = "plannotate_gff" if bed_or_gff_path.name.lower().endswith((".gff", ".gff3")) else "plannotate_bed"
        except OSError:
            pass

    return {
        "sequence": sequence,
        "detected_name": detected_name,
        "detected_topology": detected_topology,
        "features": features if include_plannotate_annotations else [],
        "features_source": features_source if include_plannotate_annotations else "excluded",
        "consensus_source": consensus_source,
    }


@router.post("/sequences/from-ngs-consensus", status_code=201)
async def save_ngs_consensus_to_molbio(
    payload: SaveNgsConsensusRequest,
    request: Request,
    core_session: AsyncSession = Depends(get_session),
    molbio_session: AsyncSession = Depends(get_molbio_session),
) -> dict[str, Any]:
    """Import an NGS job's consensus FASTA + optional pLannotate annotations into MolBio.

    Creates a new NucleotideSequence + immutable MolecularRevision and optionally
    links it to a Project's MolBio/NGS domain state (or external receipt fallback).
    """
    from urllib.parse import urlencode
    from services.job_result_roots import JobResultRootError
    from services.molbio_persistence import record_sequence_revision

    job = await core_session.get(Job, payload.job_id)
    if job is None:
        raise HTTPException(status_code=404, detail={"code": "job_not_found", "message": "NGS job not found"})
    try:
        result_root = resolve_persisted_job_result_root(job)
    except JobResultRootError as exc:
        raise HTTPException(
            status_code=404,
            detail={"code": "result_root_unavailable", "message": str(exc)},
        ) from exc

    extracted = await run_in_threadpool(
        _extract_ngs_consensus_for_molbio,
        result_root,
        include_plannotate_annotations=payload.include_plannotate_annotations,
        preferred_consensus_source=payload.consensus_source,
        record_name=payload.record_name,
    )
    sequence_text = extracted["sequence"]
    if not sequence_text:
        raise HTTPException(
            status_code=404,
            detail={"code": "consensus_not_found", "message": "No consensus sequence artifact was found for this job."},
        )

    params = job.params if isinstance(job.params, dict) else {}
    workflow_id = str(params.get("ont_workflow_id") or params.get("workflow_id") or job.model_id or "").lower()
    default_topology = "circular" if any(k in workflow_id for k in ("plasmid", "clone")) else "linear"
    topology = payload.topology or extracted["detected_topology"] or default_topology
    is_circular = topology == "circular"
    seq_name = (
        (payload.name or "").strip()
        or extracted["detected_name"]
        or f"{job.name or job.id} consensus"
    )[:255]
    description = (
        (payload.description or "").strip()
        or f"Consensus imported from NGS job {job.id} ({extracted['consensus_source'] or 'published output'})"
    )

    seq_id = str(uuid.uuid4())
    gc_pct = round(float(gc_fraction(sequence_text) * 100.0), 2) if sequence_text else 0.0
    seq_row = NucleotideSequence(
        id=seq_id,
        name=seq_name,
        description=description,
        sequence=sequence_text,
        sequence_type="dna",
        molecule_strandedness="double",
        molecule_orientation="not_applicable",
        is_circular=is_circular,
        length=len(sequence_text),
        features=extracted["features"],
        primers=[],
        source_file=extracted["consensus_source"] or None,
        operation="ngs_consensus_import",
        operation_params={
            "source_job_id": job.id,
            "consensus_source": extracted["consensus_source"],
            "features_source": extracted["features_source"],
            "include_plannotate_annotations": payload.include_plannotate_annotations,
        },
        version=1,
        gc_content=gc_pct,
    )
    await begin_immediate_molbio_write(molbio_session)
    molbio_session.add(seq_row)
    revision = await record_sequence_revision(
        molbio_session,
        seq_row,
        change_kind="create",
        provenance={
            "source_kind": "ngs_consensus",
            "source_job_id": job.id,
            "consensus_source": extracted["consensus_source"],
            "features_source": extracted["features_source"],
            "project_id": payload.project_id,
        },
    )
    await molbio_session.commit()

    project_linked = False
    project_link_mode: str | None = None
    project_link_error: str | None = None
    if payload.project_id:
        try:
            from contextlib import asynccontextmanager
            from experiment_database import get_experiment_session
            from experiment_models import ExperimentAggregateHead
            from molbio_ngs_database import get_molbio_ngs_session
            from molbio_ngs_models import MolBioNGSDomainState, MolBioNGSDomainStateMember
            from molbio_ngs_services import StateMember, save_state_revision
            from services.molbio_ngs_member_receipts import (
                persist_member_receipt,
                resolve_molecular_revision_receipt,
            )

            @asynccontextmanager
            async def _open_optional_session(dep_fn):
                fn = (
                    request.app.dependency_overrides.get(dep_fn, dep_fn)
                    if getattr(request, "app", None)
                    else dep_fn
                )
                gen = fn()
                try:
                    yield await gen.__anext__()
                finally:
                    await gen.aclose()

            async with _open_optional_session(get_experiment_session) as exp_session:
                project_head = (
                    await exp_session.execute(
                        select(ExperimentAggregateHead).where(
                            ExperimentAggregateHead.aggregate_id == payload.project_id,
                            ExperimentAggregateHead.aggregate_kind == "workspace",
                        )
                    )
                ).scalar_one_or_none()
                if project_head is not None:
                    dom_heads = (
                        await exp_session.execute(
                            select(ExperimentAggregateHead).where(
                                ExperimentAggregateHead.workspace_id == payload.project_id,
                                ExperimentAggregateHead.aggregate_kind == "domain_experiment",
                            ).order_by(ExperimentAggregateHead.updated_at.desc())
                        )
                    ).scalars().all()
                    dom_by_id = {d.aggregate_id: d for d in dom_heads}
                    if dom_by_id:
                        async with _open_optional_session(get_molbio_ngs_session) as native_session:
                            states = (
                                await native_session.execute(
                                    select(MolBioNGSDomainState).where(
                                        MolBioNGSDomainState.global_domain_experiment_id.in_(list(dom_by_id.keys()))
                                    )
                                )
                            ).scalars().all()
                            if states:
                                state = states[0]
                                dom_head = dom_by_id[state.global_domain_experiment_id]
                                resolved_receipt = await resolve_molecular_revision_receipt(
                                    molbio_session,
                                    sequence_id=seq_row.id,
                                    revision_id=revision.id,
                                )
                                receipt = await persist_member_receipt(native_session, resolved_receipt)
                                existing_members: list[StateMember] = []
                                if state.current_state_revision_id:
                                    rows = (
                                        await native_session.execute(
                                            select(MolBioNGSDomainStateMember).where(
                                                MolBioNGSDomainStateMember.state_revision_id == state.current_state_revision_id
                                            )
                                        )
                                    ).scalars().all()
                                    existing_members = [
                                        StateMember(
                                            receipt_id=m.receipt_id,
                                            role=m.role,
                                            ordinal=m.ordinal,
                                            sample_revision_id=m.sample_revision_id,
                                        )
                                        for m in rows
                                    ]
                                next_ord = max((-1, *[m.ordinal for m in existing_members])) + 1
                                existing_members.append(
                                    StateMember(
                                        receipt_id=receipt.receipt_id,
                                        role="molecular_expected_construct",
                                        ordinal=next_ord,
                                        sample_revision_id=None,
                                    )
                                )
                                default_state_payload = {
                                    "schema": "bms.molbio-ngs.domain-state-revision.v1",
                                    "design": {"sample_revision_ids": [], "conditions": [], "replicates": [], "expected_molecule_roles": []},
                                    "reference_policy": {"required_roles": [], "coordinate_policy": "exact_revision"},
                                    "acquisition_policy": {"platform": "none", "required_terminal_manifest": True},
                                    "analysis_policy": {"allowed_workflow_ids": [], "required_manifest_schemas": []},
                                    "assessment_policy": {"rule_id": "server-owned-rule", "completion_is_scientific_pass": False},
                                    "notes": "",
                                }
                                if state.current_state_revision_id:
                                    from molbio_ngs_models import MolBioNGSDomainStateRevision
                                    cur_rev = await native_session.get(MolBioNGSDomainStateRevision, state.current_state_revision_id)
                                    if cur_rev is not None and cur_rev.canonical_payload:
                                        try:
                                            default_state_payload = json.loads(cur_rev.canonical_payload)
                                        except ValueError:
                                            pass
                                await save_state_revision(
                                    native_session,
                                    core_session=core_session,
                                    global_domain_experiment_id=state.global_domain_experiment_id,
                                    global_domain_experiment_revision_id=str(dom_head.current_revision_id),
                                    payload=default_state_payload,
                                    members=existing_members,
                                    expected_head_generation=int(state.head_generation),
                                    parent_revision_id=state.current_state_revision_id,
                                    idempotency_key=f"ngs-consensus-save:{job.id}:{revision.id}",
                                )
                                await native_session.commit()
                                project_linked = True
                                project_link_mode = "domain_state_member"
        except Exception as exc:
            import logging
            logging.getLogger(__name__).warning("Failed to link NGS consensus %s to project %s: %s", seq_row.id, payload.project_id, exc, exc_info=True)
            project_linked = False
            project_link_error = str(exc)

    query_params: dict[str, str] = {
        "molbio_sequence_id": seq_row.id,
        "molbio_revision_id": revision.id,
    }
    if payload.project_id:
        query_params["project_id"] = payload.project_id
    return {
        "schema": "bms.molbio.ngs-consensus-save.v1",
        "sequence_id": seq_row.id,
        "revision_id": revision.id,
        "name": seq_row.name,
        "length": seq_row.length,
        "is_circular": seq_row.is_circular,
        "topology": topology,
        "gc_content": seq_row.gc_content,
        "feature_count": len(extracted["features"]),
        "features_source": extracted["features_source"],
        "consensus_source": extracted["consensus_source"],
        "source_job_id": job.id,
        "project_id": payload.project_id,
        "project_linked": project_linked,
        "project_link_mode": project_link_mode,
        "project_link_error": project_link_error,
        "designer_href": "/designer?" + urlencode(query_params),
    }


@router.post("/sequences/import/commit", status_code=201)
async def commit_sequence_import_route(
    payload: SequenceImportRequest,
    idempotency_key: str | None = Header(default=None, alias="Idempotency-Key"),
    molbio_session: AsyncSession = Depends(get_molbio_session),
) -> dict[str, Any]:
    """Commit a valid server preview as one MolBio SQLite transaction."""

    try:
        return await commit_sequence_import(
            molbio_session,
            payload,
            idempotency_key=idempotency_key,
        )
    except SequenceImportInputError as exc:
        await molbio_session.rollback()
        detail = exc.preview if exc.preview is not None else {
            "code": exc.code, "message": str(exc), "record_ordinal": exc.record_ordinal,
        }
        raise HTTPException(status_code=422, detail=detail) from exc
    except IdempotencyConflictError as exc:
        await molbio_session.rollback()
        raise HTTPException(
            status_code=409,
            detail={"code": "IDEMPOTENCY_CONFLICT", "message": str(exc)},
        ) from exc
    except ValueError as exc:
        await molbio_session.rollback()
        raise HTTPException(status_code=422, detail=str(exc)) from exc


def _revision_summary(revision: MolecularRevision | SimpleNamespace, *, current_revision_id: str | None) -> dict[str, Any]:
    snapshot = revision.snapshot if isinstance(revision.snapshot, dict) else {}
    topology = str(snapshot.get("topology") or "").strip().lower()
    if topology not in {"circular", "linear"}:
        is_circular = snapshot.get("is_circular")
        if isinstance(is_circular, bool):
            topology = "circular" if is_circular else "linear"
        else:
            raise HTTPException(
                status_code=409,
                detail="Immutable molecular revision is missing a valid topology",
            )
    return {
        "id": revision.id,
        "revision_id": revision.id,
        "sequence_id": revision.document_id,
        "revision_number": revision.revision_number,
        "change_kind": revision.change_kind,
        "content_sha256": revision.content_sha256,
        "content_length": revision.content_length,
        "topology": topology,
        "created_at": revision.created_at,
        "created_by": revision.created_by,
        "is_current": revision.id == current_revision_id,
    }


@router.get(
    "/sequences/{sequence_id}/revisions",
    response_model=list[MolecularRevisionSummaryResponse],
)
async def list_sequence_revisions(
    sequence_id: str,
    molbio_session: AsyncSession = Depends(get_molbio_session),
    limit: Optional[int] = None,
    offset: int = 0,
) -> list[dict[str, Any]]:
    document = await molbio_session.get(MolecularDocument, sequence_id)
    if document is None:
        raise HTTPException(status_code=404, detail="Molecular document not found")
    if offset < 0 or (limit is not None and not 1 <= limit <= 500):
        raise HTTPException(status_code=422, detail="offset must be nonnegative and limit must be 1..500")
    fields = ("id", "document_id", "revision_number", "change_kind", "content_sha256",
              "content_length", "created_at", "created_by")
    query = select(
        *(getattr(MolecularRevision, field) for field in fields),
        MolecularRevision.snapshot["topology"].label("topology"),
        MolecularRevision.snapshot["is_circular"].label("is_circular"),
        func.json_type(MolecularRevision.snapshot, "$.is_circular").label("circular_type"),
    ).where(MolecularRevision.document_id == sequence_id).order_by(
        MolecularRevision.revision_number.desc()
    ).offset(offset)
    if limit is not None:
        query = query.limit(limit)
    rows = (await molbio_session.execute(query)).mappings()
    return [
        _revision_summary(SimpleNamespace(
            **{field: row[field] for field in fields},
            snapshot={"topology": row["topology"], "is_circular":
                      row["circular_type"] == "true" if row["circular_type"] in {"true", "false"}
                      else row["is_circular"]},
        ), current_revision_id=document.current_revision_id)
        for row in rows
    ]


@router.get(
    "/sequences/{sequence_id}/revisions/{revision_id}",
    response_model=MolecularRevisionDetailResponse,
)
async def get_sequence_revision(
    sequence_id: str,
    revision_id: str,
    molbio_session: AsyncSession = Depends(get_molbio_session),
) -> dict[str, Any]:
    revision = await molbio_session.get(MolecularRevision, revision_id)
    if revision is None or revision.document_id != sequence_id:
        raise HTTPException(status_code=404, detail="Saved molecular sequence revision not found")
    document = await molbio_session.get(MolecularDocument, sequence_id)
    detail = _revision_summary(
        revision,
        current_revision_id=document.current_revision_id if document is not None else None,
    )
    snapshot = dict(revision.snapshot)
    if "operation_params" in snapshot:
        snapshot["operation_params"] = await resolve_sequence_operation_params(
            molbio_session, snapshot["operation_params"],
        )
    detail.update(
        {
            "snapshot": snapshot,
            "provenance": revision.provenance,
            "operation_id": revision.operation_id,
        }
    )
    return detail


@router.get("/sequences/{sequence_id}/ngs-workup")
async def get_sequence_ngs_workup(
    sequence_id: str,
    molbio_session: AsyncSession = Depends(get_molbio_session),
    session: AsyncSession = Depends(get_session),
    limit: Optional[int] = None,
    offset: int = 0,
) -> dict[str, Any]:
    """Return only validated NGS evidence explicitly receipt-bound to this revision."""
    sequence = await molbio_session.get(NucleotideSequence, sequence_id)
    revision = await current_molecular_revision(molbio_session, sequence_id) if sequence else None
    if sequence is None or revision is None:
        raise HTTPException(status_code=404, detail="Saved molecular sequence or immutable revision not found")
    if offset < 0 or (limit is not None and not 1 <= limit <= 500):
        raise HTTPException(status_code=422, detail="offset must be nonnegative and limit must be 1..500")
    query = (
        select(Job, MolBioNgsReceipt)
        .join(MolBioNgsReceipt, MolBioNgsReceipt.consumed_job_id == Job.id)
        .where(Job.model_id == "nanopore", MolBioNgsReceipt.sequence_id == sequence_id)
        .where(MolBioNgsReceipt.id == Job.params["molbio_revision_binding"]["receipt_id"].as_string())
        .order_by(Job.id, MolBioNgsReceipt.id).offset(offset)
    )
    if limit is not None:
        query = query.limit(limit + 1)
    candidates = (await session.execute(query)).all()
    has_more = limit is not None and len(candidates) > limit
    if limit is not None:
        candidates = candidates[:limit]
    panel_ids = sorted({
        binding["receipt_id"] for job, _ in candidates
        if isinstance(job.params, dict)
        and isinstance(binding := job.params.get("comparison_panel_binding"), dict)
        and isinstance(binding.get("receipt_id"), str)
    })
    panel_receipts = {}
    for start in range(0, len(panel_ids), 500):
        rows = (await session.execute(select(NgsComparisonPanelReceipt).where(
            NgsComparisonPanelReceipt.id.in_(panel_ids[start:start + 500])
        ))).scalars()
        panel_receipts.update((row.id, row) for row in rows)
    workups: list[dict[str, Any]] = []
    for job, receipt in candidates:
        params = job.params or {}
        binding = params.get("molbio_revision_binding") if isinstance(params, dict) else None
        if not isinstance(binding, dict) or binding.get("sequence_id") != sequence_id:
            continue
        receipt_id = binding.get("receipt_id")
        if (
            receipt.id != receipt_id or receipt.consumed_job_id != job.id
            or receipt.sequence_id != binding.get("sequence_id")
            or receipt.revision_id != binding.get("revision_id")
            or receipt.revision_sha256 != binding.get("revision_sha256")
            or receipt.reference_snapshot_sha256 != binding.get("reference_snapshot_sha256")
        ):
            continue
        panel_binding = params.get("comparison_panel_binding") if isinstance(params, dict) else None
        panel_receipt_authorized: bool | None = None
        if "comparison_panel_binding" in params:
            panel_receipt_authorized = False
            if isinstance(panel_binding, dict) and isinstance(panel_binding.get("receipt_id"), str):
                panel_receipt = panel_receipts.get(panel_binding["receipt_id"])
                panel_receipt_authorized = bool(
                    panel_receipt is not None
                    and panel_receipt.consumed_at is not None
                    and panel_receipt.consumed_job_id == job.id
                    and panel_receipt.expected_receipt_id == receipt.id
                    and panel_receipt.panel_id == panel_binding.get("panel_id")
                    and panel_receipt.panel_version == panel_binding.get("panel_version")
                    and panel_receipt.panel_snapshot_sha256 == panel_binding.get("panel_snapshot_sha256")
                )
        try:
            workups.append(await run_in_threadpool(
                _project_job_ngs_workup, job, revision, panel_receipt_authorized,
            ))
        except ValueError:
            # A malformed primary receipt is not evidence.
            continue
    return {
        "schema": "bms.molbio.ngs-workup-list.v1",
        "sequence_id": sequence_id,
        "current_revision_id": revision.id,
        "current_revision_sha256": revision.content_sha256,
        "workups": workups,
        "read_only": True,
        "limit": limit, "offset": offset, "has_more": has_more,
        "next_offset": offset + len(candidates) if has_more else None,
    }


def _project_job_ngs_workup(job: Job, revision: MolecularRevision,
                            panel_receipt_authorized: bool | None) -> dict[str, Any]:
    params = job.params or {}
    panel_binding = params.get("comparison_panel_binding")
    manifest: dict[str, Any] | None = None
    root = None
    try:
        root = resolve_persisted_job_result_root(job)
        manifest = _load_job_sequence_qc_manifest(job, root)
    except (SequenceQcManifestError, ValueError, OSError):
        manifest = None
    comparison_summary = None
    comparison_root = None
    summary_path = None
    if isinstance(panel_binding, dict) and root is not None:
        try:
            comparison_root = safe_comparison_panel_root(root)
            summary_path = comparison_root / "comparison_panel_summary.json"
            if summary_path.is_symlink() or not summary_path.is_file():
                raise ValueError("comparison summary is unavailable or unsafe")
            resolved_summary = summary_path.resolve(strict=True)
            if resolved_summary.parent != comparison_root.resolve() or not resolved_summary.is_file():
                raise ValueError("comparison summary path is outside the comparison panel root")
            if resolved_summary.stat().st_size > 10 * 1024 * 1024:
                raise ValueError("comparison summary is too large")
            comparison_summary = json.loads(resolved_summary.read_text(encoding="utf-8"))
            summary_path = resolved_summary
        except (OSError, TypeError, ValueError, json.JSONDecodeError):
            comparison_summary = None
    return project_ngs_workup(
        job, manifest, revision, comparison_summary,
        comparison_panel_root=comparison_root,
        comparison_summary_path=summary_path,
        comparison_panel_authorized=panel_receipt_authorized,
    )


async def _resolve_owned_molecular_revision(
    molbio_session: AsyncSession,
    sequence_id: str,
    revision_id: str,
) -> MolecularRevision:
    document = await molbio_session.get(MolecularDocument, sequence_id)
    revision = await molbio_session.get(MolecularRevision, revision_id)
    if (
        document is None
        or revision is None
        or revision.document_id != document.id
    ):
        raise HTTPException(
            status_code=404,
            detail="Saved molecular sequence or immutable revision not found",
        )
    try:
        _snapshot_sequence(revision)
    except ValueError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    return revision


async def _issue_sequence_revision_ngs_receipt(
    sequence_id: str,
    revision_id: str,
    molbio_session: AsyncSession = Depends(get_molbio_session),
    session: AsyncSession = Depends(get_session),
) -> dict[str, Any]:
    """Materialize a one-time expected-reference snapshot from immutable revision content."""
    revision = await _resolve_owned_molecular_revision(
        molbio_session,
        sequence_id,
        revision_id,
    )
    try:
        receipt = await issue_molbio_ngs_receipt(session, sequence_id=sequence_id, revision=revision)
        await session.commit()
    except ValueError as exc:
        await session.rollback()
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    return serialize_molbio_ngs_receipt(receipt)


@router.post("/sequences/{sequence_id}/revisions/{revision_id}/ngs-receipts")
async def issue_sequence_revision_ngs_receipt(
    sequence_id: str,
    revision_id: str,
    molbio_session: AsyncSession = Depends(get_molbio_session),
    session: AsyncSession = Depends(get_session),
) -> dict[str, Any]:
    return await _issue_sequence_revision_ngs_receipt(
        sequence_id,
        revision_id,
        molbio_session,
        session,
    )


@router.post("/sequences/{sequence_id}/ngs-receipts")
async def issue_sequence_ngs_receipt(
    sequence_id: str,
    payload: NgsReceiptRequest,
    molbio_session: AsyncSession = Depends(get_molbio_session),
    session: AsyncSession = Depends(get_session),
) -> dict[str, Any]:
    """Materialize a one-time snapshot from an explicitly selected revision."""
    revision_id = payload.revision_id
    if payload.use_current_revision:
        document = await molbio_session.get(MolecularDocument, sequence_id)
        revision_id = document.current_revision_id if document is not None else None
    if not revision_id:
        raise HTTPException(
            status_code=404,
            detail="Saved molecular sequence or immutable revision not found",
        )
    return await _issue_sequence_revision_ngs_receipt(
        sequence_id,
        revision_id,
        molbio_session,
        session,
    )


def _annotation_source_http_error(error: Exception) -> HTTPException:
    if isinstance(error, AnnotationSourceValidationError):
        return HTTPException(status_code=400, detail=str(error))
    if isinstance(error, AnnotationSourceAmbiguityError):
        return HTTPException(status_code=409, detail=str(error))
    if isinstance(error, AnnotationSourceConfigurationError):
        return HTTPException(status_code=503, detail=str(error))
    if isinstance(
        error, (AnnotationSourceAuthenticationError, AnnotationSourceResponseError)
    ):
        return HTTPException(status_code=502, detail=str(error))
    return HTTPException(status_code=502, detail="Annotation source retrieval failed")


@router.get("/annotation-sources/status")
async def annotation_source_status() -> dict[str, dict[str, bool]]:
    return {
        "ncbi": {"available": True},
        "addgene": {"available": bool(os.environ.get("ADDGENE_API_TOKEN", "").strip())},
    }


@router.get("/annotation-sources/ncbi/{accession}")
async def retrieve_ncbi_annotation_source(accession: str) -> dict[str, Any]:
    try:
        artifact = await fetch_ncbi_genbank(
            accession,
            api_key=os.environ.get("NCBI_API_KEY"),
            email=os.environ.get("NCBI_EMAIL"),
        )
    except AnnotationSourceError as error:
        raise _annotation_source_http_error(error) from error
    return artifact.to_dict()


@router.get("/annotation-sources/addgene/{plasmid_id}")
async def retrieve_addgene_annotation_source(plasmid_id: int) -> dict[str, Any]:
    try:
        artifact = await fetch_addgene_genbank(
            plasmid_id,
            token=os.environ.get("ADDGENE_API_TOKEN", ""),
        )
    except AnnotationSourceError as error:
        raise _annotation_source_http_error(error) from error
    return artifact.to_dict()


class PCRBindingSelection(BaseModel):
    model_config = ConfigDict(extra="forbid")
    start: int = Field(ge=0, description="Zero-based start of the template footprint")
    anneal_length: int = Field(ge=1, description="Length of the maximal matching 3′ suffix")


class PCRReactionMetadata(BaseModel):
    """Recorded conditions only; not inputs to an amplification-yield model."""
    model_config = ConfigDict(extra="forbid")
    volume_uL: Optional[float] = Field(default=None, gt=0, le=10000, allow_inf_nan=False,
        validation_alias=AliasChoices("volume_uL", "reaction_volume_uL"))


class PCRCyclingMetadata(BaseModel):
    """Recorded cycling conditions; the sequence model does not simulate kinetics."""
    model_config = ConfigDict(extra="forbid")
    cycles: Optional[int] = Field(default=None, ge=1, le=100)
    extension_seconds: Optional[float] = Field(default=None, ge=0, le=86400, allow_inf_nan=False)


class PCRRequest(SequenceInput):
    model_config = ConfigDict(extra="forbid")
    schema_version: Literal["pcr-v2"] = "pcr-v2"
    min_anneal_length: int = Field(default=8, ge=8, le=100, description="Minimum exact IUPAC-compatible 3′ match, in nucleotides. Search threshold, not a guarantee of amplification.")
    forward_binding: Optional[PCRBindingSelection] = None
    reverse_binding: Optional[PCRBindingSelection] = None
    primer_fwd: str
    primer_rev: str
    new_name: Optional[str] = None
    save: bool = True
    persist_experiment: bool = True
    idempotency_key: Optional[str] = Field(default=None, max_length=255)
    tm_settings: PrimerTmSettings = Field(default_factory=PrimerTmSettings)
    polymerase_preset_revision_id: Optional[str] = None
    reaction_settings: PCRReactionMetadata = Field(default_factory=PCRReactionMetadata)
    cycling_assumptions: PCRCyclingMetadata = Field(default_factory=PCRCyclingMetadata)
    notes: Optional[str] = None
    review_state: str = Field(
        default="draft", pattern="^(draft|in_review|approved|rejected)$"
    )
    provenance: dict[str, Any] = Field(default_factory=dict)


class PCRReviewStateRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    review_state: str = Field(pattern="^(draft|in_review|approved|rejected)$")
    notes: Optional[str] = None
    provenance: dict[str, Any] = Field(default_factory=dict)


class PCRRevisionReopenParams(BaseModel):
    model_config = ConfigDict(extra="forbid")

    experiment_id: str
    revision_id: str


class PCRRevisionReopenDestination(BaseModel):
    model_config = ConfigDict(extra="forbid")

    surface: Literal["molbio-pcr-experiment-revision"]
    params: PCRRevisionReopenParams


class PCRExperimentRevisionResponse(BaseModel):
    model_config = ConfigDict(extra="forbid")

    id: str
    experiment_id: str
    revision_number: int
    payload_sha256: str
    parent_revision_id: Optional[str]
    relation: Literal["current", "historical"]
    operation_id: str
    template_document_id: Optional[str]
    template_revision_id: Optional[str]
    template_sha256: str
    template_snapshot: dict[str, Any]
    forward_primer_snapshot: dict[str, Any]
    reverse_primer_snapshot: dict[str, Any]
    tm_model_revision_id: str
    tm_snapshot: dict[str, Any]
    polymerase_preset_revision_id: Optional[str]
    polymerase_snapshot: Optional[dict[str, Any]]
    reaction_settings: dict[str, Any]
    cycling_assumptions: dict[str, Any]
    product_document_id: Optional[str]
    product_revision_id: Optional[str]
    product_snapshot: dict[str, Any]
    warnings: list[str]
    notes: Optional[str]
    review_state: Literal["draft", "in_review", "approved", "rejected"]
    provenance: dict[str, Any]
    created_by: Optional[str]
    created_at: datetime
    reopen_destination: PCRRevisionReopenDestination


async def authenticated_molbio_reviewer(request: Request) -> Optional[str]:
    """Resolve only server-authenticated reviewer/admin identities from middleware state."""

    principal = getattr(request.state, "authenticated_principal", None)
    if principal is None:
        return None
    if isinstance(principal, dict):
        actor = principal.get("id") or principal.get("subject")
        roles = principal.get("roles") or []
    else:
        actor = getattr(principal, "id", None) or getattr(principal, "subject", None)
        roles = getattr(principal, "roles", [])
    normalized_roles = {str(role).strip().lower() for role in roles}
    if not actor or not normalized_roles.intersection({"reviewer", "admin"}):
        return None
    return str(actor)


class MutationSchema(BaseModel):
    pos: int
    to: str
    from_base: Optional[str] = Field(default=None, alias="from")

    model_config = ConfigDict(populate_by_name=True)


class MutagenesisRequest(SequenceInput):
    mutations: List[MutationSchema]
    save: bool = True
    new_name: Optional[str] = None


class SavedSequenceMetadata(BaseModel):
    id: str
    name: str
    description: Optional[str]
    sequence_type: str
    is_circular: bool
    length: int
    features: Optional[List[Any]]
    primers: Optional[List[Any]]
    organism: Optional[str]
    accession: Optional[str]
    source_file: Optional[str]
    gc_content: Optional[float]
    parent_id: Optional[str]
    operation: Optional[str]
    operation_params: Optional[dict]
    version: int
    created_at: datetime
    updated_at: Optional[datetime]

    model_config = ConfigDict(from_attributes=True)


class NucleotideSequenceResponse(SavedSequenceMetadata):
    sequence: str


class PCRBindingResponse(PCRBindingSelection):
    end: int
    overhang_length: int


class PCRPrimerResponse(BaseModel):
    sequence: str
    annealing_sequence: str
    tail_sequence: str
    binding: PCRBindingResponse
    annealing_tm: dict[str, Any]
    full_oligo_tm: dict[str, Any]


class PCRProductResponse(BaseModel):
    sequence: str
    start: int
    end: int
    length: int
    wraps_origin: bool
    # Optional only for reading existing immutable, pre-v2 results.
    template_span: Optional[int] = None
    min_anneal_length: Optional[int] = None
    method: Optional[str] = None
    forward_primer: Optional[PCRPrimerResponse] = None
    reverse_primer: Optional[PCRPrimerResponse] = None
    warnings: list[str] = Field(default_factory=list)


class MolbioOperationResponse(BaseModel):
    sequence: Optional[NucleotideSequenceResponse] = None
    product: Optional[PCRProductResponse] = None
    message: str
    experiment_id: Optional[str] = None
    experiment_revision_id: Optional[str] = None
    operation_id: Optional[str] = None
    reused: bool = False


def _pcr_replay_response(existing: Any) -> MolbioOperationResponse:
    if not existing.product_snapshot:
        raise HTTPException(
            status_code=409,
            detail="Idempotent PCR record has no immutable product snapshot",
        )
    saved_sequence = (
        NucleotideSequenceResponse.model_validate(existing.product_sequence_snapshot)
        if existing.product_sequence_snapshot
        else None
    )
    return MolbioOperationResponse(
        sequence=saved_sequence,
        product=PCRProductResponse.model_validate(existing.product_snapshot),
        message="PCR complete (idempotent replay)",
        experiment_id=existing.experiment_id,
        experiment_revision_id=existing.experiment_revision_id,
        operation_id=existing.operation_id,
        reused=True,
    )


def _is_pcr_idempotency_integrity_error(exc: IntegrityError) -> bool:
    message = str(exc)
    return (
        "molecular_operations.idempotency_key" in message
        or "pcr_experiment_revisions.idempotency_key" in message
    )


class AssemblyFragmentResponse(BaseModel):
    id: str
    name: str
    orientation: str
    role: Optional[str] = None
    source_sequence_id: Optional[str] = None
    source_name: Optional[str] = None
    source_revision: Optional[int] = None
    source_start: Optional[int] = None
    source_end: Optional[int] = None
    source_wraps_origin: bool = False
    left_end: Optional[AssemblyFragmentEndSchema] = None
    right_end: Optional[AssemblyFragmentEndSchema] = None
    metadata: Optional[dict[str, Any]] = None


class AssemblyJunctionResponse(BaseModel):
    left_fragment_id: str
    right_fragment_id: str
    left_fragment_name: str
    right_fragment_name: str
    mode: str
    left_end_type: Optional[str] = None
    right_end_type: Optional[str] = None
    overhang_sequence: Optional[str] = None
    overlap_sequence: Optional[str] = None
    overlap_length: int = 0
    junction_sequence: str
    validation: str = "validated"
    notes: List[str] = Field(default_factory=list)
    overlap_tm: Optional[float] = None
    overlap_tm_2_4: Optional[float] = None
    overlap_tm_model: Optional[str] = None
    overlap_gc: Optional[float] = None
    distribution: Optional[Literal["split", "left", "right", "homology"]] = None
    sealed: Literal["both", "one_strand", "none", "unknown"] = "unknown"

    @model_serializer(mode="wrap")
    def _omit_unknown_sealed(self, handler):
        data = handler(self)
        if isinstance(data, dict):
            if data.get("sealed") == "unknown":
                data.pop("sealed")
            for key in ("overlap_gc", "distribution"):
                if data.get(key) is None:
                    data.pop(key, None)
        return data


class GoldenGateCatalogAuthorityResponse(BaseModel):
    model_config = ConfigDict(extra="forbid")

    enzyme_id: str
    catalog_id: str
    catalog_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")


class AssemblyProductResponse(BaseModel):
    model_config = ConfigDict(extra="forbid")

    sequence: str
    circular: bool
    length: int
    mode: str
    fragments: List[AssemblyFragmentResponse]
    junctions: List[AssemblyJunctionResponse]
    warnings: List[str] = Field(default_factory=list)
    validation_notes: List[str] = Field(default_factory=list)
    golden_gate_authority: Optional[GoldenGateCatalogAuthorityResponse] = None

    @model_validator(mode="after")
    def validate_golden_gate_authority(self) -> "AssemblyProductResponse":
        if self.mode == "golden_gate" and self.golden_gate_authority is None:
            raise ValueError("Golden Gate products require catalog authority")
        if self.mode != "golden_gate" and self.golden_gate_authority is not None:
            raise ValueError("non-Golden-Gate products cannot carry Golden Gate authority")
        return self


class AssemblyOperationResponse(BaseModel):
    product: AssemblyProductResponse
    saved_sequence: NucleotideSequenceResponse | SavedSequenceMetadata | None = None
    message: str
    junction_sites: Optional[List[Dict[str, Any]]] = None  # information only; omitted when not requested

    @model_serializer(mode="wrap")
    def _omit_absent_junction_sites(self, handler):
        data = handler(self)
        if isinstance(data, dict) and data.get("junction_sites") is None:
            data.pop("junction_sites", None)
        return data


class GibsonAssemblyRequest(BaseModel):
    fragments: List[AssemblyFragmentSchema]
    circular: bool = True
    minimum_overlap: int = 20
    preferred_overlap: Optional[int] = 28
    maximum_overlap: Optional[int] = 80
    new_name: Optional[str] = None
    save_description: Optional[str] = None


def _requested_preferred_overlap(request: "GibsonAssemblyRequest") -> Optional[int]:
    """Preferred overlap for the warning: follows the caller's own overlap choice.

    When the caller set minimum_overlap but left preferred_overlap unset, the
    default 28 nt must not warn about overlaps at or above what they asked for.
    """
    if "preferred_overlap" not in request.model_fields_set and "minimum_overlap" in request.model_fields_set:
        return request.minimum_overlap
    return request.preferred_overlap


class DnaWeaverPlanRequest(BaseModel):
    target_sequence: str = Field(min_length=1, max_length=2_000_000)
    target_sequence_id: Optional[str] = None
    circular: bool = True
    min_fragment_length: int = Field(default=500, ge=60, le=100_000)
    max_fragment_length: int = Field(default=1500, ge=101, le=200_000)
    overlap_length: int = Field(default=30, ge=15, le=80)
    vendor_name: str = Field(
        default="Configured commercial DNA vendor", min_length=1, max_length=200
    )
    price_per_bp: float = Field(default=0.08, ge=0.0, le=1000.0, allow_inf_nan=False)
    lead_time_days: float = Field(default=10.0, ge=0.0, le=3650.0, allow_inf_nan=False)


class DnaWeaverPlanSaveRequest(DnaWeaverPlanRequest):
    computation_id: Optional[str] = None
    selected_plan_checksum: str = Field(min_length=64, max_length=64)
    new_name: Optional[str] = None
    save_description: Optional[str] = None


class DnaWeaverQualityCheckResponse(BaseModel):
    check_id: str
    status: str
    detail: str

    model_config = ConfigDict(extra="allow")


class DnaWeaverPlanResponse(BaseModel):
    computation_id: Optional[str] = None
    planner_engine: str
    planner_version: str
    validator_engine: str
    validator_version: str
    vendor_name: str
    estimated_price: Optional[float]
    estimated_lead_time_days: Optional[float]
    ordered_fragments: List[AssemblyFragmentSchema]
    quote: dict[str, Any]
    pydna_exact_candidate_count: int
    selected_product: AssemblyProductResponse
    target_checksum: str
    plan_checksum: str
    planning_parameters: dict[str, Any]
    manufacturability_profile: str
    quality_checks: List[DnaWeaverQualityCheckResponse]
    order_ready: bool
    warnings: List[str] = Field(default_factory=list)
    validation_notes: List[str] = Field(default_factory=list)
    saved_sequence: Optional[NucleotideSequenceResponse] = None
    message: str


class GibsonDesignFragmentSchema(AssemblyFragmentSchema):
    preparation: Literal["pcr", "ready_linear"] = "pcr"


class GibsonJunctionChoice(BaseModel):
    """One join the user shapes by hand; anything left null is automatic."""

    model_config = ConfigDict(extra="forbid")

    after_fragment_id: str = Field(min_length=1, max_length=200)
    overlap: Optional[int] = Field(default=None, ge=15, le=80)
    distribution: Optional[Literal["split", "left", "right"]] = None


class GibsonDesignRequest(BaseModel):
    computation_id: Optional[str] = None
    fragments: List[GibsonDesignFragmentSchema]
    circular: bool = True
    overlap: int = Field(default=30, ge=15, le=80)
    target_tm: float = Field(default=60.0, ge=45.0, le=72.0, allow_inf_nan=False)
    min_anneal: int = Field(default=13, ge=10, le=30)
    junctions: Optional[List[GibsonJunctionChoice]] = Field(default=None, max_length=50)
    selected_candidate_checksum: Optional[str] = None
    new_name: Optional[str] = None
    save_description: Optional[str] = None


class GibsonPrimerResponse(BaseModel):
    id: str
    fragment_id: str
    fragment_name: str
    direction: Literal["forward", "reverse"]
    full_sequence: str
    annealing_sequence: str
    tail_sequence: str
    tm: float
    warnings: List[str] = Field(default_factory=list)
    tm_model: str = ""
    tm_assumptions: dict[str, Any] = Field(default_factory=dict)
    template_site: Optional[dict[str, int]] = None
    product_site: Optional[dict[str, int]] = None


class GibsonDesignedFragmentResponse(BaseModel):
    id: str
    name: str
    preparation: Literal["pcr", "ready_linear"]
    sequence: str
    checksum: str
    primer_ids: List[str] = Field(default_factory=list)


class GibsonCandidateResponse(BaseModel):
    checksum: str
    product: AssemblyProductResponse
    exact_match: bool


class GibsonDesignResponse(BaseModel):
    computation_id: Optional[str] = None
    engine: str
    engine_version: str
    circular: bool
    overlap: int
    target_tm: float
    min_anneal: int
    primers: List[GibsonPrimerResponse]
    designed_fragments: List[GibsonDesignedFragmentResponse]
    candidates: List[GibsonCandidateResponse]
    selected_candidate_checksum: str
    selected_product: AssemblyProductResponse
    warnings: List[str] = Field(default_factory=list)
    source_provenance: List[dict[str, Any]] = Field(default_factory=list)
    saved_sequence: NucleotideSequenceResponse | SavedSequenceMetadata | None = None
    message: str


class GoldenGateAssemblyRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", hide_input_in_errors=True)

    fragments: List[AssemblyFragmentSchema]
    circular: bool = True
    enzyme_id: str = Field(
        min_length=1,
        max_length=128,
        pattern=r"^[A-Za-z0-9][A-Za-z0-9._:+-]{0,127}$",
    )
    catalog_id: str = Field(min_length=1, max_length=128)
    expected_catalog_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    new_name: Optional[str] = None
    save_description: Optional[str] = None


class AlignmentSettingsSchema(BaseModel):
    mode: str = "placement"
    strand: str = "auto"
    reference_is_circular: bool = False
    match_score: float = Field(default=2.0, gt=0, allow_inf_nan=False)
    mismatch_score: float = Field(default=-1.0, le=0, allow_inf_nan=False)
    gap_open_score: float = Field(default=-6.0, lt=0, allow_inf_nan=False)
    gap_extend_score: float = Field(default=-1.0, le=0, allow_inf_nan=False)


class SequenceAlignmentRequest(BaseModel):
    reference_name: Optional[str] = None
    reference_sequence: str
    query_name: Optional[str] = None
    query_sequence: str
    settings: AlignmentSettingsSchema = Field(default_factory=AlignmentSettingsSchema)


class AlignmentVariantResponse(BaseModel):
    type: str
    start: int
    end: int
    reference_wraps_origin: bool = False
    query_start: int
    query_end: int
    reference: str
    query: str
    label: str
    length: int


class SequenceAlignmentResponse(BaseModel):
    reference_name: Optional[str] = None
    query_name: Optional[str] = None
    reference_sequence: str
    query_sequence: str
    reference_aligned: str
    query_aligned: str
    midline: str
    score: float
    mode: str
    strand: str
    reference_start: int
    reference_end: int
    reference_wraps_origin: bool
    query_start: int
    query_end: int
    query_coordinate_system: Literal["input", "reverse_complement"]
    query_input_start: int
    query_input_end: int
    query_soft_clip_left: int = 0
    query_soft_clip_right: int = 0
    reference_flank_left: int = 0
    reference_flank_right: int = 0
    alignment_length: int
    matches: int
    mismatches: int
    gap_columns: int
    aligned_columns: int
    reference_aligned_bases: int
    query_aligned_bases: int
    identity_pct: float
    ungapped_identity: float
    reference_coverage: float
    query_coverage: float
    variants: List[AlignmentVariantResponse] = Field(default_factory=list)


class SavedSequenceAlignmentRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    title: str = Field(min_length=1, max_length=255)
    reference_sequence_id: str = Field(min_length=1, max_length=128)
    reference_revision_id: str = Field(min_length=1, max_length=128)
    query_sequence_id: str = Field(min_length=1, max_length=128)
    query_revision_id: str = Field(min_length=1, max_length=128)
    reference_start: Optional[int] = Field(default=None, ge=0)
    reference_end: Optional[int] = Field(default=None, ge=1)
    settings: AlignmentSettingsSchema = Field(default_factory=AlignmentSettingsSchema)
    idempotency_key: str = Field(min_length=1, max_length=255)


class SavedSequenceAlignmentResponse(BaseModel):
    persistence: Literal["saved"] = "saved"
    operation_id: str
    operation_kind: Literal["alignment"] = "alignment"
    title: str
    reference_sequence_id: str
    reference_revision_id: str
    query_sequence_id: str
    query_revision_id: str
    score: float
    identity_pct: float
    variant_count: int
    created_at: datetime
    reopen_href: str


class SavedAlignmentDetail(BaseModel):
    operation_id: str
    operation_kind: Literal["alignment"] = "alignment"
    title: str
    created_at: datetime
    reference_sequence_id: str
    reference_revision_id: str
    reference_name: str
    query_sequence_id: str
    query_revision_id: str
    query_name: str
    reference_start: Optional[int] = None
    reference_end: Optional[int] = None
    settings: dict[str, Any] = Field(default_factory=dict)
    score: float
    identity_pct: float
    variant_count: int
    has_full_result: bool
    result: Optional[dict[str, Any]] = None
    reopen_href: str


async def resolve_sequence(
    data: SequenceInput, session: AsyncSession
) -> NucleotideSequence:
    if data.sequence_id:
        result = await session.execute(
            select(NucleotideSequence).where(NucleotideSequence.id == data.sequence_id)
        )
        seq = result.scalar_one_or_none()
        if not seq:
            raise HTTPException(status_code=404, detail="Sequence not found")
        return seq
    if not data.sequence:
        raise HTTPException(
            status_code=400, detail="Sequence or sequence_id is required"
        )
    sequence_type = normalize_sequence_type(data.sequence_type, data.sequence)
    seq_clean = clean_inline_sequence(data.sequence, sequence_type)
    if not seq_clean:
        raise HTTPException(
            status_code=400, detail="Sequence contains no valid nucleotides"
        )
    gc = 0.0
    if seq_clean:
        gc = round(
            ((seq_clean.count("G") + seq_clean.count("C")) / len(seq_clean)) * 100, 2
        )
    # Construct a temporary sequence object
    return NucleotideSequence(
        id=str(uuid.uuid4()),
        name=data.name or "Unnamed Sequence",
        description=None,
        sequence=seq_clean,
        sequence_type=sequence_type,
        is_circular=data.is_circular,
        length=len(seq_clean),
        features=[],
        primers=[],
        organism=None,
        accession=None,
        source_file=None,
        gc_content=gc,
        parent_id=None,
        operation=None,
        operation_params=None,
        version=1,
    )


def create_child_sequence(
    parent: Optional[NucleotideSequence],
    sequence: str,
    name: str,
    circular: bool,
    operation: str,
    operation_params: dict,
    sequence_type: Optional[str] = None,
    features: Optional[list[dict]] = None,
    primers: Optional[list[dict]] = None,
) -> NucleotideSequence:
    def calc_gc(seq: str) -> float:
        if not seq:
            return 0.0
        gc = seq.count("G") + seq.count("C")
        return round((gc / len(seq)) * 100, 2)

    parent_id = parent.id if parent else None
    version = (parent.version + 1) if parent and parent.version else 1
    return NucleotideSequence(
        id=str(uuid.uuid4()),
        name=name,
        description=parent.description if parent else None,
        sequence=sequence,
        sequence_type=normalize_sequence_type(
            sequence_type or (parent.sequence_type if parent else None), sequence
        ),
        molecule_strandedness=(parent.molecule_strandedness if parent else "unknown"),
        molecule_orientation=(parent.molecule_orientation if parent else "unknown"),
        is_circular=circular,
        length=len(sequence),
        features=features or [],
        primers=primers or [],
        analysis_tracks=[],
        organism=parent.organism if parent else None,
        accession=parent.accession if parent else None,
        source_file=None,
        gc_content=calc_gc(sequence),
        parent_id=parent_id,
        operation=operation,
        operation_params=operation_params,
        version=version,
    )


def build_assembly_fragment(fragment: AssemblyFragmentSchema) -> AssemblyFragment:
    return AssemblyFragment(
        id=fragment.id,
        name=fragment.name,
        sequence=fragment.sequence,
        orientation=fragment.orientation,  # type: ignore[arg-type]
        circular=fragment.circular,
        role=fragment.role,
        source_sequence_id=fragment.source_sequence_id,
        source_name=fragment.source_name,
        source_revision=fragment.source_revision,
        source_start=fragment.source_start,
        source_end=fragment.source_end,
        source_wraps_origin=fragment.source_wraps_origin,
        left_end=None
        if fragment.left_end is None
        else FragmentEnd(
            type=fragment.left_end.type,  # type: ignore[arg-type]
            overhang=fragment.left_end.overhang,
            label=fragment.left_end.label,
            protruding_strand=fragment.left_end.protruding_strand,
            five_prime_phosphate=fragment.left_end.five_prime_phosphate,
        ),
        right_end=None
        if fragment.right_end is None
        else FragmentEnd(
            type=fragment.right_end.type,  # type: ignore[arg-type]
            overhang=fragment.right_end.overhang,
            label=fragment.right_end.label,
            protruding_strand=fragment.right_end.protruding_strand,
            five_prime_phosphate=fragment.right_end.five_prime_phosphate,
        ),
        metadata=fragment.metadata or {},
        features=fragment.features,
    )


def assembly_junction_to_response(
    junction: AssemblyJunction,
) -> AssemblyJunctionResponse:
    return AssemblyJunctionResponse(
        left_fragment_id=junction.left_fragment_id,
        right_fragment_id=junction.right_fragment_id,
        left_fragment_name=junction.left_fragment_name,
        right_fragment_name=junction.right_fragment_name,
        mode=junction.mode,
        left_end_type=junction.left_end_type,
        right_end_type=junction.right_end_type,
        overhang_sequence=junction.overhang_sequence,
        overlap_sequence=junction.overlap_sequence,
        overlap_length=junction.overlap_length,
        junction_sequence=junction.junction_sequence,
        validation=junction.validation,
        notes=junction.notes,
        overlap_tm=junction.overlap_tm,
        overlap_tm_2_4=junction.overlap_tm_2_4,
        overlap_tm_model=junction.overlap_tm_model,
        overlap_gc=junction.overlap_gc,
        distribution=junction.distribution,
        sealed=junction.sealed,
    )


def assembly_product_to_response(product: "AssemblyProduct") -> AssemblyProductResponse:
    return AssemblyProductResponse(
        sequence=product.sequence,
        circular=product.circular,
        length=len(product.sequence),
        mode=product.mode,
        fragments=[
            AssemblyFragmentResponse(
                id=fragment.id,
                name=fragment.name,
                orientation=fragment.orientation,
                role=fragment.role,
                source_sequence_id=fragment.source_sequence_id,
                source_name=fragment.source_name,
                source_revision=fragment.source_revision,
                source_start=fragment.source_start,
                source_end=fragment.source_end,
                source_wraps_origin=fragment.source_wraps_origin,
                left_end=None
                if fragment.left_end is None
                else AssemblyFragmentEndSchema(
                    type=fragment.left_end.type,
                    overhang=fragment.left_end.overhang,
                    label=fragment.left_end.label,
                    protruding_strand=fragment.left_end.protruding_strand,
                    five_prime_phosphate=fragment.left_end.five_prime_phosphate,
                ),
                right_end=None
                if fragment.right_end is None
                else AssemblyFragmentEndSchema(
                    type=fragment.right_end.type,
                    overhang=fragment.right_end.overhang,
                    label=fragment.right_end.label,
                    protruding_strand=fragment.right_end.protruding_strand,
                    five_prime_phosphate=fragment.right_end.five_prime_phosphate,
                ),
                metadata=fragment.metadata or None,
            )
            for fragment in product.fragments
        ],
        junctions=[
            assembly_junction_to_response(junction) for junction in product.junctions
        ],
        warnings=product.warnings,
        validation_notes=product.validation_notes,
        golden_gate_authority=(
            None
            if product.golden_gate_authority is None
            else GoldenGateCatalogAuthorityResponse(
                enzyme_id=product.golden_gate_authority.enzyme_id,
                catalog_id=product.golden_gate_authority.catalog_id,
                catalog_sha256=product.golden_gate_authority.catalog_sha256,
            )
        ),
    )


def gibson_design_to_response(
    result: GibsonDesignResult,
    *,
    saved_sequence: NucleotideSequence | NucleotideSequenceResponse | SavedSequenceMetadata | None = None,
    message: str = "Designed Gibson assembly",
) -> GibsonDesignResponse:
    if not result.selected_candidate_checksum:
        raise AssemblyError("Gibson design did not select an exact candidate")
    selected = next(
        (
            candidate
            for candidate in result.candidates
            if candidate.checksum == result.selected_candidate_checksum
        ),
        None,
    )
    if selected is None:
        raise AssemblyError(
            "Selected Gibson candidate is missing from the design result"
        )
    return GibsonDesignResponse(
        engine=result.engine,
        engine_version=result.engine_version,
        circular=result.circular,
        overlap=result.overlap,
        target_tm=result.target_tm,
        min_anneal=result.min_anneal,
        primers=[
            GibsonPrimerResponse(
                id=primer.id,
                fragment_id=primer.fragment_id,
                fragment_name=primer.fragment_name,
                direction=primer.direction,
                full_sequence=primer.full_sequence,
                annealing_sequence=primer.annealing_sequence,
                tail_sequence=primer.tail_sequence,
                tm=primer.tm,
                warnings=primer.warnings,
                tm_model=primer.tm_model,
                tm_assumptions=primer.tm_assumptions,
                template_site=primer.template_site,
                product_site=primer.product_site,
            )
            for primer in result.primers
        ],
        designed_fragments=[
            GibsonDesignedFragmentResponse(
                id=fragment.id,
                name=fragment.name,
                preparation=fragment.preparation,
                sequence=fragment.sequence,
                checksum=fragment.checksum,
                primer_ids=fragment.primer_ids,
            )
            for fragment in result.designed_fragments
        ],
        candidates=[
            GibsonCandidateResponse(
                checksum=candidate.checksum,
                product=assembly_product_to_response(candidate.product),
                exact_match=candidate.exact_match,
            )
            for candidate in result.candidates
        ],
        selected_candidate_checksum=result.selected_candidate_checksum,
        selected_product=assembly_product_to_response(selected.product),
        warnings=result.warnings,
        source_provenance=result.source_provenance,
        saved_sequence=saved_sequence,
        message=message,
    )


async def _assembly_source_revision(session: AsyncSession, sequence_id: str, revision_number: int | None):
    if revision_number is None:
        revision = await current_molecular_revision(session, sequence_id)
    else:
        revision = (await session.execute(select(MolecularRevision).where(
            MolecularRevision.document_id == sequence_id,
            MolecularRevision.revision_number == revision_number,
        ))).scalar_one_or_none()
    if revision is None:
        raise HTTPException(status_code=409, detail="Assembly source immutable revision is unavailable")
    snapshot = revision.snapshot if isinstance(revision.snapshot, dict) else {}
    sequence = snapshot.get("sequence")
    if not isinstance(sequence, str) or hashlib.sha256(sequence.encode("utf-8")).hexdigest() != revision.content_sha256:
        raise HTTPException(status_code=409, detail="Assembly source immutable sequence is invalid")
    return revision, SimpleNamespace(
        sequence=sequence, length=len(sequence), name=snapshot.get("name", ""),
        is_circular=bool(snapshot.get("is_circular")), sequence_type=snapshot.get("sequence_type") or "dna",
        features=snapshot.get("features") or [],
        molecule_strandedness=snapshot.get("molecule_strandedness"),
    )


def _assembly_product_provenance(product: "AssemblyProduct") -> dict[str, Any]:
    """A linear product keeps its non-blunt external ends for the next operation."""
    provenance: dict[str, Any] = {"source": "api", "validated": True}
    if product.circular or not product.fragments:
        return provenance
    left, right = product.fragments[0].left_end, product.fragments[-1].right_end
    if any(end is not None and (end.type != "blunt" or end.five_prime_phosphate != "unknown") for end in (left, right)):
        provenance = write_physical_ends(provenance, left, right, "assembly_product")
    return provenance


from services.assembly.strandedness import assembled_strandedness  # noqa: E402


async def persist_assembly_product(
    session: AsyncSession,
    *,
    product: "AssemblyProduct",
    name: Optional[str],
    save_description: Optional[str],
    extra_operation_params: Optional[dict[str, Any]] = None,
    product_primers: Optional[list[dict[str, Any]]] = None,
    features_override: Optional[list[dict[str, Any]]] = None,
):
    await begin_immediate_molbio_write(session)
    source_ids = [
        fragment.source_sequence_id
        for fragment in product.fragments
        if fragment.source_sequence_id
    ]
    distinct_source_ids = sorted(set(source_ids))
    # A retained child (digest fragment, intermediate, earlier product) has an
    # immutable revision but no shelf row; its revision is the source authority.
    source_rows: dict[str, NucleotideSequence] = {}
    for source_id in distinct_source_ids:
        source = await session.get(NucleotideSequence, source_id)
        if source is not None:
            source_rows[source_id] = source

    parent: Optional[NucleotideSequence] = (
        source_rows.get(distinct_source_ids[0]) if len(distinct_source_ids) == 1 else None
    )

    input_revisions = []
    inline_inputs = []
    # Transaction-local immutable source authority, never a cross-request cache.
    resolved_sources = {}
    source_keys = {(f.source_sequence_id, f.source_revision) for f in product.fragments if f.source_sequence_id}
    # Resolve heads first so an explicit reference to the same revision reuses it,
    # regardless of part order. Historical revisions remain distinct.
    for source_key in sorted(source_keys, key=lambda key: (key[0], key[1] is not None, key[1] or 0)):
        if source_key not in resolved_sources:
            resolved = await _assembly_source_revision(session, *source_key)
            resolved_sources[source_key] = resolved
            resolved_sources[(source_key[0], resolved[0].revision_number)] = resolved
    content_sources: list[Optional[FragmentSource]] = []
    for fragment in product.fragments:
        fragment_snapshot = {
            "fragment": {
                "id": fragment.id,
                "name": fragment.name,
                "role": fragment.role,
                "orientation": fragment.orientation,
                "sequence_sha256": hashlib.sha256(
                    fragment.sequence.encode("utf-8")
                ).hexdigest(),
                "sequence_length": len(fragment.sequence),
                "source_sequence_id": fragment.source_sequence_id,
                "source_start": fragment.source_start,
                "source_end": fragment.source_end,
                "source_wraps_origin": fragment.source_wraps_origin,
                "metadata": fragment.metadata or {},
            }
        }
        if fragment.source_sequence_id:
            source_key = (fragment.source_sequence_id, fragment.source_revision)
            source_revision, source = resolved_sources[source_key]
            start = fragment.source_start
            end = fragment.source_end
            if (start is None) != (end is None):
                raise HTTPException(
                    status_code=409,
                    detail=(
                        f"Assembly fragment '{fragment.name}' must provide both source_start "
                        "and source_end"
                    ),
                )
            if start is None and end is None:
                if fragment.source_wraps_origin:
                    raise HTTPException(
                        status_code=409,
                        detail=f"Assembly fragment '{fragment.name}' claims a wrapped full-source slice",
                    )
                expected_sequence = source.sequence
            elif fragment.source_wraps_origin:
                assert start is not None and end is not None
                if (
                    not source.is_circular
                    or start < 0
                    or end < 0
                    or start >= source.length
                    or end >= source.length
                    or start < end
                ):
                    raise HTTPException(
                        status_code=409,
                        detail=f"Assembly fragment '{fragment.name}' has invalid wrapped source geometry",
                    )
                expected_sequence = source.sequence[start:] + source.sequence[:end]
            else:
                assert start is not None and end is not None
                if start < 0 or end > source.length or start >= end:
                    raise HTTPException(
                        status_code=409,
                        detail=f"Assembly fragment '{fragment.name}' has invalid linear source geometry",
                    )
                expected_sequence = source.sequence[start:end]

            if fragment.orientation == "reverse" and any(
                end and end.protruding_strand for end in (fragment.left_end, fragment.right_end)
            ):
                expected_sequence = orient_fragment(AssemblyFragment(
                    id=fragment.id, name=fragment.name, sequence=expected_sequence,
                    orientation="reverse",
                    left_end=reverse_complement_end(fragment.right_end),
                    right_end=reverse_complement_end(fragment.left_end),
                )).sequence
            elif fragment.orientation == "reverse":
                expected_sequence = reverse_complement(expected_sequence, source.sequence_type or "dna")
            if fragment.sequence != expected_sequence:
                raise HTTPException(
                    status_code=409,
                    detail=(
                        f"Assembly fragment '{fragment.name}' does not match the attested source slice"
                    ),
                )
            # Display labels can change independently of the selected DNA.
            fragment.source_name = source.name
            fragment.source_revision = source_revision.revision_number
            fragment_snapshot["fragment"].update(
                {
                    "source_revision": source_revision.revision_number,
                    "source_revision_id": source_revision.id,
                    "source_revision_sha256": source_revision.content_sha256,
                }
            )
            input_revisions.append((source_revision, "fragment", fragment_snapshot))
            content_sources.append(FragmentSource(
                stored=getattr(source, "features", None), sequence=source.sequence,
                topology="circular" if source.is_circular else "linear",
                coords=slice_coordinates(source.length, start, end, fragment.source_wraps_origin),
            ))
        else:
            content_sources.append(FragmentSource(
                stored=fragment.features, sequence="N" * inline_original_length(fragment),
                topology="linear", coords=list(range(inline_original_length(fragment))),
            ) if fragment.features else None)
            inline_fragment = NucleotideSequence(
                id=str(uuid.uuid4()),
                name=fragment.name,
                description=None,
                sequence=fragment.sequence,
                sequence_type="dna",
                is_circular=False,
                length=len(fragment.sequence),
                features=[],
                primers=[],
                organism=None,
                accession=None,
                source_file=None,
                gc_content=round(
                    (
                        (fragment.sequence.count("G") + fragment.sequence.count("C"))
                        / max(len(fragment.sequence), 1)
                    )
                    * 100,
                    2,
                ),
                parent_id=None,
                operation=None,
                operation_params=None,
                version=1,
            )
            inline_inputs.append((inline_fragment, "fragment", fragment_snapshot))

    operation_params = {
        "mode": product.mode,
        "fragments": fragment_provenance_payload(product.fragments),
        "junctions": [
            junction.model_dump()
            for junction in [
                assembly_junction_to_response(item) for item in product.junctions
            ]
        ],
        "warnings": product.warnings,
        "validation_notes": product.validation_notes,
        "topology": "circular" if product.circular else "linear",
    }
    if extra_operation_params:
        operation_params.update(extra_operation_params)

    sequence_name = (
        name or ""
    ).strip() or f"{product.mode.replace('_', ' ').title()} product"
    product_features = (
        list(features_override) if features_override is not None
        else map_product_features(product, content_sources)
    )
    if parent is not None:
        sequence_row = create_child_sequence(
            parent=parent,
            sequence=product.sequence,
            name=sequence_name,
            circular=product.circular,
            operation=product.mode,
            operation_params=operation_params,
            features=product_features,
        )
        if save_description is not None:
            sequence_row.description = save_description
    else:
        sequence_row = NucleotideSequence(
            id=str(uuid.uuid4()),
            name=sequence_name,
            description=save_description,
            sequence=product.sequence,
            sequence_type="dna",
            is_circular=product.circular,
            length=len(product.sequence),
            features=product_features,
            primers=[],
            organism=None,
            accession=None,
            source_file=None,
            gc_content=round(
                (
                    (product.sequence.count("G") + product.sequence.count("C"))
                    / max(len(product.sequence), 1)
                )
                * 100,
                2,
            ),
            parent_id=None,
            operation=product.mode,
            operation_params=operation_params,
            version=1,
        )

    sequence_row.molecule_strandedness = assembled_strandedness(
        (resolved[1].molecule_strandedness for resolved in {id(v): v for v in resolved_sources.values()}.values())
    )
    sequence_row.primers = product_primers or []

    await record_generated_sequence(
        session,
        sequence_row,
        parent=parent,
        operation_kind=product.mode,
        implementation="services.assembly",
        parameters=operation_params,
        warnings=list(product.warnings),
        provenance=_assembly_product_provenance(product),
        input_revisions=input_revisions,
        inline_inputs=inline_inputs,
    )
    await session.commit()
    await session.refresh(sequence_row)
    return sequence_row


@router.post("/pcr", response_model=MolbioOperationResponse)
async def pcr(request: PCRRequest, session: AsyncSession = Depends(get_molbio_session)):
    parent = await resolve_sequence(request, session)
    if parent.sequence_type != "dna":
        raise HTTPException(status_code=400, detail="PCR prediction requires a DNA template. Convert RNA to cDNA in a reverse-transcription workflow first.")
    forward_primer, _ = normalize_primer_sequence(request.primer_fwd, "dna")
    reverse_primer, _ = normalize_primer_sequence(request.primer_rev, "dna")
    try:
        resolved_tm_settings = PrimerTmSettings.model_validate(request.tm_settings)
        reaction_metadata = PCRReactionMetadata.model_validate(request.reaction_settings).model_dump(exclude_none=True)
        cycling_metadata = PCRCyclingMetadata.model_validate(request.cycling_assumptions).model_dump(exclude_none=True)
    except ValueError as exc:
        raise HTTPException(
            status_code=400, detail=f"Invalid PCR settings: {exc}"
        ) from exc

    try:
        product = await run_in_threadpool(
            pcr_product, parent.sequence, forward_primer, reverse_primer,
            circular=parent.is_circular, sequence_type="dna",
            min_anneal_length=request.min_anneal_length,
            forward_binding=(request.forward_binding.start, request.forward_binding.anneal_length) if request.forward_binding else None,
            reverse_binding=(request.reverse_binding.start, request.reverse_binding.anneal_length) if request.reverse_binding else None,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc

    forward_anneal = forward_primer[-product.forward_binding.anneal_length:]
    reverse_anneal = reverse_primer[-product.reverse_binding.anneal_length:]

    forward_tm = await run_in_threadpool(calculate_primer_tm_result,
        forward_anneal,
        sequence_type="dna",
        settings=resolved_tm_settings,
    )
    reverse_tm = await run_in_threadpool(calculate_primer_tm_result,
        reverse_anneal,
        sequence_type="dna",
        settings=resolved_tm_settings,
    )
    forward_full_tm = forward_tm if forward_anneal == forward_primer else await run_in_threadpool(
        calculate_primer_tm_result, forward_primer, sequence_type="dna", settings=resolved_tm_settings,
    )
    reverse_full_tm = reverse_tm if reverse_anneal == reverse_primer else await run_in_threadpool(
        calculate_primer_tm_result, reverse_primer, sequence_type="dna", settings=resolved_tm_settings,
    )
    forward_details = PCRPrimerResponse(
        sequence=forward_primer, annealing_sequence=forward_anneal,
        tail_sequence=forward_primer[:product.forward_binding.overhang_length],
        binding=PCRBindingResponse(**vars(product.forward_binding)),
        annealing_tm=forward_tm.model_dump(), full_oligo_tm=forward_full_tm.model_dump(),
    )
    reverse_details = PCRPrimerResponse(
        sequence=reverse_primer, annealing_sequence=reverse_anneal,
        tail_sequence=reverse_primer[:product.reverse_binding.overhang_length],
        binding=PCRBindingResponse(**vars(product.reverse_binding)),
        annealing_tm=reverse_tm.model_dump(), full_oligo_tm=reverse_full_tm.model_dump(),
    )
    search_settings = {
        "method": "exact-3prime-suffix-v2", "min_anneal_length": request.min_anneal_length,
        "requested_forward_binding": request.forward_binding.model_dump() if request.forward_binding else None,
        "requested_reverse_binding": request.reverse_binding.model_dump() if request.reverse_binding else None,
        "forward_binding": forward_details.binding.model_dump(),
        "reverse_binding": reverse_details.binding.model_dump(),
    }
    provenance = dict(request.provenance)
    provenance.update(
        {
            "source": "api",
            "endpoint": "POST /api/molbio/pcr",
            "template_input": "stored_sequence"
            if request.sequence_id
            else "inline_sequence",
        }
    )

    forward_snapshot: dict[str, Any] = {}
    reverse_snapshot: dict[str, Any] = {}
    tm_snapshot: dict[str, Any] = {}
    request_fingerprint = ""
    if request.persist_experiment:
        forward_snapshot = {
            "sequence": forward_primer,
            "sha256": hashlib.sha256(forward_primer.encode("utf-8")).hexdigest(),
            "tm": forward_tm.model_dump(),
            **forward_details.model_dump(),
        }
        reverse_snapshot = {
            "sequence": reverse_primer,
            "sha256": hashlib.sha256(reverse_primer.encode("utf-8")).hexdigest(),
            "tm": reverse_tm.model_dump(),
            **reverse_details.model_dump(),
        }
        tm_snapshot = {
            "settings": resolved_tm_settings.model_dump(),
            "scope": "Tm of selected template-annealing suffix; full-oligo Tm is recorded separately",
            "search_settings": search_settings,
            "forward": forward_tm.model_dump(),
            "reverse": reverse_tm.model_dump(),
            "algorithm_definition": TM_ALGORITHM_DEFS.get(resolved_tm_settings.algorithm),
            "salt_correction_definition": TM_SALT_CORRECTION_DEFS.get(
                resolved_tm_settings.salt_correction
            ),
        }
        template_revision = (
            await current_molecular_revision(session, parent.id)
            if request.sequence_id
            else None
        )
        template_projection_snapshot = sequence_snapshot(parent)
        if not request.sequence_id:
            # The generated ORM identity is not part of an inline request.
            template_projection_snapshot.pop("id", None)
            template_projection_snapshot.pop("created_at", None)
            template_projection_snapshot.pop("updated_at", None)
        request_fingerprint = canonical_request_fingerprint(
            {
                "schema": request.schema_version,
                "template": {
                    "document_id": request.sequence_id,
                    "revision_id": template_revision.id if template_revision else None,
                    "revision_sha256": template_revision.content_sha256
                    if template_revision
                    else None,
                    "revision_snapshot": template_revision.snapshot
                    if template_revision
                    else None,
                    "projection_sha256": hashlib.sha256(
                        parent.sequence.encode("utf-8")
                    ).hexdigest(),
                    "projection_snapshot": template_projection_snapshot,
                },
                "forward_primer_snapshot": forward_snapshot,
                "reverse_primer_snapshot": reverse_snapshot,
                "tm_snapshot": tm_snapshot,
                "tm_model_revision": tm_model_revision_identity(tm_snapshot),
                "polymerase_preset_revision_id": request.polymerase_preset_revision_id,
                "reaction_settings": reaction_metadata,
                "cycling_assumptions": cycling_metadata,
                "save_intent": {
                    "save": request.save,
                    "persist_experiment": request.persist_experiment,
                    "new_name": request.new_name,
                },
                "experiment": {
                    "notes": request.notes,
                    "review_state": request.review_state,
                },
                "provenance": provenance,
                "search_settings": search_settings,
                "implementation": "services.molbio_ops.pcr_product:v2",
            }
        )

        if request.idempotency_key:
            try:
                existing = await get_pcr_by_idempotency_key(
                    session,
                    request.idempotency_key,
                    request_fingerprint=request_fingerprint,
                )
            except IdempotencyConflictError as exc:
                raise HTTPException(status_code=409, detail=str(exc)) from exc
            if existing is not None:
                return _pcr_replay_response(existing)
            # Release the read snapshot before persistence acquires SQLite's writer
            # lock. Loaded immutable identity data remains available because the
            # Mol Bio session factory uses expire_on_commit=False.
            await session.commit()

    # Unmodified primers leave a blunt product with 5'-OH ends (kept off the fingerprint above).
    product_provenance = with_unphosphorylated_blunt_ends(provenance, "pcr_product")
    product_payload = PCRProductResponse(
        sequence=product.sequence,
        start=product.start,
        end=product.end,
        length=product.length,
        wraps_origin=product.wraps_origin,
        template_span=product.template_span,
        min_anneal_length=request.min_anneal_length,
        method="exact-3prime-suffix-v2",
        forward_primer=forward_details,
        reverse_primer=reverse_details,
    )
    warnings = list(dict.fromkeys(list(forward_tm.warnings) + list(reverse_tm.warnings)))
    warnings.append("Sequence prediction from exact 3′ matches; amplification yield, efficiency and specificity under laboratory conditions are not simulated.")
    if any(base not in "ACGT" for base in parent.sequence + forward_primer + reverse_primer):
        warnings.append("IUPAC symbols represent compatible possible bases, not guaranteed template binding or a single resolved molecule.")
    if product.wraps_origin:
        warnings.append("PCR product crosses the circular sequence origin.")
    product_payload.warnings = warnings
    saved_sequence = None
    operation_id = None
    if request.save:
        amplicon_features, amplicon_primers = pcr_product_content(
            parent.features, parent.sequence, bool(parent.is_circular), product, forward_primer, reverse_primer,
            forward_tm=forward_tm.tm, reverse_tm=reverse_tm.tm, tm_settings=resolved_tm_settings.model_dump(),
        )
        saved_sequence = create_child_sequence(
            parent=parent if request.sequence_id else None,
            sequence=product.sequence,
            name=request.new_name or f"{parent.name}_PCR",
            circular=False,
            operation="pcr",
            operation_params={
                "primer_fwd": forward_primer,
                "primer_rev": reverse_primer,
                "tm_settings": resolved_tm_settings.model_dump(),
                "search_settings": search_settings,
            },
            features=amplicon_features,
            primers=amplicon_primers,
        )
        saved_sequence.molecule_strandedness = "double"
        saved_sequence.molecule_orientation = "both"

    if request.persist_experiment:
        try:
            persisted = await persist_pcr_experiment(
                session,
                template=parent,
                template_was_persisted=bool(request.sequence_id),
                forward_primer_snapshot=forward_snapshot,
                reverse_primer_snapshot=reverse_snapshot,
                tm_snapshot=tm_snapshot,
                polymerase_preset_revision_id=request.polymerase_preset_revision_id,
                reaction_settings=reaction_metadata,
                cycling_assumptions=cycling_metadata,
                product_snapshot={
                    **product_payload.model_dump(),
                    "sha256": hashlib.sha256(product.sequence.encode("utf-8")).hexdigest(),
                },
                warnings=warnings,
                notes=request.notes,
                review_state=request.review_state,
                provenance=provenance,
                product_provenance=product_provenance,
                idempotency_key=request.idempotency_key,
                request_fingerprint=request_fingerprint,
                product_sequence=saved_sequence,
            )
            await session.commit()
        except IdempotencyConflictError as exc:
            await session.rollback()
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        except IntegrityError as exc:
            await session.rollback()
            if not request.idempotency_key or not _is_pcr_idempotency_integrity_error(
                exc
            ):
                raise
            try:
                raced = await get_pcr_by_idempotency_key(
                    session,
                    request.idempotency_key,
                    request_fingerprint=request_fingerprint,
                )
            except IdempotencyConflictError as conflict:
                raise HTTPException(status_code=409, detail=str(conflict)) from conflict
            if raced is None:
                raise
            return _pcr_replay_response(raced)
        except ValueError as exc:
            await session.rollback()
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        if persisted.reused:
            return _pcr_replay_response(persisted)
        if saved_sequence is not None:
            await session.refresh(saved_sequence)
        return MolbioOperationResponse(
            sequence=saved_sequence,
            product=product_payload,
            message="PCR sequence predicted",
            experiment_id=persisted.experiment_id,
            experiment_revision_id=persisted.experiment_revision_id,
            operation_id=persisted.operation_id,
            reused=persisted.reused,
        )

    if saved_sequence is not None:
        await begin_immediate_molbio_write(session)
        operation, _ = await record_generated_sequence(
            session,
            saved_sequence,
            parent=parent if request.sequence_id else None,
            operation_kind="pcr",
            implementation="services.molbio_ops.pcr_product",
            parameters={
                "primer_fwd": forward_primer,
                "primer_rev": reverse_primer,
                "tm_settings": resolved_tm_settings.model_dump(),
                "search_settings": search_settings,
            },
            warnings=warnings,
            provenance=provenance,
            product_provenance=product_provenance,
            inline_inputs=(
                [
                    (
                        parent,
                        "template",
                        {
                            "request_source": "inline",
                            "declared_name": request.name,
                            "declared_sequence_type": request.sequence_type,
                            "declared_circular": request.is_circular,
                        },
                    )
                ]
                if request.sequence_id is None
                else []
            ),
        )
        operation_id = operation.id
        await session.commit()
        await session.refresh(saved_sequence)

    return MolbioOperationResponse(
        sequence=saved_sequence,
        product=product_payload,
        message="PCR sequence predicted",
        operation_id=operation_id,
    )


_PCR_SUMMARY_FIELDS = (
    "id", "experiment_id", "revision_number", "operation_id", "template_document_id",
    "template_revision_id", "template_sha256", "product_document_id", "product_revision_id",
    "review_state", "created_by", "created_at",
)


def _pcr_revision_summary(revision: PCRExperimentRevision) -> dict[str, Any]:
    return {field: getattr(revision, field) for field in _PCR_SUMMARY_FIELDS}


def _pcr_revision_payload(revision: PCRExperimentRevision) -> dict[str, Any]:
    from services.molbio_ngs_member_receipts import pcr_experiment_revision_payload_sha256

    return {
        "id": revision.id,
        "experiment_id": revision.experiment_id,
        "revision_number": revision.revision_number,
        "payload_sha256": pcr_experiment_revision_payload_sha256(revision),
        "operation_id": revision.operation_id,
        "template_document_id": revision.template_document_id,
        "template_revision_id": revision.template_revision_id,
        "template_sha256": revision.template_sha256,
        "template_snapshot": revision.template_snapshot,
        "forward_primer_snapshot": revision.forward_primer_snapshot,
        "reverse_primer_snapshot": revision.reverse_primer_snapshot,
        "tm_model_revision_id": revision.tm_model_revision_id,
        "tm_snapshot": revision.tm_snapshot,
        "polymerase_preset_revision_id": revision.polymerase_preset_revision_id,
        "polymerase_snapshot": revision.polymerase_snapshot,
        "reaction_settings": revision.reaction_settings,
        "cycling_assumptions": revision.cycling_assumptions,
        "product_document_id": revision.product_document_id,
        "product_revision_id": revision.product_revision_id,
        "product_snapshot": revision.product_snapshot,
        "warnings": revision.warnings,
        "notes": revision.notes,
        "review_state": revision.review_state,
        "provenance": revision.provenance,
        "created_by": revision.created_by,
        "created_at": revision.created_at,
    }


def _pcr_revision_response(
    experiment: PCRExperiment,
    revision: PCRExperimentRevision,
    *,
    parent_revision_id: Optional[str],
) -> PCRExperimentRevisionResponse:
    payload = _pcr_revision_payload(revision)
    template_snapshot = payload.get("template_snapshot")
    if not isinstance(template_snapshot, dict):
        raise ValueError("immutable PCR template snapshot is not an object")
    raw_sequence = template_snapshot.get("sequence")
    if not isinstance(raw_sequence, str):
        raise ValueError("immutable PCR template snapshot has no sequence")
    sequence_type = str(template_snapshot.get("sequence_type") or "dna")
    canonical_sequence = canonicalize_nucleotide_sequence(
        raw_sequence,
        sequence_type,
        allow_empty=False,
    )
    if canonical_sequence != raw_sequence:
        raise ValueError("immutable PCR template snapshot is not canonical")
    if hashlib.sha256(raw_sequence.encode("utf-8")).hexdigest() != revision.template_sha256:
        raise ValueError("immutable PCR template snapshot digest is invalid")
    return PCRExperimentRevisionResponse(
        **payload,
        parent_revision_id=parent_revision_id,
        relation="current" if experiment.current_revision_id == revision.id else "historical",
        reopen_destination=PCRRevisionReopenDestination(
            surface="molbio-pcr-experiment-revision",
            params=PCRRevisionReopenParams(
                experiment_id=experiment.id,
                revision_id=revision.id,
            ),
        ),
    )


@router.get("/pcr-experiments")
async def list_pcr_experiments(
    limit: int = 100,
    session: AsyncSession = Depends(get_molbio_session),
    offset: int = 0,
    summary: bool = False,
):
    bounded_limit = max(1, min(limit, 500))
    if offset < 0:
        raise HTTPException(status_code=422, detail="offset must be nonnegative")
    query = (
        select(PCRExperiment, PCRExperimentRevision)
        .outerjoin(PCRExperimentRevision, PCRExperiment.current_revision_id == PCRExperimentRevision.id)
        .order_by(PCRExperiment.updated_at.desc(), PCRExperiment.id)
        .offset(offset).limit(bounded_limit + 1)
    )
    if summary:
        query = query.options(load_only(*(getattr(PCRExperimentRevision, field) for field in _PCR_SUMMARY_FIELDS)))
    rows = (await session.execute(query)).all()
    has_more = len(rows) > bounded_limit
    items = []
    for experiment, current in rows[:bounded_limit]:
        items.append({
            "id": experiment.id, "name": experiment.name,
            "review_state": experiment.review_state,
            "current_revision_id": experiment.current_revision_id,
            "created_at": experiment.created_at, "updated_at": experiment.updated_at,
            "current_revision": (_pcr_revision_summary(current) if summary else _pcr_revision_payload(current)) if current else None,
        })
    return {"items": items, "count": len(items), "limit": bounded_limit,
            "offset": offset, "has_more": has_more,
            "next_offset": offset + len(items) if has_more else None, "summary": summary}


@router.get("/pcr-experiments/{experiment_id}")
async def get_pcr_experiment(
    experiment_id: str,
    session: AsyncSession = Depends(get_molbio_session),
    limit: Optional[int] = None,
    offset: int = 0,
    summary: bool = False,
):
    experiment = await session.get(PCRExperiment, experiment_id)
    if experiment is None:
        raise HTTPException(status_code=404, detail="PCR experiment not found")
    if offset < 0 or (limit is not None and not 1 <= limit <= 500):
        raise HTTPException(status_code=422, detail="offset must be nonnegative and limit must be 1..500")
    query = (select(PCRExperimentRevision)
             .where(PCRExperimentRevision.experiment_id == experiment.id)
             .order_by(PCRExperimentRevision.revision_number.desc())
             .offset(offset))
    if limit is not None:
        query = query.limit(limit + 1)
    if summary:
        query = query.options(load_only(*(getattr(PCRExperimentRevision, field) for field in _PCR_SUMMARY_FIELDS)))
    revisions = list((await session.execute(query)).scalars())
    has_more = limit is not None and len(revisions) > limit
    if limit is not None:
        revisions = revisions[:limit]
    return {
        "id": experiment.id,
        "name": experiment.name,
        "review_state": experiment.review_state,
        "current_revision_id": experiment.current_revision_id,
        "created_at": experiment.created_at,
        "updated_at": experiment.updated_at,
        "revisions": [(_pcr_revision_summary(revision) if summary else _pcr_revision_payload(revision)) for revision in revisions],
        "limit": limit, "offset": offset, "summary": summary, "has_more": has_more,
        "next_offset": offset + len(revisions) if has_more else None,
    }


@router.get(
    "/pcr-experiments/{experiment_id}/revisions",
    response_model=list[PCRExperimentRevisionResponse],
)
async def list_pcr_experiment_revisions(
    experiment_id: str,
    limit: int = Query(100, ge=1, le=500),
    session: AsyncSession = Depends(get_molbio_session),
    before_revision: Optional[int] = None,
) -> list[PCRExperimentRevisionResponse]:
    experiment = await session.get(PCRExperiment, experiment_id)
    if experiment is None:
        raise HTTPException(status_code=404, detail="PCR experiment not found")
    revisions = list(
        (
            await session.execute(
                select(PCRExperimentRevision)
                .where(PCRExperimentRevision.experiment_id == experiment.id)
                .where(PCRExperimentRevision.revision_number < before_revision if before_revision is not None else True)
                .order_by(PCRExperimentRevision.revision_number.desc())
                .limit(limit)
            )
        ).scalars()
    )
    revision_ids_by_number = {
        revision.revision_number: revision.id for revision in revisions
    }
    minimum_number = min((revision.revision_number for revision in revisions), default=1)
    if minimum_number > 1 and minimum_number - 1 not in revision_ids_by_number:
        previous_id = (
            await session.execute(
                select(PCRExperimentRevision.id).where(
                    PCRExperimentRevision.experiment_id == experiment.id,
                    PCRExperimentRevision.revision_number == minimum_number - 1,
                )
            )
        ).scalar_one_or_none()
        if previous_id is not None:
            revision_ids_by_number[minimum_number - 1] = previous_id
    try:
        return [
            _pcr_revision_response(
                experiment,
                revision,
                parent_revision_id=revision_ids_by_number.get(
                    revision.revision_number - 1
                ),
            )
            for revision in revisions
        ]
    except ValueError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc


@router.get(
    "/pcr-experiments/{experiment_id}/revisions/{revision_id}",
    response_model=PCRExperimentRevisionResponse,
)
async def get_pcr_experiment_revision(
    experiment_id: str,
    revision_id: str,
    session: AsyncSession = Depends(get_molbio_session),
) -> PCRExperimentRevisionResponse:
    experiment = await session.get(PCRExperiment, experiment_id)
    revision = await session.get(PCRExperimentRevision, revision_id)
    if experiment is None or revision is None or revision.experiment_id != experiment.id:
        raise HTTPException(status_code=404, detail="PCR experiment revision not found")
    parent_revision_id = None
    if revision.revision_number > 1:
        parent_revision_id = (
            await session.execute(
                select(PCRExperimentRevision.id).where(
                    PCRExperimentRevision.experiment_id == experiment.id,
                    PCRExperimentRevision.revision_number == revision.revision_number - 1,
                )
            )
        ).scalar_one_or_none()
    try:
        return _pcr_revision_response(
            experiment,
            revision,
            parent_revision_id=parent_revision_id,
        )
    except ValueError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc


@router.patch("/pcr-experiments/{experiment_id}/review-state")
async def update_pcr_experiment_review_state(
    experiment_id: str,
    request: PCRReviewStateRequest,
    session: AsyncSession = Depends(get_molbio_session),
    authenticated_actor: Optional[str] = Depends(authenticated_molbio_reviewer),
):
    trusted_actor = (
        authenticated_actor if isinstance(authenticated_actor, str) else None
    )
    if request.review_state in {"approved", "rejected"} and trusted_actor is None:
        raise HTTPException(
            status_code=403,
            detail="An authenticated reviewer or administrator is required for this decision",
        )
    try:
        await begin_immediate_molbio_write(session)
        review_provenance = dict(request.provenance)
        revision = await revise_pcr_review_state(
            session,
            experiment_id=experiment_id,
            review_state=request.review_state,
            notes=request.notes,
            provenance=review_provenance,
        )
        await session.commit()
    except ValueError as exc:
        await session.rollback()
        status = 404 if "not found" in str(exc).lower() else 400
        raise HTTPException(status_code=status, detail=str(exc)) from exc
    return _pcr_revision_payload(revision)


@router.get("/sequences/{sequence_id}/project-export-history")
async def read_project_export_history(
    sequence_id: str,
    revision_id: str = Query(min_length=1, max_length=128),
    session: AsyncSession = Depends(get_molbio_session),
) -> dict[str, Any]:
    from services.molbio_project_history import project_export_history
    try:
        return await project_export_history(session, sequence_id, revision_id)
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except OverflowError as exc:
        raise HTTPException(status_code=413, detail=str(exc)) from exc


@router.get("/operations/{operation_id}")
async def get_molecular_operation(
    operation_id: str,
    session: AsyncSession = Depends(get_molbio_session),
) -> dict[str, Any]:
    operation = await session.get(MolecularOperation, operation_id)
    if operation is None:
        raise HTTPException(status_code=404, detail="molecular operation not found")
    inputs = list(
        (
            await session.scalars(
                select(MolecularOperationInput)
                .where(MolecularOperationInput.operation_id == operation_id)
                .order_by(MolecularOperationInput.position, MolecularOperationInput.id)
            )
        ).all()
    )
    outputs = list(
        (
            await session.scalars(
                select(MolecularOperationOutput)
                .where(MolecularOperationOutput.operation_id == operation_id)
                .order_by(MolecularOperationOutput.position, MolecularOperationOutput.id)
            )
        ).all()
    )
    output_documents = {}
    if outputs:
        output_documents = dict((await session.execute(
            select(MolecularRevision.id, MolecularRevision.document_id)
            .where(MolecularRevision.id.in_([item.revision_id for item in outputs]))
        )).all())
    payload: dict[str, Any] = {
        "operation_id": operation.id,
        "operation_type": operation.operation_kind,
        "status": operation.status,
        "request_fingerprint_sha256": operation.request_fingerprint,
        "inputs": [
            {"revision_id": item.revision_id, "role": item.role, "ordinal": item.position}
            for item in inputs
        ],
        "outputs": [
            {"revision_id": item.revision_id, "document_id": output_documents.get(item.revision_id),
             "role": item.role, "ordinal": item.position}
            for item in outputs
        ],
    }
    if operation.operation_kind == "alignment":
        params = dict(operation.parameters or {})
        payload["summary"] = params.get("summary")
        payload["has_full_result"] = isinstance(params.get("result"), dict)
    return payload


def _observed_junction_sites(product, request: LigationAssemblyRequest):
    if not request.observe_enzymes:
        return None
    try:
        return observe_junction_sites(product, request.observe_enzymes)
    except AssemblyError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.post("/assembly/ligation/simulate", response_model=AssemblyOperationResponse)
async def simulate_ligation_assembly(request: LigationAssemblyRequest):
    try:
        product = await run_in_threadpool(simulate_ligation,
            [build_assembly_fragment(fragment) for fragment in request.fragments],
            circular=request.circular,
        )
    except AssemblyError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc

    return AssemblyOperationResponse(
        product=assembly_product_to_response(product),
        message=f"Validated ligation across {len(product.fragments)} fragments",
        junction_sites=_observed_junction_sites(product, request),
    )


@router.post("/assembly/ligation/save", response_model=AssemblyOperationResponse)
async def save_ligation_assembly(
    request: LigationAssemblyRequest,
    session: AsyncSession = Depends(get_molbio_session),
    response_view: Literal["full", "compact"] = "full",
):
    try:
        product = await run_in_threadpool(simulate_ligation,
            [build_assembly_fragment(fragment) for fragment in request.fragments],
            circular=request.circular,
        )
    except AssemblyError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc

    saved = await persist_assembly_product(
        session,
        product=product,
        name=request.new_name,
        save_description=request.save_description,
        extra_operation_params={"assembly_request": request.model_dump(mode="json")},
    )
    return AssemblyOperationResponse(
        product=assembly_product_to_response(product),
        saved_sequence=(SavedSequenceMetadata.model_validate(saved) if response_view == "compact" else saved),
        message=f"Saved ligation product '{saved.name}'",
        junction_sites=_observed_junction_sites(product, request),
    )


@router.post("/mutagenesis", response_model=MolbioOperationResponse)
async def mutagenesis(
    request: MutagenesisRequest, session: AsyncSession = Depends(get_molbio_session)
):
    parent = await resolve_sequence(request, session)
    sequence_type = normalize_sequence_type(parent.sequence_type, parent.sequence)
    mutations: list[dict[str, Any]] = []
    for mutation in request.mutations:
        try:
            to_residue = canonicalize_nucleotide_sequence(
                mutation.to,
                sequence_type,
                allow_empty=False,
            )
            from_residue = (
                canonicalize_nucleotide_sequence(
                    mutation.from_base,
                    sequence_type,
                    allow_empty=False,
                )
                if mutation.from_base is not None
                else None
            )
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        if len(to_residue) != 1 or (
            from_residue is not None and len(from_residue) != 1
        ):
            raise HTTPException(
                status_code=400,
                detail="Mutations require exactly one source and one replacement residue",
            )
        mutations.append({"pos": mutation.pos, "from": from_residue, "to": to_residue})
    try:
        mutated = apply_mutations(parent.sequence, mutations)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    if not request.save:
        return MolbioOperationResponse(message="Mutagenesis complete")

    new_name = request.new_name or f"{parent.name}_mut"
    seq_obj = create_child_sequence(
        parent=parent if request.sequence_id else None,
        sequence=mutated,
        name=new_name,
        circular=parent.is_circular,
        operation="mutagenesis",
        operation_params={"mutations": mutations},
    )
    await record_generated_sequence(
        session,
        seq_obj,
        parent=parent if request.sequence_id else None,
        operation_kind="mutagenesis",
        implementation="services.molbio_ops.apply_mutations",
        parameters={"mutations": mutations},
        provenance={"source": "api"},
        inline_inputs=(
            [
                (
                    parent,
                    "template",
                    {
                        "request_source": "inline",
                        "declared_name": request.name,
                        "declared_sequence_type": request.sequence_type,
                        "declared_circular": request.is_circular,
                    },
                )
            ]
            if request.sequence_id is None
            else []
        ),
    )
    await session.commit()
    await session.refresh(seq_obj)
    return MolbioOperationResponse(sequence=seq_obj, message="Mutagenesis complete")


def _assembly_request_fingerprint(request: BaseModel) -> str:
    values = request.model_dump(mode="json", exclude={
        "computation_id", "selected_candidate_checksum", "selected_plan_checksum", "new_name", "save_description",
    })
    for fragment in values.get("fragments", []):
        fragment.pop("source_name", None)
        fragment.pop("name", None)
    if "junctions" in values:
        choices = [item for item in (values["junctions"] or []) if item.get("overlap") is not None or item.get("distribution") is not None]
        if choices:
            values["junctions"] = sorted(choices, key=lambda item: item["after_fragment_id"])
        else:
            del values["junctions"]
    return canonical_request_fingerprint(values)


async def _retain_assembly_result(session: AsyncSession, kind: str, request: BaseModel, result, input_revision_ids=()) -> str:
    payload = TypeAdapter(type(result)).dump_python(result, mode="json")
    operation = await create_operation(
        session, operation_kind=kind, implementation={"gibson_design": "services.assembly.pydna_gibson.design_gibson", "dnaweaver_plan": "services.assembly.dnaweaver_gibson.plan_vendor_gibson"}[kind],
        parameters={"result": payload, "result_sha256": canonical_request_fingerprint(payload)},
        request_fingerprint=_assembly_request_fingerprint(request),
        provenance={"input_revision_ids": list(input_revision_ids), "result_owner": "server_computation"},
    )
    inputs = [await session.get(MolecularRevision, revision_id) for revision_id in dict.fromkeys(input_revision_ids)]
    await add_operation_edges(session, operation, input_revisions=[
        (revision, "source", {"content_sha256": revision.content_sha256}) for revision in inputs if revision is not None
    ])
    computation_id = operation.id
    await session.commit()
    return computation_id


async def _load_assembly_result(session: AsyncSession, kind: str, request: GibsonDesignRequest | DnaWeaverPlanSaveRequest, result_type):
    fingerprint = _assembly_request_fingerprint(request)
    if request.computation_id:
        operation = await session.get(MolecularOperation, request.computation_id)
    else:
        # Older clients can identify an already computed result by its inputs.
        query = select(MolecularOperation).where(
            MolecularOperation.operation_kind == kind,
            MolecularOperation.request_fingerprint == fingerprint,
        )
        if isinstance(request, DnaWeaverPlanSaveRequest):
            query = query.where(MolecularOperation.parameters["result"]["plan_checksum"].as_string() == request.selected_plan_checksum)
        else:
            candidates = func.json_each(MolecularOperation.parameters, "$.result.candidates").table_valued("value")
            query = query.where(select(1).select_from(candidates).where(
                func.json_extract(candidates.c.value, "$.checksum") == request.selected_candidate_checksum
            ).exists())
        operation = (await session.execute(query.order_by(MolecularOperation.created_at.desc()).limit(1))).scalar_one_or_none()
    if operation is None:
        raise AssemblyError("No server-generated result matches these inputs and selected checksum; compute the design before saving")
    if operation.operation_kind != kind or operation.request_fingerprint != fingerprint:
        raise AssemblyError("The selected computation belongs to different inputs or settings")
    parameters = operation.parameters
    payload = parameters.get("result")
    if not isinstance(payload, dict) or canonical_request_fingerprint(payload) != parameters.get("result_sha256"):
        raise AssemblyError("The saved scientific computation is invalid")
    result = TypeAdapter(result_type).validate_python(payload)
    computation_id = operation.id
    await session.rollback()
    return result, computation_id


def _execute_gibson_design(request: GibsonDesignRequest) -> GibsonDesignResult:
    return design_gibson(
        [build_assembly_fragment(fragment) for fragment in request.fragments],
        preparations=[fragment.preparation for fragment in request.fragments],
        circular=request.circular,
        overlap=request.overlap,
        target_tm=request.target_tm,
        min_anneal=request.min_anneal,
        junctions=[
            JunctionSpec(item.after_fragment_id, item.overlap, item.distribution) for item in request.junctions
        ] if request.junctions else None,
    )


def _gibson_design_operation_params(
    result: GibsonDesignResult,
    candidate_checksum: str,
) -> dict[str, Any]:
    return {
        "engine": result.engine,
        "engine_version": result.engine_version,
        "candidate_checksum": candidate_checksum,
        "overlap": result.overlap,
        "target_tm": result.target_tm,
        "min_anneal": result.min_anneal,
        "source_fragments": result.source_provenance,
        "circular": result.circular,
        "primers": [
            {
                "id": primer.id,
                "fragment_id": primer.fragment_id,
                "fragment_name": primer.fragment_name,
                "direction": primer.direction,
                "full_sequence": primer.full_sequence,
                "annealing_sequence": primer.annealing_sequence,
                "tail_sequence": primer.tail_sequence,
                "tm": primer.tm,
                "warnings": primer.warnings,
                "tm_model": primer.tm_model,
                "tm_assumptions": primer.tm_assumptions,
                "template_site": primer.template_site,
                "product_site": primer.product_site,
            }
            for primer in result.primers
        ],
        "designed_fragments": [
            {
                "id": fragment.id,
                "name": fragment.name,
                "preparation": fragment.preparation,
                "sequence": fragment.sequence,
                "checksum": fragment.checksum,
                "primer_ids": fragment.primer_ids,
            }
            for fragment in result.designed_fragments
        ],
        "validator": {
            "engine": "services.assembly.gibson.simulate_gibson",
            "validation": "exact_sequence_and_topology",
        },
        "design_warnings": result.warnings,
    }


def _dnaweaver_plan_to_response(
    plan: DnaWeaverGibsonPlan,
    *,
    vendor_name: str,
    saved_sequence: NucleotideSequence | NucleotideSequenceResponse | None = None,
    message: str = "Planned vendor Gibson fragments and validated the exact product with pydna",
) -> DnaWeaverPlanResponse:
    return DnaWeaverPlanResponse(
        planner_engine=plan.engine,
        planner_version=plan.engine_version,
        validator_engine=plan.validator_engine,
        validator_version=plan.validator_version,
        vendor_name=vendor_name,
        estimated_price=plan.estimated_price,
        estimated_lead_time_days=plan.lead_time_days,
        ordered_fragments=[
            AssemblyFragmentSchema(
                id=fragment.id,
                name=fragment.name,
                sequence=fragment.sequence,
                sequence_sha256=hashlib.sha256(
                    fragment.sequence.encode("ascii")
                ).hexdigest(),
                orientation=fragment.orientation,
                circular=False,
                role=fragment.role,
                source_sequence_id=fragment.source_sequence_id,
                source_name=fragment.source_name,
                source_revision=fragment.source_revision,
                source_start=fragment.source_start,
                source_end=fragment.source_end,
                source_wraps_origin=fragment.source_wraps_origin,
                metadata=fragment.metadata,
            )
            for fragment in plan.product.fragments
        ],
        quote={
            "vendor_name": vendor_name,
            "estimated_price": plan.estimated_price,
            "estimated_lead_time_days": plan.lead_time_days,
            "source_intervals": plan.source_intervals,
            "currency": "unspecified",
            "assumption": "Configured per-base price/lead-time model; obtain a vendor quote before ordering",
        },
        pydna_exact_candidate_count=plan.pydna_exact_candidate_count,
        selected_product=assembly_product_to_response(plan.product),
        target_checksum=plan.target_checksum,
        plan_checksum=plan.plan_checksum,
        planning_parameters=plan.planning_parameters,
        manufacturability_profile=plan.manufacturability_profile,
        quality_checks=[
            DnaWeaverQualityCheckResponse(**item) for item in plan.quality_checks
        ],
        order_ready=plan.order_ready,
        warnings=plan.warnings,
        validation_notes=plan.product.validation_notes,
        saved_sequence=(
            NucleotideSequenceResponse.model_validate(saved_sequence)
            if saved_sequence
            else None
        ),
        message=message,
    )


def _execute_dnaweaver_plan(
    request: DnaWeaverPlanRequest, target_sequence: str
) -> DnaWeaverGibsonPlan:
    return plan_vendor_gibson(
        target_sequence,
        circular=request.circular,
        min_fragment_length=request.min_fragment_length,
        max_fragment_length=request.max_fragment_length,
        overlap_length=request.overlap_length,
        vendor_name=request.vendor_name,
        price_per_bp=request.price_per_bp,
        lead_time_days=request.lead_time_days,
    )


async def _resolve_dnaweaver_target(
    request: DnaWeaverPlanRequest,
    session: AsyncSession,
) -> tuple[str, Optional[NucleotideSequence]]:
    if not request.target_sequence_id:
        return request.target_sequence, None
    source = await session.get(NucleotideSequence, request.target_sequence_id)
    if source is None:
        raise AssemblyError("The selected target sequence no longer exists")
    requested = "".join(request.target_sequence.split()).upper()
    if requested != source.sequence.upper() or request.circular != source.is_circular:
        raise AssemblyError(
            "The selected target changed after it was loaded; reload it before planning or saving"
        )
    return source.sequence, source


async def _dnaweaver_target_features(session: AsyncSession, request: DnaWeaverPlanRequest, sequence: str) -> list[dict[str, Any]]:
    """The planned product is the selected target itself, so its annotations carry over unchanged."""
    source = await session.get(NucleotideSequence, request.target_sequence_id) if request.target_sequence_id else None
    if source is None or source.sequence.upper() != sequence.upper():
        return []
    return [dict(feature) for feature in (source.features or []) if isinstance(feature, dict)]


def _dnaweaver_operation_params(
    plan: DnaWeaverGibsonPlan,
    request: DnaWeaverPlanSaveRequest,
) -> dict[str, Any]:
    return {
        "engine": plan.engine,
        "engine_version": plan.engine_version,
        "validator_engine": plan.validator_engine,
        "validator_version": plan.validator_version,
        "plan_checksum": plan.plan_checksum,
        "candidate_checksum": hashlib.sha256(
            plan.product.sequence.encode("ascii")
        ).hexdigest(),
        "target_checksum": plan.target_checksum,
        "target_sequence_id": request.target_sequence_id,
        "planning_parameters": plan.planning_parameters,
        "manufacturability_profile": plan.manufacturability_profile,
        "quality_checks": plan.quality_checks,
        "order_ready": plan.order_ready,
        "estimated_price": plan.estimated_price,
        "estimated_lead_time_days": plan.lead_time_days,
        "pydna_exact_candidate_count": plan.pydna_exact_candidate_count,
        "source_intervals": plan.source_intervals,
        "ordered_fragments": [
            {
                "id": fragment.id,
                "name": fragment.name,
                "sequence": fragment.sequence,
                "sequence_sha256": hashlib.sha256(
                    fragment.sequence.encode("ascii")
                ).hexdigest(),
                "length": len(fragment.sequence),
                "source_core_start": fragment.metadata.get("source_core_start"),
                "source_core_end": fragment.metadata.get("source_core_end"),
                "terminal_overlap_length": fragment.metadata.get(
                    "terminal_overlap_length"
                ),
                "preparation": "ready_linear",
                "procurement": "vendor_purchase",
            }
            for fragment in plan.product.fragments
        ],
    }


@router.post("/assembly/gibson/dnaweaver/plan", response_model=DnaWeaverPlanResponse)
async def plan_dnaweaver_gibson_assembly(
    request: DnaWeaverPlanRequest,
    session: AsyncSession = Depends(get_molbio_session),
):
    try:
        target, source = await _resolve_dnaweaver_target(request, session)
        revision = await current_molecular_revision(session, source.id) if source is not None else None
        revision_ids = [revision.id] if revision is not None else []
        await session.rollback()
        plan = await run_in_threadpool(_execute_dnaweaver_plan, request, target)
        response = _dnaweaver_plan_to_response(plan, vendor_name=request.vendor_name)
        response.computation_id = await _retain_assembly_result(session, "dnaweaver_plan", request, plan, revision_ids)
        return response
    except AssemblyError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.post("/assembly/gibson/dnaweaver/save", response_model=DnaWeaverPlanResponse)
async def save_dnaweaver_gibson_assembly(
    request: DnaWeaverPlanSaveRequest,
    session: AsyncSession = Depends(get_molbio_session),
):
    try:
        plan, computation_id = await _load_assembly_result(session, "dnaweaver_plan", request, DnaWeaverGibsonPlan)
        if request.selected_plan_checksum != plan.plan_checksum:
            raise AssemblyError(
                "Selected DNA Weaver plan checksum is stale or invalid; plan again before saving"
            )
        saved = await persist_assembly_product(
            session,
            product=plan.product,
            name=request.new_name,
            save_description=request.save_description,
            extra_operation_params={"computation_id": computation_id, **_dnaweaver_operation_params(plan, request)},
            features_override=await _dnaweaver_target_features(session, request, plan.product.sequence),
        )
        response = _dnaweaver_plan_to_response(
            plan,
            vendor_name=request.vendor_name,
            saved_sequence=NucleotideSequenceResponse.model_validate(saved).model_copy(update={
                "operation_params": await resolve_sequence_operation_params(session, saved.operation_params),
            }),
            message="Saved the computed and pydna-validated DNA Weaver purchase plan without replanning",
        )
        response.computation_id = computation_id
        return response
    except AssemblyError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.post("/assembly/gibson/design", response_model=GibsonDesignResponse)
async def design_gibson_assembly(
    request: GibsonDesignRequest,
    session: AsyncSession = Depends(get_molbio_session),
):
    try:
        bound_request = request.model_copy(deep=True)
        revision_ids = []
        for fragment in bound_request.fragments:
            if fragment.source_sequence_id:
                revision, _source = await _assembly_source_revision(session, fragment.source_sequence_id, fragment.source_revision)
                fragment.source_revision = revision.revision_number
                revision_ids.append(revision.id)
        await session.rollback()
        result = await run_in_threadpool(_execute_gibson_design, bound_request)
        response = gibson_design_to_response(result)
        response.computation_id = await _retain_assembly_result(session, "gibson_design", request, result, revision_ids)
        return response
    except AssemblyError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


def _gibson_product_primers(result: GibsonDesignResult) -> list[dict[str, Any]]:
    primers = []
    for primer in result.primers:
        site = primer.product_site
        payload = {
            "id": primer.id,
            "name": f"{primer.fragment_name} {primer.direction}",
            "sequence": primer.full_sequence,
            "sequence_type": "dna",
            "start": site["start"] if site else 0,
            "end": site["end"] if site else 0,
            "strand": 1 if primer.direction == "forward" else -1,
            "tm": primer.tm if site else None,
            "notes": {
                "fragment_id": primer.fragment_id,
                "annealing_sequence": primer.annealing_sequence,
                "tail_sequence": primer.tail_sequence,
                "warnings": primer.warnings,
                "tm_model": primer.tm_model,
                "tm_assumptions": primer.tm_assumptions,
            },
        }
        if site is None:
            payload["binding_status"] = "needs_review"
        primers.append(payload)
    return primers


async def _save_gibson_children(session, saved, result: GibsonDesignResult, selected) -> None:
    from services.assembly.gibson_children import save_designed_fragments
    operation_id = (saved.operation_params or {}).get("operation_id")
    if not operation_id:
        return
    revisions = {}
    for fragment in selected.product.fragments:
        if fragment.source_sequence_id:
            revision, _ = await _assembly_source_revision(session, fragment.source_sequence_id, fragment.source_revision)
            revisions[(fragment.source_sequence_id, fragment.source_revision)] = revision
    await save_designed_fragments(session, operation_id, result, selected.product.fragments, revisions)
    await session.commit()


@router.post("/assembly/gibson/design/save", response_model=GibsonDesignResponse)
async def save_designed_gibson_assembly(
    request: GibsonDesignRequest,
    session: AsyncSession = Depends(get_molbio_session),
    response_view: Literal["full", "compact"] = "full",
):
    if not request.selected_candidate_checksum:
        raise HTTPException(
            status_code=400, detail="A selected candidate checksum is required"
        )
    try:
        result, computation_id = await _load_assembly_result(session, "gibson_design", request, GibsonDesignResult)
        selected = next(
            (
                candidate
                for candidate in result.candidates
                if candidate.checksum == request.selected_candidate_checksum
            ),
            None,
        )
        if selected is None or not selected.exact_match:
            raise AssemblyError(
                "Selected candidate checksum is not a valid exact design candidate"
            )
        result.selected_candidate_checksum = request.selected_candidate_checksum
        saved = await persist_assembly_product(
            session,
            product=selected.product,
            name=request.new_name,
            save_description=request.save_description,
            extra_operation_params={"computation_id": computation_id, **_gibson_design_operation_params(
                result,
                request.selected_candidate_checksum,
            ), "design_request": request.model_dump(mode="json", exclude={
                "computation_id", "selected_candidate_checksum", "new_name", "save_description",
            })},
            product_primers=_gibson_product_primers(result),
        )
        await _save_gibson_children(session, saved, result, selected)
        response = gibson_design_to_response(
            result,
            saved_sequence=(SavedSequenceMetadata.model_validate(saved) if response_view == "compact" else NucleotideSequenceResponse.model_validate(saved).model_copy(update={
                "operation_params": await resolve_sequence_operation_params(session, saved.operation_params),
            })),
            message="Saved the computed Gibson assembly without replanning",
        )
        response.computation_id = computation_id
        return response
    except AssemblyError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.post("/assembly/gibson/simulate", response_model=AssemblyOperationResponse)
async def simulate_gibson_assembly(request: GibsonAssemblyRequest):
    try:
        product = await run_in_threadpool(simulate_gibson,
            [build_assembly_fragment(fragment) for fragment in request.fragments],
            circular=request.circular,
            minimum_overlap=request.minimum_overlap,
            preferred_overlap=_requested_preferred_overlap(request),
            maximum_overlap=request.maximum_overlap,
        )
    except AssemblyError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc

    return AssemblyOperationResponse(
        product=assembly_product_to_response(product),
        message=f"Validated Gibson assembly across {len(product.fragments)} fragments",
    )


@router.post("/assembly/gibson/save", response_model=AssemblyOperationResponse)
async def save_gibson_assembly(
    request: GibsonAssemblyRequest,
    session: AsyncSession = Depends(get_molbio_session),
    response_view: Literal["full", "compact"] = "full",
):
    try:
        product = await run_in_threadpool(simulate_gibson,
            [build_assembly_fragment(fragment) for fragment in request.fragments],
            circular=request.circular,
            minimum_overlap=request.minimum_overlap,
            preferred_overlap=_requested_preferred_overlap(request),
            maximum_overlap=request.maximum_overlap,
        )
    except AssemblyError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc

    saved = await persist_assembly_product(
        session,
        product=product,
        name=request.new_name,
        save_description=request.save_description,
    )
    return AssemblyOperationResponse(
        product=assembly_product_to_response(product),
        saved_sequence=(SavedSequenceMetadata.model_validate(saved) if response_view == "compact" else NucleotideSequenceResponse.model_validate(saved).model_copy(update={
                "operation_params": await resolve_sequence_operation_params(session, saved.operation_params),
            })),
        message=f"Saved Gibson product '{saved.name}'",
    )


@router.get("/assembly/golden-gate/options")
async def golden_gate_options():
    try:
        enzymes = catalog_golden_gate_options()
    except AssemblyError as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc
    first = enzymes[0] if enzymes else None
    from services.assembly.golden_gate_workflow_types import REQUEST_ADAPTER, SaveDesignRequest
    from services.assembly.golden_gate_fidelity import discover_datasets
    return {
        "raw_design": {
            "schema_version": "bms.golden-gate-design.v1",
            "request_schema": REQUEST_ADAPTER.json_schema(),
            "save_schema": SaveDesignRequest.model_json_schema(),
            "raw_enzyme_adapters": sorted(enzyme.canonical_name for enzyme in enzymes),
            "datasets": discover_datasets(),
            "limitations": ["No kinetic or exhaustive competing-product simulation", "No shipped standard presets or combinatorial scheduler",
                "Raw adapters describe catalog cleavage geometry; substrate modification and enzyme activity requirements still apply"],
        },
        "catalog": (
            {
                "catalog_id": first.catalog_id,
                "catalog_sha256": first.catalog_sha256,
            }
            if first is not None
            else None
        ),
        "enzymes": [
            {
                "enzyme_id": enzyme.enzyme_id,
                "canonical_name": enzyme.canonical_name,
                "overhang_length": enzyme.overhang_length,
            }
            for enzyme in enzymes
        ],
    }


@router.post("/assembly/golden-gate/simulate", response_model=AssemblyOperationResponse)
async def simulate_golden_gate_assembly(request: GoldenGateAssemblyRequest):
    try:
        enzyme = resolve_golden_gate_enzyme(
            enzyme_id=request.enzyme_id,
            catalog_id=request.catalog_id,
            expected_catalog_sha256=request.expected_catalog_sha256,
        )
        product = await run_in_threadpool(simulate_golden_gate,
            [build_assembly_fragment(fragment) for fragment in request.fragments],
            enzyme=enzyme,
            circular=request.circular,
        )
    except GoldenGateCatalogNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except GoldenGateCatalogDigestMismatchError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    except GoldenGateInvalidDNAError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    except GoldenGateAnalysisLimitError as exc:
        raise HTTPException(status_code=413, detail=str(exc)) from exc
    except AssemblyError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc

    authority = product.golden_gate_authority
    if authority is None:
        raise HTTPException(status_code=500, detail="Golden Gate authority is unavailable")
    return AssemblyOperationResponse(
        product=assembly_product_to_response(product),
        message=f"Validated {authority.enzyme_id} Golden Gate assembly across {len(product.fragments)} fragments",
    )


@router.post("/assembly/golden-gate/save", response_model=AssemblyOperationResponse)
async def save_golden_gate_assembly(
    request: GoldenGateAssemblyRequest,
    session: AsyncSession = Depends(get_molbio_session),
    response_view: Literal["full", "compact"] = "full",
):
    try:
        enzyme = resolve_golden_gate_enzyme(
            enzyme_id=request.enzyme_id,
            catalog_id=request.catalog_id,
            expected_catalog_sha256=request.expected_catalog_sha256,
        )
        product = await run_in_threadpool(simulate_golden_gate,
            [build_assembly_fragment(fragment) for fragment in request.fragments],
            enzyme=enzyme,
            circular=request.circular,
        )
    except GoldenGateCatalogNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except GoldenGateCatalogDigestMismatchError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    except GoldenGateInvalidDNAError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    except GoldenGateAnalysisLimitError as exc:
        raise HTTPException(status_code=413, detail=str(exc)) from exc
    except AssemblyError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc

    authority = product.golden_gate_authority
    if authority is None:
        raise HTTPException(status_code=500, detail="Golden Gate authority is unavailable")
    saved = await persist_assembly_product(
        session,
        product=product,
        name=request.new_name,
        save_description=request.save_description,
        extra_operation_params={
            "assembly_request": request.model_dump(mode="json"),
            "enzyme_id": authority.enzyme_id,
            "catalog_id": authority.catalog_id,
            "catalog_sha256": authority.catalog_sha256,
        },
    )
    return AssemblyOperationResponse(
        product=assembly_product_to_response(product),
        saved_sequence=(SavedSequenceMetadata.model_validate(saved) if response_view == "compact" else saved),
        message=f"Saved Golden Gate product '{saved.name}'",
    )


@router.post("/alignment", response_model=SequenceAlignmentResponse)
async def align_molecular_sequences(request: SequenceAlignmentRequest):
    """Align two nucleotide sequences and return rendered alignment plus variant events."""
    try:
        result = await run_in_threadpool(
            align_sequences,
            request.reference_sequence,
            request.query_sequence,
            AlignmentSettings(
                mode=request.settings.mode,
                strand=request.settings.strand,
                reference_is_circular=request.settings.reference_is_circular,
                match_score=request.settings.match_score,
                mismatch_score=request.settings.mismatch_score,
                gap_open_score=request.settings.gap_open_score,
                gap_extend_score=request.settings.gap_extend_score,
            ),
        )
    except SequenceAlignmentError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc

    return SequenceAlignmentResponse(
        reference_name=request.reference_name,
        query_name=request.query_name,
        **result,
    )


def _saved_alignment_response(operation: MolecularOperation) -> SavedSequenceAlignmentResponse:
    summary = dict(operation.parameters or {}).get("summary")
    if not isinstance(summary, dict):
        raise HTTPException(status_code=500, detail="saved alignment summary is invalid")
    return SavedSequenceAlignmentResponse(
        operation_id=operation.id,
        title=str(summary["title"]),
        reference_sequence_id=str(summary["reference_sequence_id"]),
        reference_revision_id=str(summary["reference_revision_id"]),
        query_sequence_id=str(summary["query_sequence_id"]),
        query_revision_id=str(summary["query_revision_id"]),
        score=float(summary["score"]),
        identity_pct=float(summary["identity_pct"]),
        variant_count=int(summary["variant_count"]),
        created_at=operation.created_at,
        reopen_href=f"/designer?section=experiments&molbio_operation_id={operation.id}",
    )


@router.post("/alignment/save", response_model=SavedSequenceAlignmentResponse, status_code=201)
async def save_molecular_alignment(
    request: SavedSequenceAlignmentRequest,
    session: AsyncSession = Depends(get_molbio_session),
) -> SavedSequenceAlignmentResponse:
    """Persist an alignment summary and exact immutable input lineage only on explicit save."""
    fingerprint = canonical_request_fingerprint(request.model_dump(mode="json"))
    existing = (
        await session.execute(
            select(MolecularOperation).where(
                MolecularOperation.idempotency_key == request.idempotency_key
            )
        )
    ).scalar_one_or_none()
    if existing is not None:
        if existing.request_fingerprint != fingerprint:
            await session.rollback()
            raise HTTPException(status_code=409, detail="idempotency key conflicts with another saved alignment")
        response = _saved_alignment_response(existing)
        await session.rollback()
        return response

    reference = await session.get(MolecularRevision, request.reference_revision_id)
    query = await session.get(MolecularRevision, request.query_revision_id)
    if reference is None or reference.document_id != request.reference_sequence_id:
        await session.rollback()
        raise HTTPException(status_code=404, detail="exact reference molecular revision not found")
    if query is None or query.document_id != request.query_sequence_id:
        await session.rollback()
        raise HTTPException(status_code=404, detail="exact query molecular revision not found")
    reference_sequence = reference.snapshot.get("sequence") if isinstance(reference.snapshot, dict) else None
    query_sequence = query.snapshot.get("sequence") if isinstance(query.snapshot, dict) else None
    if not isinstance(reference_sequence, str) or not isinstance(query_sequence, str):
        await session.rollback()
        raise HTTPException(status_code=409, detail="exact molecular revision snapshot is invalid")

    reference_name = (
        str(reference.snapshot.get("name") or "").strip()
        if isinstance(reference.snapshot, dict)
        else ""
    ) or request.reference_sequence_id
    query_name = (
        str(query.snapshot.get("name") or "").strip()
        if isinstance(query.snapshot, dict)
        else ""
    ) or request.query_sequence_id

    ref_start = request.reference_start
    ref_end = request.reference_end
    aligned_reference_sequence = reference_sequence
    if ref_start is not None or ref_end is not None:
        slice_start = 0 if ref_start is None else ref_start
        slice_end = len(reference_sequence) if ref_end is None else ref_end
        if slice_start < 0 or slice_end > len(reference_sequence) or slice_start >= slice_end:
            await session.rollback()
            raise HTTPException(
                status_code=400,
                detail="Invalid reference_start/reference_end alignment window",
            )
        aligned_reference_sequence = reference_sequence[slice_start:slice_end]

    # Immutable inputs can be computed without reserving SQLite's writer (or
    # retaining a read snapshot) while unrelated edits are being saved.
    await session.rollback()
    try:
        result = await run_in_threadpool(
            align_sequences,
            aligned_reference_sequence,
            query_sequence,
            AlignmentSettings(**request.settings.model_dump()),
        )
        full_result = {
            **result,
            "reference_name": reference_name,
            "query_name": query_name,
            "reference_start": ref_start,
            "reference_end": ref_end,
        }
        await begin_immediate_molbio_write(session)
        # A concurrent identical save may have published while we computed.
        existing = (await session.execute(select(MolecularOperation).where(
            MolecularOperation.idempotency_key == request.idempotency_key
        ))).scalar_one_or_none()
        if existing is not None:
            if existing.request_fingerprint != fingerprint:
                await session.rollback()
                raise HTTPException(status_code=409, detail="idempotency key conflicts with another saved alignment")
            response = _saved_alignment_response(existing)
            await session.rollback()
            return response
        reference = await session.get(MolecularRevision, request.reference_revision_id)
        query = await session.get(MolecularRevision, request.query_revision_id)
        if reference is None or query is None:
            await session.rollback()
            raise HTTPException(status_code=409, detail="immutable alignment inputs are unavailable")
        summary = {
            "title": request.title,
            "reference_sequence_id": request.reference_sequence_id,
            "reference_revision_id": reference.id,
            "reference_name": reference_name,
            "query_sequence_id": request.query_sequence_id,
            "query_revision_id": query.id,
            "query_name": query_name,
            "reference_start": ref_start,
            "reference_end": ref_end,
            "score": result["score"],
            "identity_pct": result["identity_pct"],
            "variant_count": len(result["variants"]),
        }
        operation = await create_operation(
            session,
            operation_kind="alignment",
            implementation="services.sequence_alignment.align_sequences",
            parameters={
                "settings": request.settings.model_dump(mode="json"),
                "summary": summary,
                "reference_name": reference_name,
                "query_name": query_name,
                "reference_start": ref_start,
                "reference_end": ref_end,
                "result": full_result,
                "result_digest_sha256": hashlib.sha256(
                    json.dumps(result, sort_keys=True, separators=(",", ":"), default=str).encode("utf-8")
                ).hexdigest(),
            },
            provenance={"save_contract": "explicit", "lineage": "exact_molecular_revisions"},
            idempotency_key=request.idempotency_key,
            request_fingerprint=fingerprint,
        )
        await add_operation_edges(
            session,
            operation,
            input_revisions=[
                (reference, "reference", {"content_sha256": reference.content_sha256}),
                (query, "query", {"content_sha256": query.content_sha256}),
            ],
        )
        await session.commit()
        return _saved_alignment_response(operation)
    except SequenceAlignmentError as exc:
        await session.rollback()
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except IntegrityError as exc:
        await session.rollback()
        raise HTTPException(status_code=409, detail="saved alignment idempotency conflict") from exc


@router.get("/alignment/saved/{operation_id}", response_model=SavedAlignmentDetail)
async def get_saved_molecular_alignment(
    operation_id: str,
    session: AsyncSession = Depends(get_molbio_session),
) -> SavedAlignmentDetail:
    """Read back a persisted alignment operation, including full result when stored."""
    operation = await session.get(MolecularOperation, operation_id)
    if operation is None or operation.operation_kind != "alignment":
        raise HTTPException(status_code=404, detail="saved alignment not found")

    params = dict(operation.parameters or {})
    summary = params.get("summary")
    if not isinstance(summary, dict):
        raise HTTPException(status_code=500, detail="saved alignment summary is invalid")

    stored_result = params.get("result")
    has_full_result = isinstance(stored_result, dict)

    ref_seq_id = str(summary["reference_sequence_id"])
    ref_rev_id = str(summary["reference_revision_id"])
    qry_seq_id = str(summary["query_sequence_id"])
    qry_rev_id = str(summary["query_revision_id"])

    reference_name = str(
        params.get("reference_name")
        or summary.get("reference_name")
        or (stored_result.get("reference_name") if has_full_result else "")
        or ""
    ).strip()
    query_name = str(
        params.get("query_name")
        or summary.get("query_name")
        or (stored_result.get("query_name") if has_full_result else "")
        or ""
    ).strip()

    if not reference_name:
        ref_rev = await session.get(MolecularRevision, ref_rev_id)
        if ref_rev is not None and isinstance(ref_rev.snapshot, dict):
            reference_name = str(ref_rev.snapshot.get("name") or "").strip()
        if not reference_name:
            reference_name = ref_seq_id

    if not query_name:
        qry_rev = await session.get(MolecularRevision, qry_rev_id)
        if qry_rev is not None and isinstance(qry_rev.snapshot, dict):
            query_name = str(qry_rev.snapshot.get("name") or "").strip()
        if not query_name:
            query_name = qry_seq_id

    ref_start = params.get("reference_start", summary.get("reference_start"))
    ref_end = params.get("reference_end", summary.get("reference_end"))
    settings = params.get("settings") if isinstance(params.get("settings"), dict) else {}

    return SavedAlignmentDetail(
        operation_id=operation.id,
        operation_kind="alignment",
        title=str(summary["title"]),
        created_at=operation.created_at,
        reference_sequence_id=ref_seq_id,
        reference_revision_id=ref_rev_id,
        reference_name=reference_name,
        query_sequence_id=qry_seq_id,
        query_revision_id=qry_rev_id,
        query_name=query_name,
        reference_start=ref_start if isinstance(ref_start, int) else None,
        reference_end=ref_end if isinstance(ref_end, int) else None,
        settings=settings,
        score=float(summary["score"]),
        identity_pct=float(summary["identity_pct"]),
        variant_count=int(summary["variant_count"]),
        has_full_result=has_full_result,
        result=stored_result if has_full_result else None,
        reopen_href=f"/designer?section=experiments&molbio_operation_id={operation.id}",
    )


# ============================================================================
# Auto-Annotation using pLannotate
# ============================================================================


class AutoAnnotateRequest(BaseModel):
    """Request for automatic feature detection using pLannotate."""

    sequence: str = Field(..., description="DNA sequence to annotate")
    is_linear: bool = Field(
        False, description="Whether the sequence is linear (default: circular)"
    )
    detailed: bool = Field(
        False, description="Use detailed search mode (more hits, more false positives)"
    )
    min_identity: float = Field(
        50.0, description="Minimum percent identity threshold for features"
    )


class DetectedFeature(BaseModel):
    """A feature detected by pLannotate."""

    name: str
    type: str
    start: int
    end: int
    strand: int  # 1 or -1
    identity_pct: float
    match_length_pct: float
    is_fragment: bool
    database: str
    description: str


class AutoAnnotateResponse(BaseModel):
    """Response from auto-annotation."""

    features: List[DetectedFeature]
    message: str


def _resolve_plannotate_executable(configured: str | None = None) -> str | None:
    """Return an executable path/name when pLannotate tooling is available."""
    import os
    import shutil

    if not configured:
        return None
    if os.path.sep in configured:
        return configured if os.path.exists(configured) else None
    return shutil.which(configured) or None


def _build_plannotate_command(
    *,
    input_file: str,
    output_dir: str,
    is_linear: bool,
    detailed: bool,
) -> list[str]:
    """Build the pLannotate command for either micromamba or direct installs."""
    import os
    import shutil
    from pathlib import Path

    sensitive_yaml = os.getenv(
        "BMS_PLANNOTATE_SENSITIVE_YAML",
        str(Path.home() / ".plannotate_sensitive.yml"),
    )
    plannotate_bin = _resolve_plannotate_executable(os.getenv("BMS_PLANNOTATE_BIN"))
    micromamba_bin = _resolve_plannotate_executable(
        os.getenv("BMS_MICROMAMBA_BIN")
    ) or shutil.which("micromamba")
    micromamba_root_prefix = os.getenv("BMS_MICROMAMBA_ROOT_PREFIX")
    plannotate_env = os.getenv("BMS_PLANNOTATE_ENV", "plannotate")

    if micromamba_bin:
        cmd = [micromamba_bin, "run"]
        if micromamba_root_prefix:
            cmd.extend(["--root-prefix", micromamba_root_prefix])
        cmd.extend(["-n", plannotate_env, "plannotate"])
    else:
        plannotate_bin = plannotate_bin or shutil.which("plannotate")
        if not plannotate_bin:
            raise HTTPException(
                status_code=503,
                detail=(
                    "pLannotate is not available in this runtime: neither micromamba nor "
                    "plannotate is on PATH. Rebuild bms-api with pLannotate support, or set "
                    "BMS_MICROMAMBA_BIN/BMS_PLANNOTATE_BIN and BMS_PLANNOTATE_ENV."
                ),
            )
        cmd = [plannotate_bin]

    cmd.extend(
        [
            "batch",
            "-i",
            input_file,
            "-o",
            output_dir,
            "--csv",
        ]
    )
    if os.path.exists(sensitive_yaml):
        cmd.extend(["-y", sensitive_yaml])
    if is_linear:
        cmd.append("-l")
    if detailed:
        cmd.append("-d")
    return cmd


def _plannotate_error_means_no_features(stderr: str, stdout: str) -> bool:
    """pLannotate can exit non-zero on valid non-plasmid/no-hit inputs."""
    combined = f"{stderr}\n{stdout}"
    no_feature_markers = [
        "Cannot set a DataFrame without columns to the column feat loc",
        "no features",
        "no annotations",
    ]
    return any(marker.lower() in combined.lower() for marker in no_feature_markers)


@router.post("/auto-annotate", response_model=AutoAnnotateResponse)
async def auto_annotate(request: AutoAnnotateRequest):
    """
    Auto-detect plasmid features using pLannotate.

    Uses BLAST-based detection to identify common plasmid components like:
    - Origins of replication (ori, ColE1, etc.)
    - Antibiotic resistance genes (KanR, AmpR, CmR, etc.)
    - Promoters and terminators
    - Common tags and reporters

    Requires pLannotate to be available directly or through the configured micromamba env.
    """
    import subprocess
    import tempfile
    import csv
    import os

    # Validate sequence
    sequence = request.sequence.upper().replace(" ", "").replace("\n", "")
    if not sequence:
        raise HTTPException(status_code=400, detail="Empty sequence provided")

    if not all(c in "ATGCNRYSWKMBDHV" for c in sequence):
        raise HTTPException(status_code=400, detail="Invalid DNA sequence characters")

    # Create temporary files for input/output
    with tempfile.TemporaryDirectory() as tmpdir:
        input_file = os.path.join(tmpdir, "input.fasta")
        output_dir = tmpdir

        # Write input FASTA
        with open(input_file, "w") as f:
            f.write(">input_sequence\n")
            # Write sequence in 60-char lines
            for i in range(0, len(sequence), 60):
                f.write(sequence[i : i + 60] + "\n")

        # Build pLannotate command with optional sensitive search config.
        cmd = _build_plannotate_command(
            input_file=input_file,
            output_dir=output_dir,
            is_linear=request.is_linear,
            detailed=request.detailed,
        )

        # Run pLannotate
        try:
            result = await run_in_threadpool(
                subprocess.run,
                cmd,
                capture_output=True,
                text=True,
                timeout=120,  # 2 minute timeout
            )
        except subprocess.TimeoutExpired:
            raise HTTPException(status_code=504, detail="pLannotate timed out")
        except FileNotFoundError as e:
            raise HTTPException(
                status_code=503,
                detail=f"pLannotate runtime unavailable: {str(e)}",
            ) from e
        except Exception as e:
            raise HTTPException(
                status_code=500, detail=f"pLannotate execution failed: {str(e)}"
            )

        if result.returncode != 0:
            stderr = (result.stderr or "").strip()
            stdout = (result.stdout or "").strip()
            if _plannotate_error_means_no_features(stderr, stdout):
                return AutoAnnotateResponse(features=[], message="No features detected")
            detail = (
                stderr or stdout or f"pLannotate exited with status {result.returncode}"
            )
            raise HTTPException(status_code=500, detail=detail[:1000])

        # Find and parse CSV output
        csv_files = [f for f in os.listdir(output_dir) if f.endswith("_pLann.csv")]
        if not csv_files:
            # pLannotate ran but found no features
            return AutoAnnotateResponse(features=[], message="No features detected")

        csv_path = os.path.join(output_dir, csv_files[0])
        features = []

        try:
            with open(csv_path, "r") as f:
                reader = csv.DictReader(f)
                for row in reader:
                    identity = float(row.get("percent identity", 0))

                    # Skip features below identity threshold
                    if identity < request.min_identity:
                        continue

                    strand_str = row.get("strand", "+")
                    strand = 1 if strand_str == "1" or strand_str == "+" else -1

                    is_fragment = row.get("fragment", "False").lower() == "true"

                    features.append(
                        DetectedFeature(
                            name=row.get("Feature", "Unknown"),
                            type=row.get("Type", "misc_feature"),
                            start=int(row.get("start location", 0)),
                            end=int(row.get("end location", 0)),
                            strand=strand,
                            identity_pct=identity,
                            match_length_pct=float(row.get("percent match length", 0)),
                            is_fragment=is_fragment,
                            database=row.get("database", "unknown"),
                            description=row.get("Description", "")[
                                :500
                            ],  # Truncate long descriptions
                        )
                    )
        except Exception as e:
            raise HTTPException(
                status_code=500, detail=f"Failed to parse pLannotate output: {str(e)}"
            )

        # Sort by start position
        features.sort(key=lambda f: f.start)

        return AutoAnnotateResponse(
            features=features, message=f"Detected {len(features)} features"
        )


# ═══════════════════════════════════════════════════════════════════════════════
# PRIMER LIBRARY API
# ═══════════════════════════════════════════════════════════════════════════════

def normalize_primer_sequence(
    sequence: str, sequence_type: Optional[str] = None
) -> tuple[str, str]:
    resolved_type = normalize_sequence_type(
        sequence_type or infer_primer_sequence_type(sequence),
        sequence,
    )
    try:
        normalized = canonicalize_nucleotide_sequence(
            sequence,
            resolved_type,
            allow_empty=False,
        )
    except ValueError as error:
        raise HTTPException(status_code=400, detail=str(error)) from error
    return normalized, resolved_type


async def validate_primer_binding_geometry(
    session: AsyncSession,
    *,
    target_sequence_id: Optional[str],
    binding_start: Optional[int],
    binding_end: Optional[int],
    binding_strand: int,
) -> None:
    if binding_strand not in (-1, 1):
        raise HTTPException(status_code=400, detail="binding_strand must be -1 or 1")
    if target_sequence_id is None:
        if binding_start is not None or binding_end is not None:
            raise HTTPException(
                status_code=400,
                detail="Binding coordinates require target_sequence_id",
            )
        return
    if (binding_start is None) != (binding_end is None):
        raise HTTPException(
            status_code=400,
            detail="binding_start and binding_end must be provided together",
        )

    target = await session.get(NucleotideSequence, target_sequence_id)
    if target is None:
        raise HTTPException(status_code=400, detail="Target sequence not found")
    if binding_start is None or binding_end is None:
        return
    if not (0 <= binding_start < target.length and 0 <= binding_end <= target.length):
        raise HTTPException(
            status_code=400,
            detail=f"Binding coordinates must be within target length {target.length}",
        )
    if target.is_circular:
        if binding_start == binding_end:
            raise HTTPException(
                status_code=400, detail="Circular binding geometry cannot be empty"
            )
    elif binding_start >= binding_end:
        raise HTTPException(
            status_code=400,
            detail="Linear binding geometry requires binding_start < binding_end",
        )


def build_primer_response(primer: Primer) -> "PrimerResponse":
    return PrimerResponse(
        id=primer.id,
        name=primer.name,
        sequence=primer.sequence,
        sequence_type=primer.sequence_type
        or infer_primer_sequence_type(primer.sequence),
        length=primer.length,
        tm=primer.tm,
        gc_percent=primer.gc_percent,
        tm_algorithm=primer.tm_algorithm,
        tm_salt_correction=primer.tm_salt_correction,
        tm_settings=primer.tm_settings,
        primer_type=primer.primer_type,
        description=primer.description,
        target_sequence_id=primer.target_sequence_id,
        binding_start=primer.binding_start,
        binding_end=primer.binding_end,
        binding_strand=primer.binding_strand or 1,
        tags=primer.tags,
        is_favorite=primer.is_favorite,
        created_at=primer.created_at,
        updated_at=primer.updated_at,
    )


class PrimerCreate(BaseModel):
    """Request to create a new primer."""

    name: str
    sequence: str
    sequence_type: Optional[str] = None
    primer_type: str = "general"
    description: Optional[str] = None
    target_sequence_id: Optional[str] = None
    binding_start: Optional[int] = None
    binding_end: Optional[int] = None
    binding_strand: int = 1
    tags: Optional[List[str]] = None
    tm_settings: Optional[PrimerTmSettings] = None


class PrimerUpdate(BaseModel):
    """Request to update an existing primer."""

    name: Optional[str] = None
    sequence: Optional[str] = None
    sequence_type: Optional[str] = None
    primer_type: Optional[str] = None
    description: Optional[str] = None
    target_sequence_id: Optional[str] = None
    binding_start: Optional[int] = None
    binding_end: Optional[int] = None
    binding_strand: Optional[int] = None
    tags: Optional[List[str]] = None
    is_favorite: Optional[bool] = None
    tm_settings: Optional[PrimerTmSettings] = None


class PrimerResponse(BaseModel):
    """Primer library entry response."""

    id: str
    name: str
    sequence: str
    sequence_type: str
    length: int
    tm: Optional[float]
    gc_percent: Optional[float]
    tm_algorithm: Optional[str]
    tm_salt_correction: Optional[str]
    tm_settings: Optional[dict[str, Any]]
    primer_type: str
    description: Optional[str]
    target_sequence_id: Optional[str]
    binding_start: Optional[int]
    binding_end: Optional[int]
    binding_strand: int
    tags: Optional[List[str]]
    is_favorite: bool
    created_at: datetime
    updated_at: Optional[datetime]


class PrimerQcPosition(BaseModel):
    start: int
    end: int
    strand: int
    anneal_length: int
    overhang_length: int
    reverse_primer_binding: bool


class PrimerQcResultResponse(BaseModel):
    sequence: str
    sequence_type: str
    length: int
    gc_percent: float
    max_self_complement: Optional[int]
    three_prime_self_complement: Optional[int]
    max_hairpin_stem: Optional[int]
    hairpin_loop_size: Optional[int] = None
    binding_site_count: Optional[int] = None
    off_target_site_count: Optional[int] = None
    binding_positions: List[PrimerQcPosition] = Field(default_factory=list)
    warnings: List[str] = Field(default_factory=list)


class PrimerPairQcResultResponse(BaseModel):
    heterodimer_complement: Optional[int]
    three_prime_heterodimer: Optional[int]
    warnings: List[str] = Field(default_factory=list)


class PrimerQcEntry(BaseModel):
    model_config = ConfigDict(extra="forbid")
    id: Optional[str] = None
    name: Optional[str] = None
    sequence: str
    sequence_type: Optional[Literal["dna", "rna"]] = None

    intended_binding_start: Optional[int] = Field(default=None, ge=0)
    intended_binding_end: Optional[int] = Field(default=None, ge=0)
    intended_binding_strand: Optional[Literal[-1, 1]] = None

    @model_validator(mode="after")
    def complete_intended_site(self):
        fields = (self.intended_binding_start, self.intended_binding_end, self.intended_binding_strand)
        if any(value is not None for value in fields) and not all(value is not None for value in fields):
            raise ValueError("Intended binding start, end and strand must be supplied together")
        return self


class PrimerQcRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    schema_version: Literal["primer-qc-v1"] = "primer-qc-v1"
    profile: PrimerQcProfile = Field(default_factory=PrimerQcProfile)
    primers: List[PrimerQcEntry]
    template_sequence: Optional[str] = None
    template_sequence_type: Optional[Literal["dna", "rna"]] = None
    template_is_circular: bool = False
    include_pairwise: bool = True


class PrimerQcEntryResponse(BaseModel):
    id: Optional[str] = None
    name: Optional[str] = None
    qc: PrimerQcResultResponse


class PrimerQcBatchResponse(BaseModel):
    schema_version: Literal["primer-qc-result-v1"] = "primer-qc-result-v1"
    effective_request: PrimerQcRequest
    profile: PrimerQcProfile = Field(default_factory=PrimerQcProfile)
    primers: List[PrimerQcEntryResponse]
    pairwise: List[dict[str, Any]] = Field(default_factory=list)


@router.get("/primer-tm/options", response_model=PrimerTmOptionsResponse)
async def primer_tm_options():
    """Return supported Tm algorithms, salt corrections, and default settings."""
    return PrimerTmOptionsResponse(
        algorithms=[
            PrimerTmOption(
                id=option_id,
                label=definition["label"],
                description=definition["description"],
                sequence_types=definition["sequence_types"],
                polymer_pairing=definition.get("polymer_pairing"),
                **tm_algorithm_capabilities(option_id),
            )
            for option_id, definition in TM_ALGORITHM_DEFS.items()
        ],
        salt_corrections=[
            PrimerTmSaltCorrectionOption(
                id=option_id,
                label=definition["label"],
                description=definition["description"],
            )
            for option_id, definition in TM_SALT_CORRECTION_DEFS.items()
        ],
        defaults={
            sequence_type: PrimerTmSettings(**settings)
            for sequence_type, settings in DEFAULT_TM_SETTINGS_BY_SEQUENCE_TYPE.items()
        },
    )


@router.post("/primer-tm/calculate", response_model=List[PrimerTmResult])
async def calculate_primer_tm_batch(request: PrimerTmBatchRequest):
    return await run_in_threadpool(_calculate_primer_tm_batch, request)


def _calculate_primer_tm_batch(request: PrimerTmBatchRequest):
    """Calculate Tm for one or more primers using selectable thermodynamic models."""
    results: List[PrimerTmResult] = []
    for primer in request.primers:
        resolved_sequence_type = primer.sequence_type or infer_primer_sequence_type(
            primer.sequence
        )
        settings = request.settings or default_tm_settings_for_sequence_type(
            resolved_sequence_type
        )
        result = calculate_primer_tm_result(
            sequence=primer.sequence,
            sequence_type=resolved_sequence_type,
            settings=settings,
            complement_sequence=primer.complement_sequence,
            shift=primer.shift,
        )
        result.id = primer.id
        result.name = primer.name
        result.effective_input = result.effective_input.model_copy(update={"id": primer.id, "name": primer.name})
        results.append(result)
    return results


@router.post("/primer-qc", response_model=PrimerQcBatchResponse)
async def calculate_primer_qc(request: PrimerQcRequest):
    return await run_in_threadpool(_calculate_primer_qc, request)


def _calculate_primer_qc(request: PrimerQcRequest):
    """Calculate exact complementarity and template-binding QC metrics for primers or oligos."""
    template_sequence = None
    template_sequence_type = normalize_sequence_type(
        request.template_sequence_type, request.template_sequence or ""
    )
    if request.template_sequence:
        template_sequence = clean_inline_sequence(
            request.template_sequence, template_sequence_type
        )

    primer_results: List[PrimerQcEntryResponse] = []
    normalized_sequences: List[tuple[Optional[str], Optional[str], str, str]] = []
    for primer in request.primers:
        sequence_type = primer.sequence_type or infer_primer_sequence_type(
            primer.sequence
        )
        qc = _evaluate_primer_qc_canonical(
            clean_sequence(primer.sequence),
            sequence_type=sequence_type,  # type: ignore[arg-type]
            template_sequence=template_sequence,
            circular_template=request.template_is_circular,
            min_binding_anneal_length=PRIMER_QC_PROFILE.binding_core_bases,
            intended_binding=(primer.intended_binding_start, primer.intended_binding_end, primer.intended_binding_strand)
                if all(value is not None for value in (primer.intended_binding_start, primer.intended_binding_end, primer.intended_binding_strand)) else None,
        )
        primer_results.append(
            PrimerQcEntryResponse(
                id=primer.id,
                name=primer.name,
                qc=PrimerQcResultResponse(
                    sequence=qc.sequence,
                    sequence_type=qc.sequence_type,
                    length=qc.length,
                    gc_percent=qc.gc_percent,
                    max_self_complement=qc.max_self_complement,
                    three_prime_self_complement=qc.three_prime_self_complement,
                    max_hairpin_stem=qc.max_hairpin_stem,
                    hairpin_loop_size=qc.hairpin_loop_size,
                    binding_site_count=qc.binding_site_count,
                    off_target_site_count=qc.off_target_site_count,
                    binding_positions=[
                        PrimerQcPosition(**position)
                        for position in qc.binding_positions
                    ],
                    warnings=qc.warnings,
                ),
            )
        )
        normalized_sequences.append(
            (primer.id, primer.name, qc.sequence, qc.sequence_type)
        )

    pairwise: List[dict[str, Any]] = []
    if request.include_pairwise and len(normalized_sequences) >= 2:
        for index, left in enumerate(normalized_sequences[:-1]):
            for right in normalized_sequences[index + 1 :]:
                pair_qc = evaluate_primer_pair_qc(left[2], right[2])
                pairwise.append(
                    {
                        "left_id": left[0],
                        "left_name": left[1],
                        "right_id": right[0],
                        "right_name": right[1],
                        "heterodimer_complement": pair_qc.heterodimer_complement,
                        "three_prime_heterodimer": pair_qc.three_prime_heterodimer,
                        "warnings": pair_qc.warnings,
                    }
                )

    return PrimerQcBatchResponse(
        profile=request.profile,
        effective_request=request.model_copy(update={"template_sequence": template_sequence, "template_sequence_type": template_sequence_type, "primers": [entry.model_copy(update={"sequence": qc.qc.sequence, "sequence_type": qc.qc.sequence_type}) for entry, qc in zip(request.primers, primer_results)]}),
        primers=primer_results,
        pairwise=pairwise,
    )


@router.post("/primer-thermo", response_model=PrimerThermoResponse)
async def calculate_primer_thermo(request: PrimerThermoRequest):
    """Informational hairpin / self-dimer / pair-dimer delta-G (ViennaRNA, DNA parameters)."""
    try:
        return await run_in_threadpool(analyze_primer_thermo, request)
    except PrimerThermoError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc


@router.post("/primer-design", response_model=PrimerDesignResponse)
async def design_primers(
    request: PrimerDesignRequest,
    session: AsyncSession = Depends(get_molbio_session),
):
    """Design PCR primer pairs around a target region using the configured Tm model."""
    sequence_name = request.name
    if request.sequence_id:
        sequence = await resolve_sequence(request, session)
        request = request.model_copy(
            update={
                "sequence": sequence.sequence,
                "sequence_type": sequence.sequence_type,
                "is_circular": sequence.is_circular,
                "name": sequence.name,
            }
        )
        sequence_name = sequence.name

    return await run_in_threadpool(design_primer_pairs_for_request, request, sequence_name)


@router.get("/primers", response_model=List[PrimerResponse])
async def list_primers(
    search: Optional[str] = None,
    primer_type: Optional[str] = None,
    favorites_only: bool = False,
    target_sequence_id: Optional[str] = None,
    session: AsyncSession = Depends(get_molbio_session),
    limit: Optional[int] = None,
    offset: int = 0,
):
    """List all primers with optional filtering."""
    query = (
        select(Primer)
        .where(Primer.deleted_at.is_(None))
        .order_by(Primer.created_at.desc(), Primer.id)
    )

    if favorites_only:
        query = query.where(Primer.is_favorite.is_(True))
    if primer_type:
        query = query.where(Primer.primer_type == primer_type)
    if target_sequence_id:
        query = query.where(Primer.target_sequence_id == target_sequence_id)

    if search:
        # instr is literal (%, _ and backslash have no wildcard meaning).
        query = query.where(or_(*(
            func.instr(func.bms_unicode_lower(column), search.lower()) > 0
            for column in (Primer.name, Primer.sequence, Primer.description)
        )))
    if offset < 0 or (limit is not None and not 1 <= limit <= 500):
        raise HTTPException(status_code=422, detail="offset must be nonnegative and limit must be 1..500")
    if limit is not None:
        query = query.limit(limit)
    query = query.offset(offset)
    result = await session.execute(query)
    primers = result.scalars().all()

    return [build_primer_response(p) for p in primers]


@router.post("/primers", response_model=PrimerResponse)
async def create_primer(
    request: PrimerCreate, session: AsyncSession = Depends(get_molbio_session)
):
    """Create a new primer in the library."""
    await begin_immediate_molbio_write(session)
    # Validate and canonicalize sequence and placement before persistence.
    sequence, sequence_type = normalize_primer_sequence(
        request.sequence,
        request.sequence_type,
    )
    await validate_primer_binding_geometry(
        session,
        target_sequence_id=request.target_sequence_id,
        binding_start=request.binding_start,
        binding_end=request.binding_end,
        binding_strand=request.binding_strand,
    )
    tm_settings = request.tm_settings or default_tm_settings_for_sequence_type(
        sequence_type
    )
    tm_result = calculate_primer_tm_result(
        sequence, sequence_type=sequence_type, settings=tm_settings
    )

    primer = Primer(
        id=str(uuid.uuid4()),
        name=request.name,
        sequence=sequence,
        sequence_type=sequence_type,
        length=len(sequence),
        tm=tm_result.tm,
        gc_percent=tm_result.gc_percent,
        tm_algorithm=tm_result.algorithm,
        tm_salt_correction=tm_result.salt_correction,
        tm_settings=tm_settings.model_dump(),
        primer_type=request.primer_type,
        description=request.description,
        target_sequence_id=request.target_sequence_id,
        binding_start=request.binding_start,
        binding_end=request.binding_end,
        binding_strand=request.binding_strand,
        tags=request.tags,
        is_favorite=False,
        created_at=datetime.utcnow(),
    )

    session.add(primer)
    await record_primer_revision(
        session,
        primer,
        change_kind="create",
        provenance={"source": "api", "endpoint": "POST /api/molbio/primers"},
    )
    await session.commit()
    await session.refresh(primer)

    return build_primer_response(primer)


@router.get("/primers/{primer_id}", response_model=PrimerResponse)
async def get_primer(
    primer_id: str, session: AsyncSession = Depends(get_molbio_session)
):
    """Get a specific primer by ID."""
    result = await session.execute(
        select(Primer).where(Primer.id == primer_id, Primer.deleted_at.is_(None))
    )
    primer = result.scalar_one_or_none()

    if not primer:
        raise HTTPException(status_code=404, detail="Primer not found")

    return build_primer_response(primer)


@router.patch("/primers/{primer_id}", response_model=PrimerResponse)
async def update_primer(
    primer_id: str,
    request: PrimerUpdate,
    session: AsyncSession = Depends(get_molbio_session),
):
    """Update an existing primer with field-presence and geometry validation."""
    await begin_immediate_molbio_write(session)
    result = await session.execute(
        select(Primer).where(Primer.id == primer_id, Primer.deleted_at.is_(None))
    )
    primer = result.scalar_one_or_none()

    if not primer:
        raise HTTPException(status_code=404, detail="Primer not found")

    provided_fields = request.model_fields_set
    if "name" in provided_fields and request.name is None:
        raise HTTPException(status_code=400, detail="Primer name cannot be null")
    if "sequence" in provided_fields and request.sequence is None:
        raise HTTPException(status_code=400, detail="Primer sequence cannot be null")
    if "primer_type" in provided_fields and request.primer_type is None:
        raise HTTPException(status_code=400, detail="Primer type cannot be null")

    requested_sequence = (
        request.sequence if "sequence" in provided_fields else primer.sequence
    )
    requested_sequence_type = (
        request.sequence_type
        if "sequence_type" in provided_fields
        else primer.sequence_type
    )
    normalized_sequence, normalized_sequence_type = normalize_primer_sequence(
        requested_sequence or "",
        requested_sequence_type,
    )

    target_was_cleared = (
        "target_sequence_id" in provided_fields and request.target_sequence_id is None
    )
    next_target_sequence_id = (
        request.target_sequence_id
        if "target_sequence_id" in provided_fields
        else primer.target_sequence_id
    )
    next_binding_start = (
        request.binding_start
        if "binding_start" in provided_fields
        else None
        if target_was_cleared
        else primer.binding_start
    )
    next_binding_end = (
        request.binding_end
        if "binding_end" in provided_fields
        else None
        if target_was_cleared
        else primer.binding_end
    )
    next_binding_strand = (
        request.binding_strand
        if "binding_strand" in provided_fields and request.binding_strand is not None
        else primer.binding_strand or 1
    )
    await validate_primer_binding_geometry(
        session,
        target_sequence_id=next_target_sequence_id,
        binding_start=next_binding_start,
        binding_end=next_binding_end,
        binding_strand=next_binding_strand,
    )

    if "name" in provided_fields:
        primer.name = request.name
    if "primer_type" in provided_fields:
        primer.primer_type = request.primer_type
    if "description" in provided_fields:
        primer.description = request.description
    if "tags" in provided_fields:
        primer.tags = request.tags
    if "is_favorite" in provided_fields and request.is_favorite is not None:
        primer.is_favorite = request.is_favorite

    primer.target_sequence_id = next_target_sequence_id
    primer.binding_start = next_binding_start
    primer.binding_end = next_binding_end
    primer.binding_strand = next_binding_strand

    recalculate_tm = bool(
        {"sequence", "sequence_type", "tm_settings"}.intersection(provided_fields)
    )
    if recalculate_tm:
        tm_settings = (
            request.tm_settings
            if request.tm_settings is not None
            else default_tm_settings_for_sequence_type(normalized_sequence_type)
            if "tm_settings" in provided_fields
            else PrimerTmSettings(**primer.tm_settings)
            if primer.tm_settings
            else default_tm_settings_for_sequence_type(normalized_sequence_type)
        )
        tm_result = calculate_primer_tm_result(
            normalized_sequence,
            sequence_type=normalized_sequence_type,
            settings=tm_settings,
        )
        primer.sequence = normalized_sequence
        primer.sequence_type = normalized_sequence_type
        primer.length = len(normalized_sequence)
        primer.tm = tm_result.tm
        primer.gc_percent = tm_result.gc_percent
        primer.tm_algorithm = tm_result.algorithm
        primer.tm_salt_correction = tm_result.salt_correction
        primer.tm_settings = tm_settings.model_dump()

    primer.updated_at = datetime.utcnow()
    await record_primer_revision(
        session,
        primer,
        change_kind="update",
        provenance={"source": "api", "fields": sorted(provided_fields)},
    )
    await session.commit()
    await session.refresh(primer)

    return build_primer_response(primer)


@router.delete("/primers/{primer_id}")
async def delete_primer(
    primer_id: str, session: AsyncSession = Depends(get_molbio_session)
):
    """Soft-delete a primer while preserving its immutable revision history."""
    await begin_immediate_molbio_write(session)
    result = await session.execute(
        select(Primer).where(Primer.id == primer_id, Primer.deleted_at.is_(None))
    )
    primer = result.scalar_one_or_none()

    if not primer:
        raise HTTPException(status_code=404, detail="Primer not found")

    primer.deleted_at = datetime.utcnow()
    primer.updated_at = primer.deleted_at
    await record_primer_revision(
        session,
        primer,
        change_kind="delete",
        provenance={
            "source": "api",
            "endpoint": "DELETE /api/molbio/primers/{primer_id}",
        },
    )
    await session.commit()

    return {"message": f"Primer '{primer.name}' deleted"}


@router.post("/primers/{primer_id}/toggle-favorite", response_model=PrimerResponse)
async def toggle_primer_favorite(
    primer_id: str, session: AsyncSession = Depends(get_molbio_session)
):
    """Toggle favorite status for a primer."""
    await begin_immediate_molbio_write(session)
    result = await session.execute(
        select(Primer).where(Primer.id == primer_id, Primer.deleted_at.is_(None))
    )
    primer = result.scalar_one_or_none()

    if not primer:
        raise HTTPException(status_code=404, detail="Primer not found")

    primer.is_favorite = not primer.is_favorite
    primer.updated_at = datetime.utcnow()
    await record_primer_revision(
        session,
        primer,
        change_kind="favorite_toggle",
        provenance={"source": "api", "is_favorite": primer.is_favorite},
    )
    await session.commit()
    await session.refresh(primer)

    return build_primer_response(primer)
