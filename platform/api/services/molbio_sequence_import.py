"""Authoritative, bounded multi-record DNA import for the NGS handoff lane."""
from __future__ import annotations

import csv
import hashlib
import json
import uuid
from dataclasses import dataclass
from io import StringIO
from typing import Any, Literal, Mapping

from Bio import SeqIO
from Bio.SeqUtils import gc_fraction
from pydantic import AliasChoices, BaseModel, ConfigDict, Field, StrictInt, field_validator, model_validator
from sqlalchemy import func, select
from starlette.concurrency import run_in_threadpool
from sqlalchemy.ext.asyncio import AsyncSession

from molbio_models import (
    MolecularDocument,
    MolecularImportBatch,
    MolecularOperation,
    MolecularRevision,
    NucleotideSequence,
)
from services.molbio_persistence import (
    IdempotencyConflictError,
    add_operation_edges,
    begin_immediate_molbio_write,
    canonical_request_fingerprint,
    create_operation,
    record_sequence_revision,
)
from services.nucleotide_validation import canonicalize_nucleotide_sequence


MAX_IMPORT_SOURCE_CHARS = 10_000_000
MAX_IMPORT_SOURCE_BYTES = 10 * 1024 * 1024
MAX_IMPORT_REQUEST_BYTES = 12 * 1024 * 1024
MAX_IMPORT_RECORDS = 256
MAX_IMPORT_TOTAL_BASES = 10_000_000
MAX_IMPORT_RECORD_BASES = 2_000_000
MAX_IMPORT_FEATURES_PER_RECORD = 10_000
MAX_IMPORT_ERROR_MESSAGE = 500

# Python's default CSV field limit is smaller than a supported sequence. Source
# and record bounds below still apply before anything can be persisted.
csv.field_size_limit(max(csv.field_size_limit(), MAX_IMPORT_SOURCE_CHARS))

Topology = Literal["linear", "circular"]
ImportSourceFormat = Literal["fasta", "genbank", "csv", "raw_dna", "raw-dna"]


class ImportFeatureSegment(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, hide_input_in_errors=True)

    start: StrictInt = Field(ge=0)
    end: StrictInt = Field(ge=1)
    strand: StrictInt | None = Field(default=None, ge=-1, le=1)
    wraps_origin: bool = False

    @model_validator(mode="after")
    def require_forward_interval(self) -> "ImportFeatureSegment":
        if not self.wraps_origin and self.end <= self.start:
            raise ValueError("feature segment end must be greater than start")
        if self.wraps_origin and self.end > self.start:
            raise ValueError("origin-wrapping feature segment requires end <= start")
        return self


class ImportFeature(BaseModel):
    """The bounded feature subset accepted for explicit raw-DNA rows."""

    model_config = ConfigDict(extra="forbid", strict=True, hide_input_in_errors=True)

    id: str | None = Field(default=None, min_length=1, max_length=80)
    name: str = Field(min_length=1, max_length=255)
    type: str = Field(default="misc_feature", min_length=1, max_length=80)
    start: StrictInt | None = Field(default=None, ge=0)
    end: StrictInt | None = Field(default=None, ge=1)
    strand: StrictInt = Field(default=1, ge=-1, le=1)
    color: str | None = Field(default=None, max_length=64)
    description: str | None = Field(default=None, max_length=2_000)
    notes: dict[str, Any] | None = None
    qualifiers: dict[str, Any] | None = None
    provenance: dict[str, Any] | None = None
    segments: list[ImportFeatureSegment] | None = Field(
        default=None,
        max_length=1_024,
    )


class RawDnaRow(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, hide_input_in_errors=True)

    name: str = Field(min_length=1, max_length=255)
    sequence: str = Field(
        min_length=1,
        max_length=MAX_IMPORT_RECORD_BASES,
        validation_alias=AliasChoices("sequence", "dna"),
    )
    description: str | None = Field(default=None, max_length=2_000)
    accession: str | None = Field(default=None, max_length=100)
    organism: str | None = Field(default=None, max_length=255)
    topology: Topology | None = None
    features: list[ImportFeature] = Field(default_factory=list, max_length=MAX_IMPORT_FEATURES_PER_RECORD)


class TopologyOverride(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, hide_input_in_errors=True)

    record_ordinal: StrictInt = Field(ge=1, le=MAX_IMPORT_RECORDS)
    topology: Topology


