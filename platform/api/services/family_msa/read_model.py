"""Pure projection of an already-authorized native alignment artifact.

The caller must obtain and verify all bytes through the owning Job or Project
receipt. This module does not resolve paths, authorize access or select an
ensemble member.
"""
import importlib.util
from pathlib import Path
from pydantic import BaseModel
from typing import Literal
import bms_alignment.similarity as _similarity_module
from bms_alignment.formats import coordinates
from bms_alignment.models import Row
from bms_alignment.observations import reverse_complement_residues
from bms_alignment.similarity import alignment_similarity

_FALLBACK_SIMILARITY_MODULE = None


def _get_reference_similarity():
    fn = getattr(_similarity_module, 'reference_similarity', None)
    if fn is not None:
        return fn
    global _FALLBACK_SIMILARITY_MODULE
    if _FALLBACK_SIMILARITY_MODULE is None:
        source = (
            Path(__file__).resolve().parents[4]
            / 'packages' / 'bms-alignment-core' / 'bms_alignment' / 'similarity.py'
        )
        if not source.is_file():
            raise RuntimeError('bms_alignment.similarity.reference_similarity is unavailable')
        spec = importlib.util.spec_from_file_location('_bms_alignment_similarity_source', source)
        if spec is None or spec.loader is None:
            raise RuntimeError('unable to load bms_alignment.similarity source module')
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        _FALLBACK_SIMILARITY_MODULE = module
    return _FALLBACK_SIMILARITY_MODULE.reference_similarity


class AlignmentRow(BaseModel):
    row_id: str
    label: str
    aligned: str
    source_member_id: str | None = None
    occurrence_id: str | None = None
    source_positions: list[int | None] | None = None
    source_orientation: Literal['forward', 'reverse_complement'] | None = None


class AlignmentDocument(BaseModel):
    result_id: str
    rows: list[AlignmentRow]
    similarity: dict
    molecule: Literal['protein', 'dna', 'rna'] | None = None


def _parse_aligned_rows(*, fasta: str, roster: list[dict],
                        row_map: dict[str, str] | None = None,
                        molecule: str | None = None, mafft_direction: str | None = None) -> tuple[dict[str, dict], list[tuple[str, str, bool]]]:
    known = {}
    for row in roster:
        ident, label = row.get('row_id'), row.get('header')
        if not isinstance(ident, str) or not ident or ident in known or not isinstance(label, str):
            raise ValueError('invalid roster identity')
        known[ident] = row
    if row_map is not None and (not isinstance(row_map, dict)
            or any(not isinstance(key, str) or not isinstance(value, str) for key, value in row_map.items())):
        raise ValueError('invalid alignment row map')
    reverse_enabled = molecule in ('dna', 'rna') and mafft_direction in ('adjustdirection', 'adjustdirectionaccurately')
    records: list[tuple[str, str]] = []
    header = None
    sequence: list[str] = []
    for line in fasta.splitlines():
        if line.startswith('>'):
            if header is not None:
                records.append((header, ''.join(sequence)))
            header, sequence = line[1:], []
        elif line.strip():
            if header is None:
                raise ValueError('sequence before FASTA header')
            sequence.append(''.join(line.split()))
    if header is not None:
        records.append((header, ''.join(sequence)))
    if not records:
        raise ValueError('empty alignment')
    parsed, seen = [], set()
    for native_id, aligned in records:
        ident = row_map.get(native_id) if row_map is not None else native_id
        reversed_row = False
        # MAFFT marks only direction-adjusted rows with _R_. Interpret the
        # marker solely when the verified request enabled that transformation;
        # a display label or a matching sequence never establishes identity.
        if reverse_enabled and native_id.startswith('_R_'):
            original_id = native_id[3:]
            reverse_ident = row_map.get(original_id) if row_map is not None else original_id
            if reverse_ident in known:
                if ident in known:
                    raise ValueError('alignment direction marker is ambiguous with a source row ID')
                ident, reversed_row = reverse_ident, True
        if not isinstance(ident, str) or ident not in known or ident in seen or not aligned:
            raise ValueError('alignment row identity is missing or ambiguous')
        seen.add(ident)
        parsed.append((ident, aligned, reversed_row))
    if len({len(aligned) for _, aligned, _ in parsed}) != 1:
        raise ValueError('alignment is not rectangular')
    return known, parsed


def alignment_document(*, result_id: str, fasta: str, roster: list[dict],
                       row_map: dict[str, str] | None = None,
                       molecule: str | None = None, mafft_direction: str | None = None) -> AlignmentDocument:
    """Project native row order without inferring identity from labels or sequence."""
    known, parsed = _parse_aligned_rows(fasta=fasta, roster=roster, row_map=row_map,
                                        molecule=molecule, mafft_direction=mafft_direction)
    rows = []
    for ident, aligned, reversed_row in parsed:
        source = known[ident]
        original = source.get('sequence')
        positions = source.get('source_positions')
        mapped = None
        orientation = None
        provenance = source.get('transformation_provenance')
        original_residues = ''.join(c for c in original if c not in '-.').upper() if isinstance(original, str) else None
        aligned_residues = ''.join(c for c in aligned if c not in '-.').upper()
        expected_residues = original_residues
        if reversed_row and original_residues is not None:
            expected_residues = reverse_complement_residues(original_residues, molecule)
        if expected_residues is not None and expected_residues == aligned_residues:
            orientation = 'reverse_complement' if reversed_row else 'forward'
        if (isinstance(original, str) and isinstance(positions, list)
                and len(positions) == len(original) and isinstance(provenance, str) and provenance.strip()
                and orientation is not None):
            # Do not allow malformed JSON or model coercion to invent positions.
            safe_positions = [p if type(p) is int and p >= 0 else None for p in positions]
            raw = Row.model_construct(row_id=ident, header=source['header'], sequence=original,
                                      source_positions=safe_positions, transformation_provenance=provenance)
            source_residue_positions = [p for c, p in zip(original, coordinates(raw)) if c not in '-.']
            residues = iter(source_residue_positions[::-1] if reversed_row else source_residue_positions)
            mapped = [None if c in '-.' else next(residues) for c in aligned]
        rows.append(AlignmentRow(row_id=ident, label=source['header'], aligned=aligned,
                                 source_member_id=source.get('source_member_id'), occurrence_id=source.get('occurrence_id'),
                                 source_positions=mapped, source_orientation=orientation))
    return AlignmentDocument(result_id=result_id, rows=rows, molecule=molecule,
                             similarity=alignment_similarity([(row.row_id, row.aligned) for row in rows]))


def alignment_reference_similarity(*, result_id: str, fasta: str, roster: list[dict],
                                   reference_row_id: str,
                                   row_map: dict[str, str] | None = None,
                                   molecule: str | None = None,
                                   mafft_direction: str | None = None) -> dict:
    """Compute linear 1-vs-(N-1) similarity against one verified alignment row."""
    _, parsed = _parse_aligned_rows(fasta=fasta, roster=roster, row_map=row_map,
                                    molecule=molecule, mafft_direction=mafft_direction)
    fn = _get_reference_similarity()
    stats = fn([(ident, aligned) for ident, aligned, _ in parsed], reference_row_id)
    return {'result_id': result_id, **stats}
