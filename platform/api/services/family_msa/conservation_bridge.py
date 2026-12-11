"""Read-only bridge projecting retained Family MSA conservation onto target sequences.

Supports both ``family_msa_job_result`` and ``family_msa_import`` receipts in
``experiments.db`` without mutating any retained alignment artifacts.
"""
from __future__ import annotations

import asyncio
import hashlib
import importlib.util
import json
import math
import re
from pathlib import Path, PurePosixPath
from typing import Any

import numpy as np
from Bio.Align import PairwiseAligner, substitution_matrices
from fastapi import HTTPException
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

import bms_alignment.formats as _formats_module
from bms_alignment.models import Row, SequenceSet
from experiment_models import ExperimentExternalEntityReceipt
from services.family_msa.read_model import AlignmentDocument, AlignmentRow, alignment_document
from services.family_msa.results import _load_alignment_inputs, project_result_data

_FALLBACK_FORMATS_MODULE = None
_GAP_CHARS = frozenset('-.')
_BLOSUM62 = substitution_matrices.load('BLOSUM62')
_BLOSUM62_ALPHABET = frozenset(_BLOSUM62.alphabet)
_BLOSUM62_POSITIVE = frozenset(ch for ch in _BLOSUM62.alphabet if _BLOSUM62[ch, ch] > 0)
_NUCLEIC_CANONICAL = frozenset('ACGTU')
_PROVENANCE_KV_RE = re.compile(
    r'\b(source_identity|design_id|entity_id|source_digest|structure_digest|content_digest|chain_id|chain)\s*[=:]\s*["\']?([^\s,;|"\']+)["\']?',
    re.IGNORECASE,
)
_FULL_SCAN_ROW_LIMIT = 200
_PRESCORE_TOP_K = 50


def _get_column_conservation():
    """Return ``bms_alignment.formats.column_conservation`` with source fallback.

    ``bms-alignment-core`` may be installed non-editably in ``.venv``; if the
    installed wheel predates ``column_conservation``, load it safely from the
    repository source tree without mutating ``sys.modules``.
    """
    fn = getattr(_formats_module, 'column_conservation', None)
    if fn is not None:
        return fn
    global _FALLBACK_FORMATS_MODULE
    if _FALLBACK_FORMATS_MODULE is None:
        source = (
            Path(__file__).resolve().parents[4]
            / 'packages' / 'bms-alignment-core' / 'bms_alignment' / 'formats.py'
        )
        if not source.is_file():
            raise RuntimeError('bms_alignment.formats.column_conservation is unavailable')
        spec = importlib.util.spec_from_file_location('bms_alignment._formats_source', source)
        if spec is None or spec.loader is None:
            raise RuntimeError('unable to load bms_alignment.formats source module')
        module = importlib.util.module_from_spec(spec)
        module.__package__ = 'bms_alignment'
        spec.loader.exec_module(module)
        _FALLBACK_FORMATS_MODULE = module
    return _FALLBACK_FORMATS_MODULE.column_conservation


def _select_alignment_entry(
    entries: list[dict[str, Any]],
    *,
    artifact_id: str | None = None,
) -> dict[str, Any]:
    alignment_entries = [entry for entry in entries if entry.get('role') == 'alignment']
    if not alignment_entries:
        raise HTTPException(404, detail='Alignment artifact not found in receipt')
    if artifact_id is not None:
        match = next((entry for entry in alignment_entries if entry.get('id') == artifact_id), None)
        if match is None:
            raise HTTPException(404, detail='Alignment artifact not found')
        return match
    for preferred_name in ('alignment.fasta', 'display.fasta'):
        for entry in alignment_entries:
            logical = str(entry.get('logical_path') or '')
            if PurePosixPath(logical).name == preferred_name:
                return entry
    non_ensemble = [
        entry for entry in alignment_entries
        if not PurePosixPath(str(entry.get('logical_path') or '')).name.startswith('ensemble.')
    ]
    return non_ensemble[0] if non_ensemble else alignment_entries[0]


def _derive_receipt_title(
    receipt: ExperimentExternalEntityReceipt,
    native_receipt: dict[str, Any],
    roster_rows: list[dict[str, Any]],
) -> str:
    ack: dict[str, Any] = {}
    try:
        from experiment_services import load_experiment_json
        parsed_ack = load_experiment_json(receipt.acknowledgement_json or '{}')
        if isinstance(parsed_ack, dict):
            ack = parsed_ack
    except (ValueError, TypeError):
        ack = {}
    meta = ack.get('metadata') if isinstance(ack.get('metadata'), dict) else {}
    requested = native_receipt.get('requested') if isinstance(native_receipt.get('requested'), dict) else {}
    imp = native_receipt.get('import') if isinstance(native_receipt.get('import'), dict) else {}
    for candidate in (
        native_receipt.get('title'),
        native_receipt.get('name'),
        requested.get('title'),
        requested.get('name'),
        imp.get('title'),
        imp.get('name'),
        meta.get('title'),
        meta.get('job_name'),
        ack.get('title'),
    ):
        if isinstance(candidate, str) and candidate.strip():
            return candidate.strip()
    labels = [
        str(row.get('header') or row.get('row_id') or '').strip()
        for row in roster_rows[:3]
        if str(row.get('header') or row.get('row_id') or '').strip()
    ]
    if labels:
        title = ' / '.join(label[:100] for label in labels)
        if len(roster_rows) > 3:
            title += f' / +{len(roster_rows) - 3} more'
        return title
    return receipt.id


