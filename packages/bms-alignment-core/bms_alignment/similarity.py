"""Deterministic quick identity statistics for a rectangular displayed alignment.

Exact, case-insensitive symbol identity; '-' and '.' are gaps. No substitution
matrix or inference of biological function. Limits bound the optional pair table
and per-reference comparison table, not the all-row column calculation, and are
reported explicitly to API callers.
"""
from collections.abc import Sequence
from itertools import combinations

PAIR_CELL_LIMIT = 5_000_000
PAIR_COUNT_LIMIT = 200
REFERENCE_PAIR_LIMIT = 5_000
REFERENCE_CELL_LIMIT = 20_000_000
MAP_BIN_LIMIT = 160
POLICY = ('Exact symbol identity, ignoring case. Columns with a gap (- or .) in '
          'either row are excluded for that pair. Ambiguous symbols match only '
          'the identical symbol. Aligned % is the number of nongap paired positions '
          'divided by the ungapped length of each sequence. Maps use the existing '
          'multiple alignment; they do not perform a new pairwise alignment.')


def _validate_rows(rows: Sequence[tuple[str, str]]) -> tuple[list[tuple[str, str]], int]:
    if (not rows or any(not isinstance(sequence, str) for _, sequence in rows)
            or len({len(sequence) for _, sequence in rows}) != 1 or not rows[0][1]):
        raise ValueError('a nonempty rectangular alignment is required')
    identifiers = [ident for ident, _ in rows]
    if (any(not isinstance(ident, str) or not ident for ident in identifiers)
            or len(set(identifiers)) != len(identifiers)):
        raise ValueError('alignment row IDs must be nonempty and unique')
    # Native sequence symbols are printable ASCII (including --anysymbol input).
    # Unicode uppercasing can expand one input character into several columns,
    # invalidating both rectangularity and ungapped coordinate maps. Whitespace
    # is layout, never a residue; callers must parse it before this calculation.
    if any(any(not '!' <= c <= '~' for c in sequence) for _, sequence in rows):
        raise ValueError('alignment sequences must contain printable ASCII symbols without whitespace')
    normalized = [(ident, sequence.upper()) for ident, sequence in rows]
    return normalized, len(normalized[0][1])


def alignment_similarity(rows: Sequence[tuple[str, str]]) -> dict:
    normalized, columns = _validate_rows(rows)
    comparable = identical = 0
    for column in zip(*(sequence for _, sequence in normalized)):
        if any(symbol in '-.' for symbol in column):
            continue
        comparable += 1
        identical += len(set(column)) == 1
    pair_count = len(normalized) * (len(normalized) - 1) // 2
    complete = pair_count <= PAIR_COUNT_LIMIT and pair_count * columns <= PAIR_CELL_LIMIT
    lengths = {ident: sum(c not in '-.' for c in sequence) for ident, sequence in normalized}
    pairs = []
    if complete:
        for (left_id, left), (right_id, right) in combinations(normalized, 2):
            left_length, right_length = lengths[left_id], lengths[right_id]
            # Bounded density maps on each sequence's ungapped coordinates.
            # Each bin stores [identical, mismatched, other-sequence gap].
            left_bins = [[0, 0, 0] for _ in range(min(MAP_BIN_LIMIT, left_length))]
            right_bins = [[0, 0, 0] for _ in range(min(MAP_BIN_LIMIT, right_length))]
            matches = denominator = left_pos = right_pos = 0
            for a, b in zip(left, right):
                has_left, has_right = a not in '-.', b not in '-.'
                if has_left and has_right:
                    denominator += 1
                    matches += a == b
                if has_left:
                    left_bins[left_pos * len(left_bins) // left_length][
                        2 if not has_right else 0 if a == b else 1] += 1
                    left_pos += 1
                if has_right:
                    right_bins[right_pos * len(right_bins) // right_length][
                        2 if not has_left else 0 if a == b else 1] += 1
                    right_pos += 1
            pairs.append({'left_row_id': left_id, 'right_row_id': right_id,
                          'identical': matches, 'compared': denominator,
                          'identity_percent': 100 * matches / denominator if denominator else None,
                          'left_length': left_length, 'right_length': right_length,
                          'left_aligned_percent': 100 * denominator / left_length if left_length else None,
                          'right_aligned_percent': 100 * denominator / right_length if right_length else None,
                          'left_map': left_bins, 'right_map': right_bins})
    defined = [pair['identity_percent'] for pair in pairs if pair['identity_percent'] is not None]
    return {'policy': POLICY, 'pairs': pairs, 'pairs_complete': complete,
            'pair_count': pair_count, 'pair_count_limit': PAIR_COUNT_LIMIT,
            'pair_cell_limit': PAIR_CELL_LIMIT, 'map_bin_limit': MAP_BIN_LIMIT,
            'mean_pairwise_identity_percent': sum(defined) / len(defined) if defined else None,
            'identical_columns': identical, 'compared_columns': comparable,
            'conserved_column_percent': 100 * identical / comparable if comparable else None}


def reference_similarity(rows: Sequence[tuple[str, str]], reference_row_id: str) -> dict:
    """Compare one reference sequence against every other row in linear O(N) time."""
    normalized, columns = _validate_rows(rows)
    by_id = dict(normalized)
    if not isinstance(reference_row_id, str) or reference_row_id not in by_id:
        raise KeyError(reference_row_id)
    pair_count = len(normalized) - 1
    complete = pair_count <= REFERENCE_PAIR_LIMIT and pair_count * columns <= REFERENCE_CELL_LIMIT
    pairs = []
    if complete and pair_count > 0:
        ref = by_id[reference_row_id]
        ref_length = sum(c != '-' and c != '.' for c in ref)
        bin_count = min(MAP_BIN_LIMIT, ref_length)
        ref_bin = []
        pos = 0
        for c in ref:
            if c != '-' and c != '.':
                ref_bin.append(pos * bin_count // ref_length)
                pos += 1
            else:
                ref_bin.append(-1)
        for other_id, other in normalized:
            if other_id == reference_row_id:
                continue
            left_bins = [[0, 0, 0] for _ in range(bin_count)]
            matches = denominator = other_length = 0
            for a, b, bi in zip(ref, other, ref_bin):
                has_other = b != '-' and b != '.'
                if has_other:
                    other_length += 1
                if bi >= 0:
                    if has_other:
                        denominator += 1
                        if a == b:
                            matches += 1
                            left_bins[bi][0] += 1
                        else:
                            left_bins[bi][1] += 1
                    else:
                        left_bins[bi][2] += 1
            pairs.append({'left_row_id': reference_row_id, 'right_row_id': other_id,
                          'identical': matches, 'compared': denominator,
                          'identity_percent': 100 * matches / denominator if denominator else None,
                          'left_length': ref_length, 'right_length': other_length,
                          'left_aligned_percent': 100 * denominator / ref_length if ref_length else None,
                          'right_aligned_percent': 100 * denominator / other_length if other_length else None,
                          'left_map': left_bins})
    return {'policy': POLICY, 'reference_row_id': reference_row_id,
            'pairs': pairs, 'pairs_complete': complete,
            'pair_count': pair_count, 'pair_count_limit': REFERENCE_PAIR_LIMIT,
            'pair_cell_limit': REFERENCE_CELL_LIMIT, 'map_bin_limit': MAP_BIN_LIMIT}
