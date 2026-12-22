"""Molecular biology NGS comparison panels, consensus extraction, workup, and receipts routes."""

from __future__ import annotations

from datetime import datetime
from pathlib import Path
from typing import Any, Dict, List, Literal, Optional
import json
import os
import uuid

from Bio.SeqUtils import gc_fraction
from fastapi import APIRouter, Depends, HTTPException, Header, Query, Request
from pydantic import BaseModel, ConfigDict, Field, StrictBool, model_validator
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from starlette.concurrency import run_in_threadpool

from database import Job, MolBioNgsReceipt, NgsComparisonPanelReceipt, get_session
from molbio_database import get_molbio_session
from molbio_models import MolecularDocument, MolecularRevision, NucleotideSequence
from routers.molbio_ops_shared import _resolve_owned_molecular_revision, ops_attr
from services.job_result_roots import resolve_persisted_job_result_root
from services.molbio_ngs_receipts import (
    _snapshot_sequence,
    consume_molbio_ngs_receipt,
    issue_molbio_ngs_receipt,
    serialize_molbio_ngs_receipt,
    validate_molbio_ngs_receipt,
)
from services.molbio_ngs_workup import project_ngs_workup, safe_comparison_panel_root
from services.molbio_ops import clean_sequence
from services.molbio_persistence import (
    add_operation_edges,
    begin_immediate_molbio_write,
    create_operation,
    current_molecular_revision,
    record_generated_sequence,
)
from services.ngs_comparison_panels import (
    issue_comparison_panel_receipt,
    list_approved_panels,
    seed_approved_panel,
)
from services.nucleotide_validation import canonicalize_nucleotide_sequence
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
    revision = await ops_attr("current_molecular_revision", current_molecular_revision)(molbio_session, sequence_id) if sequence else None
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
                ops_attr("_project_job_ngs_workup", _project_job_ngs_workup), job, revision, panel_receipt_authorized,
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