async def _load_verified_msa(
    session: AsyncSession,
    project_id: str,
    receipt_id: str,
    *,
    artifact_id: str | None = None,
) -> tuple[
    ExperimentExternalEntityReceipt,
    AlignmentDocument,
    dict[str, Any],
    list[dict[str, Any]],
    str,
    str,
]:
    """Read a retained Family MSA receipt without mutating any artifact bytes."""
    receipt = await session.get(ExperimentExternalEntityReceipt, receipt_id)
    if (
        receipt is None
        or receipt.workspace_id != project_id
        or receipt.entity_kind not in ('family_msa_job_result', 'family_msa_import')
    ):
        raise HTTPException(404, detail='Result not found')

    entries, raw_read = await project_result_data(session, project_id, receipt_id)
    cache: dict[str, bytes] = {}

    async def read(ident: str) -> bytes:
        if ident not in cache:
            cache[ident] = await raw_read(ident)
        return cache[ident]

    selected = _select_alignment_entry(entries, artifact_id=artifact_id)
    receipt_entries = [entry for entry in entries if entry.get('role') == 'receipt']
    if len(receipt_entries) != 1:
        raise HTTPException(404, detail='Alignment receipt metadata not found')

    try:
        from services.family_msa.execution import _hydrate_blob_tree
        native_receipt = _hydrate_blob_tree(json.loads(await read(receipt_entries[0]['id'])))
        requested, roster_rows, fasta, row_map, direction = await _load_alignment_inputs(
            entries, read, selected['id']
        )
        raw_molecule = requested.get('roster', {}).get('molecule')
        molecule = str(raw_molecule or 'protein').strip().lower()
        doc_molecule = molecule if molecule in ('protein', 'dna', 'rna') else None
        doc = await asyncio.to_thread(
            alignment_document,
            result_id=selected['id'],
            fasta=fasta,
            roster=roster_rows,
            row_map=row_map,
            molecule=doc_molecule,
            mafft_direction=direction,
        )
    except HTTPException:
        raise
    except (ValueError, KeyError, TypeError, UnicodeError) as exc:
        raise HTTPException(409, detail='Alignment result unavailable or corrupt') from exc

    title = _derive_receipt_title(receipt, native_receipt, roster_rows)
    return receipt, doc, native_receipt, roster_rows, molecule, title


async def list_linkable_project_msas(
    session: AsyncSession,
    project_id: str,
) -> list[dict[str, Any]]:
    """List all linkable Family MSA job results and imports in a Project."""
    receipts = (
        await session.scalars(
            select(ExperimentExternalEntityReceipt)
            .where(
                ExperimentExternalEntityReceipt.workspace_id == project_id,
                ExperimentExternalEntityReceipt.entity_kind.in_(
                    ('family_msa_job_result', 'family_msa_import')
                ),
            )
            .order_by(
                ExperimentExternalEntityReceipt.created_at.desc(),
                ExperimentExternalEntityReceipt.id.asc(),
            )
        )
    ).all()

    items: list[dict[str, Any]] = []
    for row in receipts:
        try:
            receipt, doc, _native, _roster_rows, molecule, title = await _load_verified_msa(
                session, project_id, row.id
            )
        except HTTPException:
            # Skip managed-operation receipts without alignments or corrupt retained data.
            continue
        items.append({
            'receipt_id': receipt.id,
            'entity_kind': receipt.entity_kind,
            'title': title,
            'molecule': molecule,
            'sequence_count': len(doc.rows),
            'alignment_length': len(doc.rows[0].aligned) if doc.rows else 0,
            'created_at': receipt.created_at,
        })
    return items


def _extract_provenance_from_mapping(
    mapping: dict[str, Any],
    info: dict[str, str | None],
) -> None:
    def _set_if_missing(field: str, value: Any) -> None:
        if info[field] is None and isinstance(value, str) and value.strip():
            info[field] = value.strip()

    for key in ('source_identity', 'design_id', 'entity_id'):
        _set_if_missing('source_identity', mapping.get(key))
    for key in ('source_digest', 'structure_digest', 'content_digest'):
        _set_if_missing('source_digest', mapping.get(key))
    for key in ('chain', 'chain_id'):
        _set_if_missing('chain', mapping.get(key))
    nested_map = mapping.get('structure_residue_map')
    if isinstance(nested_map, dict):
        _set_if_missing('source_identity', nested_map.get('source_identity'))
        _set_if_missing('source_digest', nested_map.get('source_digest'))
        entries = nested_map.get('entries')
        if isinstance(entries, list) and entries and isinstance(entries[0], dict):
            _set_if_missing('chain', entries[0].get('chain_id'))


def _extract_row_provenance(row_dict: dict[str, Any]) -> dict[str, str | None]:
    """Parse structured source provenance from a roster row in ``receipt.json``."""
    info: dict[str, str | None] = {
        'source_identity': None,
        'source_digest': None,
        'chain': None,
    }
    raw_prov = row_dict.get('transformation_provenance')
    if isinstance(raw_prov, dict):
        _extract_provenance_from_mapping(raw_prov, info)
    elif isinstance(raw_prov, str) and raw_prov.strip():
        stripped = raw_prov.strip()
        parsed: Any = None
        if stripped.startswith('{') and stripped.endswith('}'):
            try:
                parsed = json.loads(stripped)
            except ValueError:
                parsed = None
        if isinstance(parsed, dict):
            _extract_provenance_from_mapping(parsed, info)
        else:
            for match in _PROVENANCE_KV_RE.finditer(stripped):
                key = match.group(1).lower()
                val = match.group(2).strip()
                if not val:
                    continue
                if key in ('source_identity', 'design_id', 'entity_id') and info['source_identity'] is None:
                    info['source_identity'] = val
                elif key in ('source_digest', 'structure_digest', 'content_digest') and info['source_digest'] is None:
                    info['source_digest'] = val
                elif key in ('chain', 'chain_id') and info['chain'] is None:
                    info['chain'] = val
    # Allow explicit row-level provenance fields without overwriting parsed values.
    _extract_provenance_from_mapping(row_dict, info)
    return info


