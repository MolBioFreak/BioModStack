// Coordinates are zero-based; gaps have no residue coordinate.
export interface AlignmentRow {
  rowId: string
  label: string
  aligned: string
  // Unknown is deliberately distinct from a matching label or sequence.
  sourceMemberId?: string
  occurrenceId?: string
  sourcePositions?: (number | null)[]
  sourceOffset?: number
  sourceOrientation?: 'forward' | 'reverse_complement'
}

export interface AlignmentPairSimilarity {
  left_row_id: string
  right_row_id: string
  identical: number
  compared: number
  identity_percent: number | null
  left_length?: number
  right_length?: number
  left_aligned_percent?: number | null
  right_aligned_percent?: number | null
  // Exact counts per bounded bin: identical, mismatched, other-sequence gap.
  left_map?: [number, number, number][]
  right_map?: [number, number, number][]
}

export interface AlignmentSimilarity {
  policy: string
  pairs_complete: boolean
  pair_count: number
  pair_count_limit: number
  pair_cell_limit: number
  mean_pairwise_identity_percent: number | null
  identical_columns: number
  compared_columns: number
  conserved_column_percent: number | null
  pairs: AlignmentPairSimilarity[]
}

export interface AlignmentReferenceSimilarity {
  result_id?: string
  policy: string
  reference_row_id: string
  pairs_complete: boolean
  pair_count: number
  pair_count_limit: number
  pair_cell_limit: number
  map_bin_limit?: number
  pairs: AlignmentPairSimilarity[]
}

export type AlignmentMolecule = 'protein' | 'dna' | 'rna'

export interface AlignmentOutputCheck {
  status: string
  errors: string[]
}

export interface AlignmentDocument {
  molecule?: AlignmentMolecule
  outputCheck?: AlignmentOutputCheck
  similarity?: AlignmentSimilarity
  resultId: string
  rows: AlignmentRow[]
}

export interface ResidueAnchor {
  resultId: string
  rowId: string
  column: number
  residue: number | null
  sourceMemberId?: string
  occurrenceId?: string
  sourcePosition?: number
}

// API maps are projected; defend callers that construct documents directly.
function positionAt(row: AlignmentRow, column: number): number | undefined {
  const positions = row.sourcePositions
  if (!positions || positions.length !== row.aligned.length || '-.'.includes(row.aligned[column])) return undefined
  const position = positions[column]
  if (typeof position !== 'number' || !Number.isSafeInteger(position) || position < 0) return undefined
  let count = 0
  for (let i = 0; i < positions.length; i++) {
    if (!'-.'.includes(row.aligned[i]) && positions[i] === position) count++
  }
  return count === 1 ? position : undefined
}

export function anchorAt(result: AlignmentDocument, rowId: string, column: number): ResidueAnchor | undefined {
  const row = result.rows.find(item => item.rowId === rowId)
  if (!row || !Number.isInteger(column) || column < 0 || column >= row.aligned.length) return undefined
  const symbol = row.aligned[column]
  const residue = symbol === '-' || symbol === '.' ? null : [...row.aligned.slice(0, column)].filter(c => c !== '-' && c !== '.').length
  const position = positionAt(row, column)
  return {
    resultId: result.resultId, rowId, column, residue,
    ...(row.sourceMemberId !== undefined ? { sourceMemberId: row.sourceMemberId } : {}),
    ...(row.occurrenceId !== undefined ? { occurrenceId: row.occurrenceId } : {}),
    ...(residue !== null && position != null ? { sourcePosition: position } : {}),
  }
}

// Match only an explicit source member and position; labels/sequence are not identity.
export function correspondingColumns(result: AlignmentDocument, sourceMemberId: string, sourcePosition: number): ResidueAnchor[] {
  const matches: ResidueAnchor[] = []
  for (const row of result.rows) {
    if (row.sourceMemberId !== sourceMemberId) continue
    for (let column = 0; column < row.aligned.length; column++) {
      if (row.aligned[column] === '-' || row.aligned[column] === '.') continue
      if (row.sourcePositions?.[column] === sourcePosition && positionAt(row, column) === sourcePosition) {
        const anchor = anchorAt(result, row.rowId, column)
        if (anchor) matches.push(anchor)
        break
      }
    }
  }
  return matches
}