class SequenceImportRequest(BaseModel):
    """Strict request for one server-parsed import source."""

    model_config = ConfigDict(extra="forbid", strict=True, hide_input_in_errors=True)

    source_format: ImportSourceFormat = Field(
        validation_alias=AliasChoices("source_format", "format"),
    )
    source_text: str | None = Field(
        default=None,
        max_length=MAX_IMPORT_SOURCE_CHARS,
        validation_alias=AliasChoices("source_text", "content", "text"),
    )
    raw_rows: list[RawDnaRow] | None = Field(
        default=None,
        max_length=MAX_IMPORT_RECORDS,
        validation_alias=AliasChoices("raw_rows", "rows", "records"),
    )
    topology_default: Topology
    topology_overrides: dict[int, Topology] | list[TopologyOverride] = Field(
        default_factory=dict,
        max_length=MAX_IMPORT_RECORDS,
    )
    idempotency_key: str | None = Field(default=None, min_length=1, max_length=255)
    origin_surface: Literal["molbio", "ngs"] = "molbio"
    source_provider: Literal["upload", "paste", "ncbi", "library"] | None = None
    source_id: str | None = Field(default=None, max_length=255)

    @field_validator("topology_overrides", mode="before")
    @classmethod
    def accept_json_object_keys(cls, value: Any) -> Any:
        return _int_ordinal_keys(value)

    @model_validator(mode="after")
    def require_one_source(self) -> "SequenceImportRequest":
        source_format = normalize_source_format(self.source_format)
        has_text = self.source_text is not None
        has_rows = self.raw_rows is not None
        if source_format in {"fasta", "genbank", "csv"} and (not has_text or has_rows):
            raise ValueError(f"{source_format} import requires source_text and forbids raw_rows")
        if source_format == "raw_dna" and (not has_rows or has_text):
            raise ValueError("raw_dna import requires raw_rows and forbids source_text")
        if has_rows and len(self.raw_rows or []) == 0:
            raise ValueError("import source must contain at least one raw-DNA row")
        if has_rows and sum(len(row.sequence.encode("utf-8")) for row in self.raw_rows or []) > MAX_IMPORT_TOTAL_BASES:
            raise ValueError("raw-DNA rows exceed the maximum total sequence length")
        if len(json.dumps(self.model_dump(mode="json"), separators=(",", ":"), ensure_ascii=True).encode("utf-8")) > MAX_IMPORT_REQUEST_BYTES:
            raise ValueError("sequence import request exceeds the maximum size")
        return self


# Keep the descriptive alias available to callers that use the domain name.
MolecularSequenceImportRequest = SequenceImportRequest


@dataclass
class _ParsedRecord:
    record_ordinal: int
    source_name: str
    name: str
    description: str | None
    sequence: str
    topology: str
    features: list[dict[str, Any]]
    accession: str | None = None
    organism: str | None = None
    source_topology: str | None = None
    topology_source: str = "default"


class SequenceImportInputError(ValueError):
    """A bounded source error suitable for a preview report."""

    def __init__(self, message: str, *, record_ordinal: int | None = None, code: str = "invalid_record") -> None:
        super().__init__(message)
        self.record_ordinal = record_ordinal
        self.code = code
        self.preview: dict[str, Any] | None = None


def normalize_source_format(source_format: str) -> str:
    normalized = str(source_format).strip().lower()
    if normalized == "raw-dna":
        return "raw_dna"
    if normalized not in {"fasta", "genbank", "csv", "raw_dna"}:
        raise ValueError("source_format must be fasta, genbank, csv, or raw_dna")
    return normalized


def _canonical_json(value: Any) -> str:
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=True)


def _request_payload(request: SequenceImportRequest) -> dict[str, Any]:
    payload = request.model_dump(mode="json", exclude={"idempotency_key"})
    payload["source_format"] = normalize_source_format(request.source_format)
    payload["topology_overrides"] = _normalized_topology_overrides(request.topology_overrides)
    return payload


def import_request_fingerprint(request: SequenceImportRequest) -> str:
    return canonical_request_fingerprint(_request_payload(request))


def _source_payload(request: SequenceImportRequest) -> dict[str, Any]:
    source_format = normalize_source_format(request.source_format)
    if source_format in {"fasta", "genbank", "csv"}:
        return {"source_format": source_format, "source_text": request.source_text or ""}
    return {
        "source_format": source_format,
        "raw_rows": [row.model_dump(mode="json", exclude_none=True) for row in request.raw_rows or []],
    }


def source_digest(request: SequenceImportRequest) -> str:
    source_format = normalize_source_format(request.source_format)
    if source_format in {"fasta", "genbank", "csv"}:
        return hashlib.sha256((request.source_text or "").encode("utf-8")).hexdigest()
    return hashlib.sha256(_canonical_json(_source_payload(request)).encode("utf-8")).hexdigest()


def _int_ordinal_keys(value: Any) -> Any:
    """JSON object keys are always strings: turn all-digit keys into ints, leave anything else to strict validation."""
    if not isinstance(value, dict):
        return value
    out: dict[Any, Any] = {}
    for key, topology in value.items():
        if isinstance(key, str) and key.isascii() and key.isdigit():
            key = int(key)
        if key in out and out[key] != topology:
            return value  # conflicting spellings of one ordinal: leave to existing validation
        out[key] = topology
    return out


def _normalized_topology_overrides(
    overrides: dict[int, Topology] | list[TopologyOverride],
) -> dict[str, str]:
    if isinstance(overrides, dict):
        items = overrides.items()
    else:
        items = ((item.record_ordinal, item.topology) for item in overrides)
    normalized: dict[int, str] = {}
    for raw_ordinal, topology in items:
        ordinal = int(raw_ordinal)
        if ordinal in normalized and normalized[ordinal] != topology:
            raise ValueError(f"topology override for record ordinal {ordinal} is duplicated")
        normalized[ordinal] = str(topology)
    # JSON object keys are strings. Normalize once so a direct service retry
    # and an HTTP retry return byte-for-byte equivalent result structures.
    return {str(ordinal): topology for ordinal, topology in sorted(normalized.items())}


def _bounded_message(error: BaseException) -> str:
    message = " ".join(str(error).split()) or type(error).__name__
    return message[:MAX_IMPORT_ERROR_MESSAGE]


def _error(
    message: str,
    *,
    record_ordinal: int | None = None,
    code: str = "invalid_record",
    field: str | None = None,
) -> dict[str, Any]:
    return {
        "record_ordinal": record_ordinal,
        "code": code,
        "field": field,
        "message": message[:MAX_IMPORT_ERROR_MESSAGE],
    }