def _build_semi_global_aligner(molecule: str) -> PairwiseAligner:
    """Create a semi-global aligner with zero terminal gap penalties."""
    aligner = PairwiseAligner(mode='global')
    if molecule in ('dna', 'rna', 'nucleic'):
        aligner.match_score = 2.0
        aligner.mismatch_score = -1.0
    else:
        aligner.substitution_matrix = _BLOSUM62
    aligner.open_internal_gap_score = -10.0
    aligner.extend_internal_gap_score = -0.5
    aligner.open_left_gap_score = 0.0
    aligner.extend_left_gap_score = 0.0
    aligner.open_right_gap_score = 0.0
    aligner.extend_right_gap_score = 0.0
    return aligner


def _sanitize_for_aligner(seq: str, molecule: str) -> str:
    upper = seq.upper()
    if molecule in ('dna', 'rna', 'nucleic'):
        return upper.replace('U', 'T')
    return ''.join(ch if ch in _BLOSUM62_ALPHABET else 'X' for ch in upper)


def _ungap_alignment_row(aligned: str) -> tuple[str, list[int]]:
    chars: list[str] = []
    col_indices: list[int] = []
    for col_idx, ch in enumerate(aligned):
        if ch not in _GAP_CHARS:
            chars.append(ch.upper())
            col_indices.append(col_idx)
    return ''.join(chars), col_indices


def _align_target_to_row(
    row_ungapped: str,
    target_ungapped: str,
    *,
    aligner: PairwiseAligner,
    molecule: str,
) -> tuple[dict[int, int], int, float, float]:
    """Align ``target_ungapped`` against ``row_ungapped`` semi-globally.

    Returns ``(target_idx_to_row_idx, identical_pairs, sequence_identity, score)``.
    ``sequence_identity`` uses ``min(len(row_ungapped), len(target_ungapped))``
    as denominator so domain-vs-full-length projections preserve true homology
    while short accidental terminal overlaps cannot inflate identity.
    """
    if not row_ungapped or not target_ungapped:
        return {}, 0, 0.0, 0.0

    row_u = row_ungapped.upper()
    target_u = target_ungapped.upper()
    denom = min(len(row_u), len(target_u))
    is_nucleic = molecule in ('dna', 'rna', 'nucleic')

    if row_u == target_u:
        mapping = {i: i for i in range(len(target_u))}
        if is_nucleic:
            score = float(2.0 * len(target_u))
        else:
            scored = _sanitize_for_aligner(target_u, molecule)
            score = float(sum(_BLOSUM62[ch, ch] for ch in scored))
        return mapping, len(target_u), 1.0, score

    can_fast_target = (
        all(ch in _NUCLEIC_CANONICAL for ch in target_u)
        if is_nucleic
        else all(ch in _BLOSUM62_POSITIVE for ch in target_u)
    )
    if can_fast_target and len(target_u) <= len(row_u):
        pos = row_u.find(target_u)
        if pos != -1:
            mapping = {i: pos + i for i in range(len(target_u))}
            score = float(2.0 * len(target_u)) if is_nucleic else float(sum(_BLOSUM62[ch, ch] for ch in target_u))
            return mapping, len(target_u), 1.0, score

    can_fast_row = (
        all(ch in _NUCLEIC_CANONICAL for ch in row_u)
        if is_nucleic
        else all(ch in _BLOSUM62_POSITIVE for ch in row_u)
    )
    if can_fast_row and len(row_u) < len(target_u):
        pos = target_u.find(row_u)
        if pos != -1:
            mapping = {pos + i: i for i in range(len(row_u))}
            score = float(2.0 * len(row_u)) if is_nucleic else float(sum(_BLOSUM62[ch, ch] for ch in row_u))
            return mapping, len(row_u), 1.0, score

    row_scored = _sanitize_for_aligner(row_u, molecule)
    target_scored = _sanitize_for_aligner(target_u, molecule)
    alignment = aligner.align(row_scored, target_scored)[0]
    row_blocks, target_blocks = alignment.aligned

    mapping: dict[int, int] = {}
    identical = 0
    for (r_start, r_end), (t_start, t_end) in zip(row_blocks, target_blocks):
        for r_i, t_i in zip(range(int(r_start), int(r_end)), range(int(t_start), int(t_end))):
            mapping[t_i] = r_i
            if row_u[r_i] == target_u[t_i]:
                identical += 1
    return mapping, identical, identical / denom, float(alignment.score)


def _normalize_target_positions(
    target_sequence: str | None,
    positions: list[dict[str, Any]] | None,
) -> tuple[list[dict[str, Any]], str, list[int]]:
    """Normalize caller target residues into ``(positions, ungapped_seq, ungapped_to_pos_idx)``."""
    normalized: list[dict[str, Any]] = []
    if positions is not None:
        if not isinstance(positions, list) or not positions:
            raise HTTPException(400, detail='positions must be a non-empty list')
        for item in positions:
            if not isinstance(item, dict):
                raise HTTPException(400, detail='Each position entry must be an object')
            pos = item.get('aligned_pos')
            res = item.get('residue')
            if type(pos) is not int or not isinstance(res, str):
                raise HTTPException(400, detail='Each position must specify integer aligned_pos and string residue')
            normalized.append({'aligned_pos': pos, 'residue': res.strip()})
    elif target_sequence is not None:
        cleaned = ''.join(target_sequence.split())
        if not cleaned:
            raise HTTPException(400, detail='target_sequence must not be empty')
        normalized = [
            {'aligned_pos': idx, 'residue': ch.upper()}
            for idx, ch in enumerate(cleaned, start=1)
        ]
    else:
        raise HTTPException(400, detail='Either target_sequence or positions must be provided')

    target_chars: list[str] = []
    target_ungapped_to_pos_idx: list[int] = []
    for pos_idx, item in enumerate(normalized):
        res = item['residue'].upper()
        if res and res not in _GAP_CHARS:
            target_chars.append(res[0])
            target_ungapped_to_pos_idx.append(pos_idx)
    target_ungapped = ''.join(target_chars)
    if not target_ungapped:
        raise HTTPException(400, detail='Target sequence contains no non-gap residues')
    return normalized, target_ungapped, target_ungapped_to_pos_idx


_PROTEIN_CANONICAL_SORTED = tuple(sorted('ACDEFGHIKLMNPQRSTVWY'))
_PROTEIN_ALPHABET_INDEX = {ch: idx for idx, ch in enumerate(_PROTEIN_CANONICAL_SORTED)}
_NUCLEIC_CANONICAL_SORTED = ('A', 'C', 'G', 'T')
_NUCLEIC_ALPHABET_INDEX = {ch: idx for idx, ch in enumerate(_NUCLEIC_CANONICAL_SORTED)}
_CONSERVED_FREQ_THRESHOLD = 0.70
_VARIABLE_FREQ_THRESHOLD = 0.50
_RATE_SHIFT_ENTROPY_DELTA = 0.35


def _canonical_alphabet_index(molecule: str) -> tuple[tuple[str, ...], dict[str, int], bool]:
    if str(molecule or 'protein').strip().lower() in ('dna', 'rna', 'nucleic'):
        return _NUCLEIC_CANONICAL_SORTED, _NUCLEIC_ALPHABET_INDEX, True
    return _PROTEIN_CANONICAL_SORTED, _PROTEIN_ALPHABET_INDEX, False


def _row_matches_sequence_ids(row: AlignmentRow, id_set: set[str]) -> bool:
    if not id_set:
        return False
    if row.row_id in id_set:
        return True
    label = (row.label or '').strip()
    if label in id_set:
        return True
    if label:
        first_token = label.split()[0]
        if first_token in id_set:
            return True
    if row.source_member_id and row.source_member_id in id_set:
        return True
    return False


def _compile_clade_patterns(patterns: list[str] | None) -> list[re.Pattern[str]]:
    compiled: list[re.Pattern[str]] = []
    if not patterns:
        return compiled
    for raw in patterns:
        if not isinstance(raw, str):
            continue
        pat = raw.strip()
        if not pat:
            continue
        try:
            compiled.append(re.compile(pat, re.IGNORECASE))
        except re.error:
            compiled.append(re.compile(re.escape(pat), re.IGNORECASE))
    return compiled


def _row_matches_patterns(row: AlignmentRow, compiled: list[re.Pattern[str]]) -> bool:
    if not compiled:
        return False
    haystacks = [row.label or '', row.row_id or '']
    if row.source_member_id:
        haystacks.append(row.source_member_id)
    return any(rx.search(text) is not None for rx in compiled for text in haystacks)


def _partition_clade_rows(
    rows: list[AlignmentRow],
    *,
    clade_a_patterns: list[str] | None = None,
    clade_b_patterns: list[str] | None = None,
    clade_a_sequence_ids: list[str] | None = None,
    clade_b_sequence_ids: list[str] | None = None,
) -> tuple[list[AlignmentRow], list[AlignmentRow], int]:
    """Partition alignment rows into disjoint Clade A and Clade B lists.

    Rows matching both clades are excluded from both and counted in
    ``ambiguous_count``. Rows are deduplicated by ``row_id``.
    """
    ids_a = {s.strip() for s in (clade_a_sequence_ids or []) if isinstance(s, str) and s.strip()}
    ids_b = {s.strip() for s in (clade_b_sequence_ids or []) if isinstance(s, str) and s.strip()}
    pats_a = _compile_clade_patterns(clade_a_patterns)
    pats_b = _compile_clade_patterns(clade_b_patterns)

    clade_a: list[AlignmentRow] = []
    clade_b: list[AlignmentRow] = []
    ambiguous_count = 0
    seen_row_ids: set[str] = set()

    for row in rows:
        if row.row_id in seen_row_ids:
            continue
        seen_row_ids.add(row.row_id)
        in_a = _row_matches_sequence_ids(row, ids_a) or _row_matches_patterns(row, pats_a)
        in_b = _row_matches_sequence_ids(row, ids_b) or _row_matches_patterns(row, pats_b)
        if in_a and in_b:
            ambiguous_count += 1
        elif in_a:
            clade_a.append(row)
        elif in_b:
            clade_b.append(row)
    return clade_a, clade_b, ambiguous_count


def _find_outgroup_row(
    rows: list[AlignmentRow],
    outgroup_sequence_id: str | None,
) -> AlignmentRow | None:
    if not outgroup_sequence_id or not outgroup_sequence_id.strip():
        return None
    target_ids = {outgroup_sequence_id.strip()}
    for row in rows:
        if _row_matches_sequence_ids(row, target_ids):
            return row
    return None