def _canonicalize_feature(
    raw_feature: Mapping[str, Any],
    *,
    sequence_length: int,
    feature_id: str,
) -> dict[str, Any]:
    feature = dict(raw_feature)
    segments_value = feature.get("segments")
    if segments_value:
        segments: list[dict[str, Any]] = []
        for segment in segments_value:
            seg: dict[str, Any] = {"start": int(segment["start"]), "end": int(segment["end"])}
            if segment.get("wraps_origin"):
                seg["wraps_origin"] = True
            if segment.get("strand") is not None:
                part_strand = segment["strand"]
                if part_strand not in {-1, 0, 1}:
                    raise ValueError("feature segment strand must be -1, 0, or 1")
                seg["strand"] = -1 if part_strand == -1 else 1
            segments.append(seg)
    else:
        if feature.get("start") is None or feature.get("end") is None:
            raise ValueError("feature requires segments or start and end")
        seg = {"start": int(feature["start"]), "end": int(feature["end"])}
        if feature.get("wraps_origin"):
            seg["wraps_origin"] = True
        segments = [seg]

    for segment in segments:
        if segment.get("wraps_origin"):
            if (
                segment["start"] < 0
                or segment["start"] >= sequence_length
                or segment["end"] <= 0
                or segment["end"] > segment["start"]
                or segment["end"] > sequence_length
            ):
                raise ValueError(
                    f"origin-wrapping feature segment {segment['start']}-{segment['end']} exceeds sequence bounds"
                )
        elif (
            segment["start"] < 0
            or segment["end"] <= segment["start"]
            or segment["end"] > sequence_length
        ):
            raise ValueError(
                f"feature segment {segment['start']}-{segment['end']} exceeds sequence bounds"
            )

    strand = feature.get("strand", 1)
    if strand not in {-1, 0, 1, None}:
        raise ValueError("feature strand must be -1, 0, 1, or null")
    normalized_strand = -1 if strand == -1 else 1
    has_wraps_origin = bool(feature.get("wraps_origin")) or any(
        segment.get("wraps_origin") for segment in segments
    )
    if len(segments) == 1 and segments[0].get("wraps_origin"):
        feat_start = segments[0]["start"]
        feat_end = segments[0]["end"]
    elif (
        has_wraps_origin
        and feature.get("start") is not None
        and feature.get("end") is not None
        and 0 <= int(feature["start"]) < sequence_length
        and 0 < int(feature["end"]) <= int(feature["start"])
    ):
        feat_start = int(feature["start"])
        feat_end = int(feature["end"])
    else:
        feat_start = min(segment["start"] for segment in segments)
        feat_end = max(segment["end"] for segment in segments)
    result: dict[str, Any] = {
        "id": str(feature.get("id") or feature_id),
        "name": str(feature.get("name") or feature.get("type") or "misc_feature"),
        "type": str(feature.get("type") or "misc_feature"),
        "start": feat_start,
        "end": feat_end,
        "strand": normalized_strand,
        "segments": segments,
    }
    if has_wraps_origin:
        result["wraps_origin"] = True
    if strand in {0, None}:
        result["strand_original"] = strand
    for field in ("color", "description", "notes", "qualifiers", "provenance", "location"):
        if field in feature and feature[field] is not None:
            result[field] = feature[field]
    return result


def _features_from_seqrecord(
    record: Any,
    *,
    ordinal: int,
    sequence_length: int,
    is_circular: bool = False,
) -> list[dict[str, Any]]:
    features: list[dict[str, Any]] = []
    for index, source_feature in enumerate(getattr(record, "features", []) or [], start=1):
        if index > MAX_IMPORT_FEATURES_PER_RECORD:
            raise SequenceImportInputError(
                "record exceeds the maximum feature count",
                record_ordinal=ordinal, code="too_many_features",
            )
        location = getattr(source_feature, "location", None)
        if location is None:
            raise SequenceImportInputError(
                "GenBank feature has no supported location",
                record_ordinal=ordinal,
                code="unsupported_feature",
            )
        parts = list(getattr(location, "parts", None) or [location])
        try:
            raw_parts = [
                (int(part.start), int(part.end), getattr(part, "strand", None))
                for part in parts
            ]
        except (TypeError, ValueError, AttributeError) as exc:
            raise SequenceImportInputError(
                "GenBank feature location was not an integer interval",
                record_ordinal=ordinal,
                code="unsupported_feature",
            ) from exc
        distinct_strands = {s for _, _, s in raw_parts if s in (-1, 1)}
        mixed_strands = len(distinct_strands) > 1
        loc_strand = getattr(location, "strand", None)
        segments: list[dict[str, Any]] = []
        wraps_origin = False
        wrap_start: int | None = None
        wrap_end: int | None = None
        if is_circular and len(raw_parts) == 2 and not mixed_strands:
            (p0_start, p0_end, _), (p1_start, p1_end, _) = raw_parts
            if loc_strand != -1 and p0_end == sequence_length and p1_start == 0 and p1_end <= p0_start:
                wraps_origin = True
                wrap_start, wrap_end = p0_start, p1_end
            elif loc_strand == -1 and p0_start == 0 and p1_end == sequence_length and p0_end <= p1_start:
                wraps_origin = True
                wrap_start, wrap_end = p1_start, p0_end
        for p_start, p_end, p_strand in raw_parts:
            seg: dict[str, Any] = {"start": p_start, "end": p_end}
            if mixed_strands and p_strand in (-1, 1):
                seg["strand"] = int(p_strand)
            segments.append(seg)
        qualifiers = {
            str(key): [str(value) for value in values]
            if isinstance(values, (list, tuple))
            else [str(values)]
            for key, values in (getattr(source_feature, "qualifiers", {}) or {}).items()
        }
        label_values = qualifiers.get("label") or qualifiers.get("gene") or qualifiers.get("locus_tag")
        label = label_values[0] if label_values else str(getattr(source_feature, "type", "misc_feature"))
        try:
            canonical_feature = _canonicalize_feature(
                {
                    "id": f"record-{ordinal}-feature-{index}",
                    "name": label,
                    "type": str(getattr(source_feature, "type", "misc_feature")),
                    "strand": loc_strand,
                    "segments": segments,
                    **({"start": wrap_start, "end": wrap_end, "wraps_origin": True} if wraps_origin else {}),
                    "qualifiers": qualifiers,
                    "location": str(location),
                },
                sequence_length=sequence_length,
                feature_id=f"record-{ordinal}-feature-{index}",
            )
        except ValueError as exc:
            raise SequenceImportInputError(
                _bounded_message(exc),
                record_ordinal=ordinal,
                code="invalid_feature",
            ) from exc
        features.append(canonical_feature)
    return features