def _column_distribution(
    chars: list[str],
    *,
    alphabet_sorted: tuple[str, ...],
    alphabet_index: dict[str, int],
    fold_u_to_t: bool,
) -> tuple[np.ndarray, int, str | None, float, float | None]:
    """Return (prob_vec, canonical_count, consensus, consensus_freq, normalized_entropy)."""
    k = len(alphabet_sorted)
    counts = np.zeros(k, dtype=np.float64)
    for raw in chars:
        ch = raw.upper()
        if ch in _GAP_CHARS or not ch:
            continue
        if fold_u_to_t and ch == 'U':
            ch = 'T'
        idx = alphabet_index.get(ch)
        if idx is not None:
            counts[idx] += 1.0
    total = int(counts.sum())
    if total == 0:
        return counts, 0, None, 0.0, None
    probs = counts / float(total)
    best_idx = int(np.argmax(counts))
    consensus = alphabet_sorted[best_idx]
    consensus_freq = float(probs[best_idx])
    nz = probs[probs > 0.0]
    raw_entropy = float(-np.sum(nz * np.log2(nz)))
    norm_entropy = max(0.0, min(1.0, raw_entropy / math.log2(k)))
    return probs, total, consensus, consensus_freq, norm_entropy


def _jensen_shannon_divergence(p: np.ndarray, q: np.ndarray) -> float:
    """Compute base-2 Jensen-Shannon divergence in [0.0, 1.0]."""
    m = 0.5 * (p + q)
    mask_p = p > 0.0
    mask_q = q > 0.0
    kl_pm = float(np.sum(p[mask_p] * np.log2(p[mask_p] / m[mask_p]))) if np.any(mask_p) else 0.0
    kl_qm = float(np.sum(q[mask_q] * np.log2(q[mask_q] / m[mask_q]))) if np.any(mask_q) else 0.0
    jsd = 0.5 * (kl_pm + kl_qm)
    return max(0.0, min(1.0, jsd))


def _classify_divergence(
    freq_a: float,
    freq_b: float,
    cons_a: str | None,
    cons_b: str | None,
    ent_a: float | None,
    ent_b: float | None,
) -> str:
    if cons_a is None or cons_b is None or ent_a is None or ent_b is None:
        return 'variable'
    if freq_a >= _CONSERVED_FREQ_THRESHOLD and freq_b >= _CONSERVED_FREQ_THRESHOLD:
        return 'type_ii_switch' if cons_a != cons_b else 'conserved_shared'
    if (
        (freq_a >= _CONSERVED_FREQ_THRESHOLD and freq_b < _VARIABLE_FREQ_THRESHOLD)
        or (freq_b >= _CONSERVED_FREQ_THRESHOLD and freq_a < _VARIABLE_FREQ_THRESHOLD)
        or abs(ent_a - ent_b) >= _RATE_SHIFT_ENTROPY_DELTA
    ):
        return 'type_i_rate_shift'
    return 'variable'


def _classify_outgroup_polarity(
    outgroup_residue: str | None,
    cons_a: str | None,
    cons_b: str | None,
) -> str | None:
    if outgroup_residue is None or cons_a is None or cons_b is None:
        return None
    matches_a = outgroup_residue == cons_a
    matches_b = outgroup_residue == cons_b
    if matches_a and matches_b:
        return 'ancestral_retained'
    if matches_a and not matches_b:
        return 'derived_b'
    if matches_b and not matches_a:
        return 'derived_a'
    return 'divergent_both'