def _declared_genbank_topology(annotations: Any) -> str | None:
    declared = str(annotations.get("topology") or "").strip().lower()
    return declared if declared in ("circular", "linear") else None


def _seqrecord_to_parsed(record: Any, *, ordinal: int) -> _ParsedRecord:
    try:
        sequence = canonicalize_nucleotide_sequence(str(record.seq), "dna", allow_empty=False)
    except ValueError as exc:
        raise SequenceImportInputError(
            _bounded_message(exc),
            record_ordinal=ordinal,
            code="invalid_sequence",
        ) from exc
    if len(sequence) > MAX_IMPORT_RECORD_BASES:
        raise SequenceImportInputError(
            "record exceeds the maximum sequence length",
            record_ordinal=ordinal,
            code="record_too_large",
        )
    source_name = str(getattr(record, "id", "") or getattr(record, "name", "") or "").strip()
    if not source_name or source_name.startswith("<unknown"):
        source_name = f"record-{ordinal}"
    if len(source_name) > 255:
        raise SequenceImportInputError(
            "record name exceeds the maximum length",
            record_ordinal=ordinal,
            code="metadata_too_large",
        )
    description = str(getattr(record, "description", "") or "").strip() or None
    if description and description.startswith("<unknown"):
        description = None
    if description and len(description) > 2_000:
        raise SequenceImportInputError(
            "record description exceeds the maximum length",
            record_ordinal=ordinal,
            code="metadata_too_large",
        )
    annotations = getattr(record, "annotations", {}) or {}
    accessions = annotations.get("accessions") or []
    accession = str(accessions[0]) if accessions else None
    organism = str(annotations.get("organism") or "") or None
    if accession and len(accession) > 100 or organism and len(organism) > 255:
        raise SequenceImportInputError(
            "record annotation metadata exceeds the maximum length",
            record_ordinal=ordinal,
            code="metadata_too_large",
        )
    declared_topology = _declared_genbank_topology(annotations)
    return _ParsedRecord(
        record_ordinal=ordinal,
        source_name=source_name,
        name=source_name,
        description=description,
        sequence=sequence,
        topology="linear",
        source_topology=declared_topology,
        features=_features_from_seqrecord(
            record,
            ordinal=ordinal,
            sequence_length=len(sequence),
            is_circular=declared_topology == "circular",
        ),
        accession=accession,
        organism=organism,
    )


def _parse_text_source(
    request: SequenceImportRequest,
    *,
    errors: list[dict[str, Any]],
) -> list[_ParsedRecord]:
    source_format = normalize_source_format(request.source_format)
    source_text = request.source_text or ""
    if len(source_text.encode("utf-8")) > MAX_IMPORT_SOURCE_BYTES:
        errors.append(_error("source exceeds the maximum UTF-8 size", code="source_too_large"))
        return []
    parsed: list[_ParsedRecord] = []
    ordinal = 0
    total_bases = 0
    try:
        records = SeqIO.parse(StringIO(source_text), "fasta" if source_format == "fasta" else "genbank")
        for ordinal, record in enumerate(records, start=1):
            if ordinal > MAX_IMPORT_RECORDS:
                errors.append(_error("source exceeds the maximum record count", code="too_many_records"))
                break
            try:
                item = _seqrecord_to_parsed(record, ordinal=ordinal)
                total_bases += len(item.sequence)
                if total_bases > MAX_IMPORT_TOTAL_BASES:
                    errors.append(_error("import exceeds the maximum total sequence length", code="batch_too_large"))
                    break
                parsed.append(item)
            except SequenceImportInputError as exc:
                errors.append(
                    _error(
                        _bounded_message(exc),
                        record_ordinal=exc.record_ordinal or ordinal,
                        code=exc.code,
                    )
                )
    except Exception as exc:  # Biopython parser errors are source-bound, not server errors.
        errors.append(
            _error(
                "source parser rejected the input: " + _bounded_message(exc),
                record_ordinal=ordinal + 1 if ordinal else None,
                code="parse_error",
            )
        )
    if not parsed and not errors:
        errors.append(_error("source contains no records", code="empty_source"))
    return parsed


def _parse_csv_source(
    request: SequenceImportRequest,
    *,
    errors: list[dict[str, Any]],
) -> list[_ParsedRecord]:
    source_text = request.source_text or ""
    if len(source_text.encode("utf-8")) > MAX_IMPORT_SOURCE_BYTES:
        errors.append(_error("source exceeds the maximum UTF-8 size", code="source_too_large"))
        return []
    aliases = {
        "name": "name", "plasmid": "name", "plasmid_name": "name", "sequence_name": "name", "id": "name",
        "sequence": "sequence", "dna": "sequence", "dna_sequence": "sequence", "nucleotide_sequence": "sequence", "bases": "sequence",
        "topology": "topology", "description": "description", "accession": "accession", "organism": "organism",
    }
    parsed: list[_ParsedRecord] = []
    reader = csv.reader(StringIO(source_text.lstrip("\ufeff"), newline=""), strict=True)
    ordinal = 0
    total_bases = 0
    try:
        header = next((row for row in reader if any(value.strip() for value in row)), [])
        columns: dict[str, int] = {}
        for index, label in enumerate(header):
            key = aliases.get("_".join(label.strip().lower().replace("-", " ").replace("_", " ").split()))
            if key in columns:
                errors.append(_error(f"CSV has more than one {key} column. Keep one column for each field.", code="csv_header"))
                return []
            if key:
                columns[key] = index
        if not {"name", "sequence"}.issubset(columns):
            errors.append(_error("CSV needs a header row with name and sequence columns (for example: name,sequence,topology).", code="csv_header"))
            return []
        for values in reader:
            if not any(value.strip() for value in values):
                continue
            ordinal += 1
            if ordinal > MAX_IMPORT_RECORDS:
                errors.append(_error("source exceeds the maximum record count", code="too_many_records"))
                break
            try:
                if len(values) != len(header):
                    raise ValueError("column count does not match the header; quote fields containing commas or line breaks")
                fields = {key: values[index].strip() for key, index in columns.items()}
                for key in ("description", "accession", "organism", "topology"):
                    if not fields.get(key):
                        fields.pop(key, None)
                if "topology" in fields:
                    fields["topology"] = fields["topology"].lower()
                row = RawDnaRow.model_validate(fields)
                sequence = canonicalize_nucleotide_sequence(row.sequence, "dna", allow_empty=False)
                total_bases += len(sequence)
                if total_bases > MAX_IMPORT_TOTAL_BASES:
                    errors.append(_error("import exceeds the maximum total sequence length", code="batch_too_large"))
                    break
                parsed.append(_ParsedRecord(
                    record_ordinal=ordinal, source_name=row.name, name=row.name,
                    description=row.description, sequence=sequence,
                    topology=row.topology or request.topology_default, source_topology=row.topology,
                    features=[], accession=row.accession, organism=row.organism,
                ))
            except ValueError as exc:
                errors.append(_error(
                    f"CSV record {ordinal} (line {reader.line_num}): {_bounded_message(exc)}",
                    record_ordinal=ordinal, code="invalid_record",
                ))
    except csv.Error as exc:
        errors.append(_error(f"CSV line {reader.line_num}: {_bounded_message(exc)}", code="parse_error"))
    if not parsed and not errors:
        errors.append(_error("CSV contains no sequence rows", code="empty_source"))
    return parsed


def _parse_raw_source(
    request: SequenceImportRequest,
    *,
    errors: list[dict[str, Any]],
) -> list[_ParsedRecord]:
    parsed: list[_ParsedRecord] = []
    total_bases = 0
    for ordinal, row in enumerate(request.raw_rows or [], start=1):
        try:
            sequence = canonicalize_nucleotide_sequence(row.sequence, "dna", allow_empty=False)
            if len(sequence) > MAX_IMPORT_RECORD_BASES:
                raise SequenceImportInputError(
                    "record exceeds the maximum sequence length",
                    record_ordinal=ordinal,
                    code="record_too_large",
                )
            features = [
                _canonicalize_feature(
                    feature.model_dump(mode="json", exclude_none=True),
                    sequence_length=len(sequence),
                    feature_id=f"record-{ordinal}-feature-{index}",
                )
                for index, feature in enumerate(row.features, start=1)
            ]
            total_bases += len(sequence)
            parsed.append(
                _ParsedRecord(
                    record_ordinal=ordinal,
                    source_name=row.name,
                    name=row.name,
                    description=row.description,
                    sequence=sequence,
                    topology=row.topology or "linear",
                    features=features,
                    accession=row.accession,
                    organism=row.organism,
                )
            )
        except SequenceImportInputError as exc:
            errors.append(
                _error(
                    _bounded_message(exc),
                    record_ordinal=exc.record_ordinal or ordinal,
                    code=exc.code,
                )
            )
        except (TypeError, ValueError, KeyError) as exc:
            errors.append(
                _error(
                    _bounded_message(exc),
                    record_ordinal=ordinal,
                    code="invalid_record",
                )
            )
    if total_bases > MAX_IMPORT_TOTAL_BASES:
        errors.append(_error("import exceeds the maximum total sequence length", code="batch_too_large"))
    if not parsed and not errors:
        errors.append(_error("source contains no records", code="empty_source"))
    return parsed