def compute_clade_contrast(
    rows: list[AlignmentRow],
    *,
    normalized_positions: list[dict[str, Any]],
    pos_idx_to_col: dict[int, int],
    molecule: str = 'protein',
    clade_a_label: str | None = None,
    clade_b_label: str | None = None,
    clade_a_patterns: list[str] | None = None,
    clade_b_patterns: list[str] | None = None,
    clade_a_sequence_ids: list[str] | None = None,
    clade_b_sequence_ids: list[str] | None = None,
    interface_residues: list[int] | None = None,
    outgroup_sequence_id: str | None = None,
) -> dict[str, Any]:
    """Compute clade-contrast JSD and Type I/II divergence across mapped MSA columns."""
    label_a = (clade_a_label or '').strip() or 'Clade A'
    label_b = (clade_b_label or '').strip() or 'Clade B'
    clade_a_rows, clade_b_rows, ambiguous_count = _partition_clade_rows(
        rows,
        clade_a_patterns=clade_a_patterns,
        clade_b_patterns=clade_b_patterns,
        clade_a_sequence_ids=clade_a_sequence_ids,
        clade_b_sequence_ids=clade_b_sequence_ids,
    )

    if len(clade_a_rows) < 2 or len(clade_b_rows) < 2:
        return {
            'clade_a_label': label_a,
            'clade_b_label': label_b,
            'clade_a_count': len(clade_a_rows),
            'clade_b_count': len(clade_b_rows),
            'ambiguous_count': ambiguous_count,
            'status': 'insufficient_sequences',
            'warning': (
                f'Clade contrast requires at least 2 sequences per clade '
                f'({label_a}: {len(clade_a_rows)}, {label_b}: {len(clade_b_rows)})'
            ),
            'sites': [],
            'molstar_jsd_values': {},
            'stats_toolkit_status': 'skipped',
            'stats_run_ref': None,
        }

    alphabet_sorted, alphabet_index, fold_u_to_t = _canonical_alphabet_index(molecule)
    interface_set = set(interface_residues or ())
    outgroup_row = _find_outgroup_row(rows, outgroup_sequence_id)

    sites: list[dict[str, Any]] = []
    molstar_jsd_values: dict[str, float] = {}

    for pos_idx, item in enumerate(normalized_positions):
        col_idx = pos_idx_to_col.get(pos_idx)
        if col_idx is None:
            continue
        ref_pos = int(item['aligned_pos'])
        chars_a = [r.aligned[col_idx] for r in clade_a_rows if col_idx < len(r.aligned)]
        chars_b = [r.aligned[col_idx] for r in clade_b_rows if col_idx < len(r.aligned)]

        p_a, n_a, cons_a, freq_a, ent_a = _column_distribution(
            chars_a,
            alphabet_sorted=alphabet_sorted,
            alphabet_index=alphabet_index,
            fold_u_to_t=fold_u_to_t,
        )
        p_b, n_b, cons_b, freq_b, ent_b = _column_distribution(
            chars_b,
            alphabet_sorted=alphabet_sorted,
            alphabet_index=alphabet_index,
            fold_u_to_t=fold_u_to_t,
        )

        jsd = _jensen_shannon_divergence(p_a, p_b) if (n_a > 0 and n_b > 0) else 0.0
        divergence_type = _classify_divergence(freq_a, freq_b, cons_a, cons_b, ent_a, ent_b)
        is_interface = ref_pos in interface_set

        outgroup_residue: str | None = None
        if outgroup_row is not None and col_idx < len(outgroup_row.aligned):
            og_raw = outgroup_row.aligned[col_idx].upper()
            if og_raw and og_raw not in _GAP_CHARS:
                if fold_u_to_t and og_raw == 'U':
                    og_raw = 'T'
                if og_raw in alphabet_index:
                    outgroup_residue = og_raw
        outgroup_polarity = _classify_outgroup_polarity(outgroup_residue, cons_a, cons_b)

        molstar_jsd_values[str(ref_pos)] = round(jsd, 6)
        sites.append({
            'rank': 0,
            'ref_pos': ref_pos,
            'column_index': col_idx + 1,
            'ref_residue': item['residue'],
            'jsd_score': jsd,
            'clade_a_entropy': ent_a,
            'clade_b_entropy': ent_b,
            'clade_a_consensus': cons_a,
            'clade_b_consensus': cons_b,
            'clade_a_consensus_freq': freq_a,
            'clade_b_consensus_freq': freq_b,
            'divergence_type': divergence_type,
            'is_interface': is_interface,
            'outgroup_residue': outgroup_residue,
            'outgroup_polarity': outgroup_polarity,
        })

    def _site_sort_key(site: dict[str, Any]) -> tuple[int, float, int, int]:
        is_sdp = site['divergence_type'] in ('type_ii_switch', 'type_i_rate_shift')
        if site['is_interface'] and is_sdp:
            tier = 3
        elif is_sdp:
            tier = 2
        elif site['is_interface']:
            tier = 1
        else:
            tier = 0
        type_ii_tiebreak = 1 if site['divergence_type'] == 'type_ii_switch' else 0
        return (-tier, -float(site['jsd_score']), -type_ii_tiebreak, int(site['ref_pos']))

    sites.sort(key=_site_sort_key)
    for rank_idx, site in enumerate(sites, start=1):
        site['rank'] = rank_idx

    return {
        'clade_a_label': label_a,
        'clade_b_label': label_b,
        'clade_a_count': len(clade_a_rows),
        'clade_b_count': len(clade_b_rows),
        'ambiguous_count': ambiguous_count,
        'status': 'ok',
        'warning': None,
        'sites': sites,
        'molstar_jsd_values': molstar_jsd_values,
        'stats_toolkit_status': 'not_requested',
        'stats_run_ref': None,
    }


def _persist_clade_contrast_to_stats_toolkit(
    *,
    project_id: str,
    receipt_id: str,
    clade_contrast: dict[str, Any],
) -> tuple[str, dict[str, Any] | None]:
    """Persist clade-contrast column distributions to Stats Toolkit gracefully."""
    sites = clade_contrast.get('sites') or []
    if not sites:
        return 'skipped', None
    columns: dict[str, list[float]] = {
        'jsd_score': [float(s['jsd_score']) for s in sites],
        'clade_a_entropy': [float(s['clade_a_entropy']) for s in sites if s.get('clade_a_entropy') is not None],
        'clade_b_entropy': [float(s['clade_b_entropy']) for s in sites if s.get('clade_b_entropy') is not None],
        'clade_a_consensus_freq': [float(s['clade_a_consensus_freq']) for s in sites],
        'clade_b_consensus_freq': [float(s['clade_b_consensus_freq']) for s in sites],
    }
    columns = {k: v for k, v in columns.items() if v}
    if not columns:
        return 'skipped', None

    sig_payload = json.dumps(
        {
            'project_id': project_id,
            'receipt_id': receipt_id,
            'clade_a_label': clade_contrast.get('clade_a_label'),
            'clade_b_label': clade_contrast.get('clade_b_label'),
            'clade_a_count': clade_contrast.get('clade_a_count'),
            'clade_b_count': clade_contrast.get('clade_b_count'),
            'n_sites': len(sites),
        },
        sort_keys=True,
    ).encode('utf-8')
    idem_key = f'bms-msa-sdp-{hashlib.sha256(sig_payload).hexdigest()[:24]}'

    try:
        from services.stats_toolkit_client import get_stats_toolkit_client

        client = get_stats_toolkit_client()
        workspace_id = client.resolve_workspace_id()
        run_ref, _outputs = client.run_tool(
            workspace_id,
            'descriptive.summary',
            {'columns': columns},
            idempotency_key=idem_key,
        )
        return 'persisted', run_ref
    except Exception:
        return 'unavailable', None


def _compute_projection_sync(
    *,
    receipt_id: str,
    entity_kind: str,
    title: str,
    doc: AlignmentDocument,
    roster_rows: list[dict[str, Any]],
    molecule: str,
    normalized_positions: list[dict[str, Any]],
    target_ungapped: str,
    target_ungapped_to_pos_idx: list[int],
    reference_row_id: str | None,
    design_id: str | None,
    structure_digest: str | None,
    chain: str | None,
    min_identity: float,
    clade_a_label: str | None = None,
    clade_b_label: str | None = None,
    clade_a_patterns: list[str] | None = None,
    clade_b_patterns: list[str] | None = None,
    clade_a_sequence_ids: list[str] | None = None,
    clade_b_sequence_ids: list[str] | None = None,
    interface_residues: list[int] | None = None,
    outgroup_sequence_id: str | None = None,
) -> dict[str, Any]:
    col_cons_fn = _get_column_conservation()
    roster_molecule = molecule if molecule in ('protein', 'dna', 'rna') else 'protein'
    aligned_roster = SequenceSet(
        molecule=roster_molecule,
        source_format='fasta',
        rows=[
            Row(row_id=row.row_id, header=row.label, sequence=row.aligned)
            for row in doc.rows
        ],
    )
    conservation_cols = col_cons_fn(aligned_roster, molecule=molecule)

    aligner = _build_semi_global_aligner(molecule)
    ungapped_cache: dict[str, tuple[str, list[int]]] = {
        row.row_id: _ungap_alignment_row(row.aligned) for row in doc.rows
    }

    matched_row: AlignmentRow | None = None
    match_method: str | None = None
    best_mapping: dict[int, int] = {}
    best_identity = 0.0

    # Priority 1: Explicit reference_row_id
    if reference_row_id is not None:
        matched_row = next((row for row in doc.rows if row.row_id == reference_row_id), None)
        if matched_row is None:
            raise HTTPException(404, detail=f"Reference row '{reference_row_id}' not found in alignment")
        row_ungapped, _ = ungapped_cache[matched_row.row_id]
        best_mapping, _ident, best_identity, _score = _align_target_to_row(
            row_ungapped, target_ungapped, aligner=aligner, molecule=molecule
        )
        match_method = 'explicit_row_id'

    # Priority 2: Exact transformation_provenance match from receipt.json
    if matched_row is None and (design_id is not None or structure_digest is not None):
        roster_by_id = {
            row['row_id']: row
            for row in roster_rows
            if isinstance(row, dict) and isinstance(row.get('row_id'), str)
        }
        prov_candidates: list[tuple[tuple[int, int, int, float, float, int], AlignmentRow, dict[int, int], float]] = []
        for idx, row in enumerate(doc.rows):
            source_row = roster_by_id.get(row.row_id)
            if not source_row:
                continue
            prov = _extract_row_provenance(source_row)
            if design_id is not None and prov['source_identity'] is not None and prov['source_identity'] != design_id:
                continue
            if structure_digest is not None and prov['source_digest'] is not None and prov['source_digest'] != structure_digest:
                continue
            if chain is not None and prov['chain'] is not None and prov['chain'] != chain:
                continue
            id_match = design_id is not None and prov['source_identity'] == design_id
            digest_match = structure_digest is not None and prov['source_digest'] == structure_digest
            if not (id_match or digest_match):
                continue
            chain_match = chain is not None and prov['chain'] == chain
            row_ungapped, _ = ungapped_cache[row.row_id]
            mapping, _ident, identity, score = _align_target_to_row(
                row_ungapped, target_ungapped, aligner=aligner, molecule=molecule
            )
            rank = (int(digest_match), int(id_match), int(chain_match), identity, score, -idx)
            prov_candidates.append((rank, row, mapping, identity))
        if prov_candidates:
            prov_candidates.sort(key=lambda item: item[0], reverse=True)
            _, matched_row, best_mapping, best_identity = prov_candidates[0]
            match_method = 'transformation_provenance'

    # Priority 3: Best-identity semi-global alignment across ungapped MSA rows
    if matched_row is None:
        non_empty_rows = [
            (idx, row, ungapped_cache[row.row_id][0])
            for idx, row in enumerate(doc.rows)
            if ungapped_cache[row.row_id][0]
        ]
        if not non_empty_rows:
            raise HTTPException(422, detail='Alignment contains no non-gap sequences to project')

        candidates_to_align = non_empty_rows
        if len(non_empty_rows) > _FULL_SCAN_ROW_LIMIT:
            target_scored = _sanitize_for_aligner(target_ungapped, molecule)
            scored_rows = []
            for idx, row, row_ungapped in non_empty_rows:
                if row_ungapped == target_ungapped or target_ungapped in row_ungapped:
                    prescore = float('inf')
                else:
                    prescore = float(aligner.score(_sanitize_for_aligner(row_ungapped, molecule), target_scored))
                scored_rows.append((prescore, -idx, idx, row, row_ungapped))
            scored_rows.sort(reverse=True)
            candidates_to_align = [(idx, row, row_ungapped) for _, _, idx, row, row_ungapped in scored_rows[:_PRESCORE_TOP_K]]

        best_rank: tuple[float, float, int, int] | None = None
        best_candidate_row: AlignmentRow | None = None
        best_candidate_mapping: dict[int, int] = {}
        best_candidate_identity = 0.0

        for idx, row, row_ungapped in candidates_to_align:
            mapping, _ident, identity, score = _align_target_to_row(
                row_ungapped, target_ungapped, aligner=aligner, molecule=molecule
            )
            rank = (identity, score, len(mapping), -idx)
            if best_rank is None or rank > best_rank:
                best_rank = rank
                best_candidate_row = row
                best_candidate_mapping = mapping
                best_candidate_identity = identity
            if identity == 1.0 and len(mapping) == len(target_ungapped):
                break

        if best_candidate_row is None or best_candidate_identity < min_identity:
            raise HTTPException(
                422,
                detail=(
                    f'No MSA row met minimum sequence identity {min_identity:.2f} '
                    f'(best identity: {best_candidate_identity:.3f})'
                ),
            )
        matched_row = best_candidate_row
        best_mapping = best_candidate_mapping
        best_identity = best_candidate_identity
        match_method = 'semi_global_alignment'

    _, row_ungapped_to_col = ungapped_cache[matched_row.row_id]
    pos_idx_to_col: dict[int, int] = {}
    for target_u_idx, row_u_idx in best_mapping.items():
        pos_idx = target_ungapped_to_pos_idx[target_u_idx]
        pos_idx_to_col[pos_idx] = row_ungapped_to_col[row_u_idx]

    tracks: list[dict[str, Any]] = []
    for pos_idx, item in enumerate(normalized_positions):
        col_idx = pos_idx_to_col.get(pos_idx)
        if col_idx is not None:
            col = conservation_cols[col_idx]
            tracks.append({
                'aligned_pos': item['aligned_pos'],
                'residue': item['residue'],
                'column_index': col['column_index'],
                'consensus': col['consensus'],
                'occupancy': col['occupancy'],
                'shannon_entropy': col['shannon_entropy'],
                'conservation_entropy': col['conservation_entropy'],
                'gap_weighted_conservation': col['gap_weighted_conservation'],
            })
        else:
            tracks.append({
                'aligned_pos': item['aligned_pos'],
                'residue': item['residue'],
                'column_index': None,
                'consensus': None,
                'occupancy': None,
                'shannon_entropy': None,
                'conservation_entropy': None,
                'gap_weighted_conservation': None,
            })

    clade_requested = any(
        x is not None
        for x in (
            clade_a_patterns,
            clade_b_patterns,
            clade_a_sequence_ids,
            clade_b_sequence_ids,
        )
    )
    clade_contrast: dict[str, Any] | None = None
    if clade_requested:
        clade_contrast = compute_clade_contrast(
            doc.rows,
            normalized_positions=normalized_positions,
            pos_idx_to_col=pos_idx_to_col,
            molecule=molecule,
            clade_a_label=clade_a_label,
            clade_b_label=clade_b_label,
            clade_a_patterns=clade_a_patterns,
            clade_b_patterns=clade_b_patterns,
            clade_a_sequence_ids=clade_a_sequence_ids,
            clade_b_sequence_ids=clade_b_sequence_ids,
            interface_residues=interface_residues,
            outgroup_sequence_id=outgroup_sequence_id,
        )

    mapped_count = len(pos_idx_to_col)
    coverage = mapped_count / len(target_ungapped) if target_ungapped else 0.0
    return {
        'receipt_id': receipt_id,
        'entity_kind': entity_kind,
        'title': title,
        'matched_row_id': matched_row.row_id,
        'matched_row_label': matched_row.label,
        'match_method': match_method,
        'sequence_identity': best_identity,
        'coverage': coverage,
        'n_taxa': len(doc.rows),
        'n_columns': len(conservation_cols),
        'mapped_count': mapped_count,
        'total_positions': len(normalized_positions),
        'tracks': tracks,
        'clade_contrast': clade_contrast,
    }