def _apply_topology(
    request: SequenceImportRequest,
    records: list[_ParsedRecord],
    *,
    errors: list[dict[str, Any]],
) -> None:
    overrides = {
        int(ordinal): topology
        for ordinal, topology in _normalized_topology_overrides(request.topology_overrides).items()
    }
    ordinals = {record.record_ordinal for record in records}
    for ordinal in overrides:
        if ordinal not in ordinals and ordinal > len(request.raw_rows or []) and normalize_source_format(request.source_format) == "raw_dna":
            errors.append(
                _error(
                    f"topology override names unknown record ordinal {ordinal}",
                    record_ordinal=ordinal,
                    code="unknown_topology_override",
                    field="topology_overrides",
                )
            )
        elif ordinal not in ordinals and normalize_source_format(request.source_format) != "raw_dna":
            errors.append(
                _error(
                    f"topology override names unknown record ordinal {ordinal}",
                    record_ordinal=ordinal,
                    code="unknown_topology_override",
                    field="topology_overrides",
                )
            )
    raw_rows = request.raw_rows or []
    for record in records:
        mapped = overrides.get(record.record_ordinal)
        row_topology = (
            raw_rows[record.record_ordinal - 1].topology
            if normalize_source_format(request.source_format) == "raw_dna"
            and record.record_ordinal - 1 < len(raw_rows)
            else None
        )
        if mapped and row_topology and mapped != row_topology:
            errors.append(
                _error(
                    "row topology conflicts with topology_overrides",
                    record_ordinal=record.record_ordinal,
                    code="conflicting_topology",
                    field="topology",
                )
            )
        record.topology = mapped or row_topology or record.source_topology or request.topology_default
        record.topology_source = (
            "override" if mapped else "file" if (row_topology or record.source_topology) else "default"
        )


def _record_report(record: _ParsedRecord) -> dict[str, Any]:
    canonical_digest = hashlib.sha256(record.sequence.encode("ascii")).hexdigest()
    return {
        "record_ordinal": record.record_ordinal,
        "source_name": record.source_name,
        "name": record.name,
        "description": record.description,
        "sequence": record.sequence,
        "sequence_type": "dna",
        "topology": record.topology,
        "topology_source": record.topology_source,
        "length": len(record.sequence),
        "canonical_digest": canonical_digest,
        "content_sha256": canonical_digest,
        "features": record.features,
        "accession": record.accession,
        "organism": record.organism,
    }


def build_sequence_import_preview(
    request: SequenceImportRequest, *, request_fingerprint: str | None = None,
) -> dict[str, Any]:
    """Parse and validate one request without opening or mutating a database."""

    source_format = normalize_source_format(request.source_format)
    errors: list[dict[str, Any]] = []
    records = (
        _parse_raw_source(request, errors=errors)
        if source_format == "raw_dna"
        else _parse_csv_source(request, errors=errors)
        if source_format == "csv"
        else _parse_text_source(request, errors=errors)
    )
    try:
        _apply_topology(request, records, errors=errors)
    except ValueError as exc:
        errors.append(_error(_bounded_message(exc), code="invalid_topology", field="topology_overrides"))

    reports = [_record_report(record) for record in records]
    first_by_digest: dict[str, int] = {}
    exact_duplicates: list[dict[str, Any]] = []
    for report in reports:
        digest = report["canonical_digest"]
        duplicate_of = first_by_digest.setdefault(digest, report["record_ordinal"])
        if duplicate_of != report["record_ordinal"]:
            report["exact_duplicate_of"] = duplicate_of
            exact_duplicates.append(
                {
                    "record_ordinal": report["record_ordinal"],
                    "duplicate_of": duplicate_of,
                    "canonical_digest": digest,
                }
            )
        else:
            report["exact_duplicate_of"] = None

    total_bases = sum(int(report["length"]) for report in reports)
    if total_bases > MAX_IMPORT_TOTAL_BASES and not any(error["code"] == "batch_too_large" for error in errors):
        errors.append(_error("import exceeds the maximum total sequence length", code="batch_too_large"))
    return {
        "schema": "bms.molbio.sequence-import-preview.v1",
        "valid": not errors and bool(reports),
        "source_format": source_format,
        "source_digest": source_digest(request),
        "request_fingerprint": request_fingerprint or import_request_fingerprint(request),
        "topology_default": request.topology_default,
        "topology_overrides": _normalized_topology_overrides(request.topology_overrides),
        "record_count": len(reports),
        "records": reports,
        "exact_duplicates": exact_duplicates,
        "errors": errors,
    }


def _gc_content(sequence: str) -> float:
    if not sequence:
        return 0.0
    return round(gc_fraction(sequence, ambiguous="weighted") * 100, 2)


def _require_idempotency_key(request: SequenceImportRequest, idempotency_key: str | None) -> str:
    body_key = request.idempotency_key
    if body_key and idempotency_key and body_key != idempotency_key:
        raise IdempotencyConflictError("body and Idempotency-Key values differ")
    key = (idempotency_key or body_key or "").strip()
    if not key or len(key) > 255:
        raise ValueError("sequence import commit requires a bounded idempotency key")
    return key


async def commit_sequence_import(
    session: AsyncSession,
    request: SequenceImportRequest,
    *,
    idempotency_key: str | None = None,
    created_by: str | None = None,
) -> dict[str, Any]:
    """Commit a valid import and leave the caller with a clean session on failure."""

    try:
        return await _commit_sequence_import_transaction(
            session,
            request,
            idempotency_key=idempotency_key,
            created_by=created_by,
        )
    except Exception:
        if session.in_transaction():
            await session.rollback()
        raise