async def project_msa_conservation_onto_sequence(
    session: AsyncSession,
    project_id: str,
    receipt_id: str,
    *,
    target_sequence: str | None = None,
    positions: list[dict[str, Any]] | None = None,
    reference_row_id: str | None = None,
    design_id: str | None = None,
    structure_digest: str | None = None,
    chain: str | None = None,
    min_identity: float = 0.25,
    artifact_id: str | None = None,
    clade_a_label: str | None = None,
    clade_b_label: str | None = None,
    clade_a_patterns: list[str] | None = None,
    clade_b_patterns: list[str] | None = None,
    clade_a_sequence_ids: list[str] | None = None,
    clade_b_sequence_ids: list[str] | None = None,
    interface_residues: list[int] | None = None,
    outgroup_sequence_id: str | None = None,
    persist_to_stats_toolkit: bool = False,
) -> dict[str, Any]:
    """Project per-column Family MSA conservation onto a target sequence or position list."""
    if not (0.0 <= min_identity <= 1.0):
        raise HTTPException(400, detail='min_identity must be between 0.0 and 1.0')
    normalized_positions, target_ungapped, target_ungapped_to_pos_idx = _normalize_target_positions(
        target_sequence, positions
    )
    receipt, doc, _native, roster_rows, molecule, title = await _load_verified_msa(
        session, project_id, receipt_id, artifact_id=artifact_id
    )
    result = await asyncio.to_thread(
        _compute_projection_sync,
        receipt_id=receipt.id,
        entity_kind=receipt.entity_kind,
        title=title,
        doc=doc,
        roster_rows=roster_rows,
        molecule=molecule,
        normalized_positions=normalized_positions,
        target_ungapped=target_ungapped,
        target_ungapped_to_pos_idx=target_ungapped_to_pos_idx,
        reference_row_id=reference_row_id,
        design_id=design_id,
        structure_digest=structure_digest,
        chain=chain,
        min_identity=min_identity,
        clade_a_label=clade_a_label,
        clade_b_label=clade_b_label,
        clade_a_patterns=clade_a_patterns,
        clade_b_patterns=clade_b_patterns,
        clade_a_sequence_ids=clade_a_sequence_ids,
        clade_b_sequence_ids=clade_b_sequence_ids,
        interface_residues=interface_residues,
        outgroup_sequence_id=outgroup_sequence_id,
    )
    clade_contrast = result.get('clade_contrast')
    if clade_contrast is not None and persist_to_stats_toolkit:
        status, run_ref = await asyncio.to_thread(
            _persist_clade_contrast_to_stats_toolkit,
            project_id=project_id,
            receipt_id=receipt.id,
            clade_contrast=clade_contrast,
        )
        clade_contrast['stats_toolkit_status'] = status
        clade_contrast['stats_run_ref'] = run_ref
    return result