async def _commit_sequence_import_transaction(
    session: AsyncSession,
    request: SequenceImportRequest,
    *,
    idempotency_key: str | None = None,
    created_by: str | None = None,
) -> dict[str, Any]:
    """Commit every valid imported record and revision in one MolBio transaction."""

    key = _require_idempotency_key(request, idempotency_key)
    fingerprint = import_request_fingerprint(request)

    # Replay before parsing, without reserving the SQLite writer. The claim is
    # checked again under BEGIN IMMEDIATE after request-local preparation.
    existing = (
        await session.execute(
            select(MolecularImportBatch).where(MolecularImportBatch.idempotency_key == key)
        )
    ).scalar_one_or_none()
    if existing is not None:
        if existing.request_fingerprint != fingerprint:
            await session.rollback()
            raise IdempotencyConflictError(
                "idempotency key is already bound to a different sequence import request"
            )
        await session.commit()
        return json.loads(_canonical_json(existing.result))

    existing_operation = (
        await session.execute(
            select(MolecularOperation).where(MolecularOperation.idempotency_key == key)
        )
    ).scalar_one_or_none()
    if existing_operation is not None:
        await session.rollback()
        raise IdempotencyConflictError(
            "idempotency key is already bound to another MolBio operation"
        )

    await session.rollback()
    preview = await run_in_threadpool(
        build_sequence_import_preview, request, request_fingerprint=fingerprint,
    )
    if not preview["valid"]:
        error = SequenceImportInputError(
            "sequence import preview is invalid; no records were written",
            code="invalid_batch",
        )
        error.preview = preview
        raise error

    await begin_immediate_molbio_write(session)
    existing = (await session.execute(
        select(MolecularImportBatch).where(MolecularImportBatch.idempotency_key == key)
    )).scalar_one_or_none()
    if existing is not None:
        if existing.request_fingerprint != fingerprint:
            raise IdempotencyConflictError("idempotency key is already bound to a different sequence import request")
        result = json.loads(_canonical_json(existing.result))
        await session.commit()
        return result

    if (await session.execute(select(MolecularOperation.id).where(
        MolecularOperation.idempotency_key == key,
    ))).scalar_one_or_none() is not None:
        raise IdempotencyConflictError("idempotency key is already bound to another MolBio operation")

    operation = await create_operation(
        session,
        operation_kind="sequence_import",
        implementation="server_authoritative_sequence_import",
        parameters={
            "source_format": preview["source_format"],
            "source_digest": preview["source_digest"],
            "record_count": preview["record_count"],
            "topology_default": preview["topology_default"],
            "topology_overrides": preview["topology_overrides"],
            "origin_surface": request.origin_surface,
            "source_provider": request.source_provider,
            "source_id": request.source_id,
        },
        provenance={
            "authority": "server_parser",
            "source_digest": preview["source_digest"],
            "request_fingerprint": fingerprint,
            "origin_surface": request.origin_surface,
            "source_provider": request.source_provider,
            "source_id": request.source_id,
        },
        idempotency_key=key,
        request_fingerprint=fingerprint,
        created_by=created_by,
    )

    def _normalize_optional_text(value: Any) -> str:
        return "" if value is None else str(value)

    def _reuse_key(
        *,
        content_sha256: str,
        name: str,
        is_circular: bool,
        features: list[dict[str, Any]] | None,
        description: Any = None,
        organism: Any = None,
        accession: Any = None,
    ) -> tuple[str, str, bool, str, str, str, str]:
        return (
            content_sha256,
            name,
            bool(is_circular),
            _canonical_json(features or []),
            _normalize_optional_text(description),
            _normalize_optional_text(organism),
            _normalize_optional_text(accession),
        )

    persisted_records: list[dict[str, Any]] = []
    output_edges: list[tuple[MolecularRevision, str, dict[str, Any]]] = []
    # Astra Finding 1A: only reuse a revision when it is the current head of an
    # existing sequence AND sequence + topology + normalized features + name +
    # display metadata (description, organism, accession) all match.
    head_matches = (
        await session.execute(
            select(MolecularRevision, NucleotideSequence)
            .join(
                MolecularDocument,
                (MolecularDocument.id == MolecularRevision.document_id)
                & (MolecularDocument.current_revision_id == MolecularRevision.id),
            )
            .join(
                NucleotideSequence,
                NucleotideSequence.id == MolecularDocument.id,
            )
            .where(
                MolecularRevision.content_sha256.in_(
                    {report["canonical_digest"] for report in preview["records"]}
                ),
                MolecularDocument.document_kind.in_(("dna", "rna", "inline_sequence_input")),
                MolecularRevision.snapshot["sequence_type"].as_string() == "dna",
            )
            .order_by(MolecularRevision.created_at.asc(), MolecularRevision.id.asc())
        )
    ).all()
    revisions_by_key: dict[tuple[str, str, bool, str, str, str, str], MolecularRevision] = {}
    for revision, seq_row in head_matches:
        snap = revision.snapshot
        if not isinstance(snap, dict):
            continue
        rkey = _reuse_key(
            content_sha256=revision.content_sha256,
            name=str(snap.get("name") or ""),
            is_circular=bool(snap.get("is_circular")),
            features=snap.get("features") if isinstance(snap.get("features"), list) else [],
            description=snap["description"] if "description" in snap else seq_row.description,
            organism=snap["organism"] if "organism" in snap else seq_row.organism,
            accession=snap["accession"] if "accession" in snap else seq_row.accession,
        )
        revisions_by_key.setdefault(rkey, revision)
    for report in preview["records"]:
        report_key = _reuse_key(
            content_sha256=report["canonical_digest"],
            name=report["name"],
            is_circular=report["topology"] == "circular",
            features=report["features"],
            description=report.get("description"),
            organism=report.get("organism"),
            accession=report.get("accession"),
        )
        existing_revision = revisions_by_key.get(report_key)
        if existing_revision is not None:
            snapshot = existing_revision.snapshot
            sequence_bytes = snapshot.get("sequence")
            if (not isinstance(sequence_bytes, str)
                or len(sequence_bytes) != existing_revision.content_length
                or hashlib.sha256(sequence_bytes.encode("utf-8")).hexdigest() != existing_revision.content_sha256):
                raise SequenceImportInputError(
                    "existing molecular revision content does not match its immutable identity",
                    code="invalid_existing_revision",
                )
            output_edges.append((
                existing_revision,
                "reused_imported_record",
                {
                    "record_ordinal": report["record_ordinal"],
                    "canonical_digest": report["canonical_digest"],
                    "origin_surface": request.origin_surface,
                    "source_provider": request.source_provider,
                    "source_id": request.source_id,
                },
            ))
            persisted_records.append({
                "record_ordinal": report["record_ordinal"],
                "source_name": report["source_name"],
                "name": snapshot["name"],
                "description": snapshot.get("description"),
                "sequence": sequence_bytes,
                "sequence_type": snapshot["sequence_type"],
                "accession": snapshot.get("accession"),
                "organism": snapshot.get("organism"),
                "sequence_id": existing_revision.document_id,
                "document_id": existing_revision.document_id,
                "revision_id": existing_revision.id,
                "revision_number": existing_revision.revision_number,
                "canonical_digest": existing_revision.content_sha256,
                "content_sha256": existing_revision.content_sha256,
                "topology": "circular" if snapshot["is_circular"] else "linear",
                "length": existing_revision.content_length,
                "features": snapshot.get("features") or [],
                "exact_duplicate_of": report["exact_duplicate_of"],
                "reused_existing_revision": True,
            })
            continue
        sequence = NucleotideSequence(
            id=str(uuid.uuid4()),
            name=report["name"],
            description=report["description"],
            sequence=report["sequence"],
            sequence_type="dna",
            molecule_strandedness="double",
            molecule_orientation="not_applicable",
            is_circular=report["topology"] == "circular",
            length=report["length"],
            features=report["features"],
            primers=[],
            analysis_tracks=[],
            organism=report["organism"],
            accession=report["accession"],
            source_file=None,
            operation="sequence_import",
            operation_params={"record_ordinal": report["record_ordinal"]},
            version=1,
            gc_content=_gc_content(report["sequence"]),
        )
        session.add(sequence)
        revision = await record_sequence_revision(
            session,
            sequence,
            change_kind="import",
            provenance={
                "authority": "server_parser",
                "source_format": preview["source_format"],
                "source_digest": preview["source_digest"],
                "request_fingerprint": fingerprint,
                "record_ordinal": report["record_ordinal"],
                "canonical_digest": report["canonical_digest"],
                "topology": report["topology"],
            },
            operation_id=operation.id,
            created_by=created_by,
        )
        revisions_by_key[report_key] = revision
        output_edges.append(
            (
                revision,
                "imported_record",
                {
                    "record_ordinal": report["record_ordinal"],
                    "canonical_digest": report["canonical_digest"],
                },
            )
        )
        persisted_records.append(
            {
                "record_ordinal": report["record_ordinal"],
                "source_name": report["source_name"],
                "name": report["name"],
                "description": report["description"],
                "sequence": report["sequence"],
                "sequence_type": "dna",
                "accession": report["accession"],
                "organism": report["organism"],
                "sequence_id": sequence.id,
                "document_id": sequence.id,
                "revision_id": revision.id,
                "revision_number": revision.revision_number,
                "canonical_digest": revision.content_sha256,
                "content_sha256": revision.content_sha256,
                "topology": report["topology"],
                "length": report["length"],
                "features": report["features"],
                "exact_duplicate_of": report["exact_duplicate_of"],
                "reused_existing_revision": False,
            }
        )

    await add_operation_edges(session, operation, output_revisions=output_edges)
    result = {
        "schema": "bms.molbio.sequence-import-commit.v1",
        "committed": True,
        "operation_id": operation.id,
        "batch_id": str(uuid.uuid4()),
        "idempotency_key": key,
        "request_fingerprint": fingerprint,
        "source_format": preview["source_format"],
        "source_digest": preview["source_digest"],
        "origin_surface": request.origin_surface,
        "source_provider": request.source_provider,
        "source_id": request.source_id,
        "topology_default": preview["topology_default"],
        "topology_overrides": preview["topology_overrides"],
        "record_count": len(persisted_records),
        "records": persisted_records,
        "exact_duplicates": preview["exact_duplicates"],
        "errors": [],
    }
    batch = MolecularImportBatch(
        id=result["batch_id"],
        operation_id=operation.id,
        idempotency_key=key,
        request_fingerprint=fingerprint,
        source_format=preview["source_format"],
        source_sha256=preview["source_digest"],
        result=result,
        created_by=created_by,
    )
    session.add(batch)
    await session.flush()
    await session.commit()
    return result
