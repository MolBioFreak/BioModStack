import {memo, useEffect, useMemo, useRef, useState} from 'react'
import {api} from '../../lib/api'
import type {AlignmentDocument, AlignmentPairSimilarity, AlignmentReferenceSimilarity} from '../../lib/alignmentCoordinates'
import {errorText} from './alignmentText'

const percent = (value: number | null | undefined) => value == null ? 'N/A' : `${value.toFixed(2)}%`
const colors = ['#14b8a6', '#f59e0b', '#64748b']
const REFERENCE_CACHE_LIMIT = 25
const DEFERRED_BIN_TOOLTIP_THRESHOLD = 25
const FILTER_ROW_THRESHOLD = 12

function ComparisonMap({bins, length, label, deferBinTooltips}: {bins: [number, number, number][]; length: number; label: string; deferBinTooltips?: boolean}) {
  const [binsInteractive, setBinsInteractive] = useState(!deferBinTooltips)
  if (!length || !bins.length) return <span>No sequence positions to map</span>
  let start = 0
  const blocks = bins.map(counts => {
    const size = counts.reduce((a, b) => a + b, 0)
    const block = {start, size, counts}
    start += size
    return block
  })
  const showBins = !deferBinTooltips || binsInteractive
  return <svg className="alignment-comparison-map" viewBox="0 0 1000 24" preserveAspectRatio="none" role="img" aria-label={label}
    onPointerEnter={deferBinTooltips && !binsInteractive ? () => setBinsInteractive(true) : undefined}
    onFocus={deferBinTooltips && !binsInteractive ? () => setBinsInteractive(true) : undefined}>
    <title>{label}. Position 1 to {length.toLocaleString()}, with alignment gaps removed. Each block shows the proportions of matches, mismatches, and gaps in the other sequence.</title>
    {colors.map((color, category) => <path key={color} fill={color} d={blocks.map(({start, size, counts}) => {
      const x = start / length * 1000, width = size / length * 1000
      const y = counts.slice(0, category).reduce((a, b) => a + b, 0) / size * 24
      const height = counts[category] / size * 24
      return height ? `M${x},${y}h${width}v${height}h${-width}Z` : ''
    }).join(' ')}/>)}
    {showBins && blocks.map(({start, size, counts}) => <rect key={start} x={start / length * 1000} y="0" width={size / length * 1000} height="24" fill="transparent"><title>Positions {start + 1}–{start + size}: {counts[0]} identical, {counts[1]} mismatched, {counts[2]} with a gap in the other sequence</title></rect>)}
  </svg>
}

function oriented(pair: AlignmentPairSimilarity, id: string) {
  const left = pair.left_row_id === id
  return {otherId: left ? pair.right_row_id : pair.left_row_id,
    selectedCoverage: left ? pair.left_aligned_percent : pair.right_aligned_percent,
    otherCoverage: left ? pair.right_aligned_percent : pair.left_aligned_percent,
    length: left ? pair.left_length : pair.right_length,
    otherLength: left ? pair.right_length : pair.left_length,
    bins: left ? pair.left_map : pair.right_map}
}

export default memo(function AlignmentSimilaritySummary({document, selectedRowId, onSelectRow, referenceSimilarityUrl}: {
  document: AlignmentDocument; selectedRowId?: string; onSelectRow?: (id: string) => void; referenceSimilarityUrl?: string
}) {
  const [localSelection, setLocalSelection] = useState<{result: string; row: string}>()
  const [filterState, setFilterState] = useState<{result: string; query: string}>({result: document.resultId, query: ''})
  const cacheRef = useRef<Map<string, AlignmentReferenceSimilarity>>(new Map())
  const [refFetch, setRefFetch] = useState<{key: string; data?: AlignmentReferenceSimilarity; error?: unknown; loading: boolean}>()
  const stats = document.similarity
  const filterQuery = filterState.result === document.resultId ? filterState.query : ''
  const labels = useMemo(() => {
    const counts = new Map<string, number>()
    for (const row of document.rows) counts.set(row.label, (counts.get(row.label) ?? 0) + 1)
    const map = new Map<string, string>()
    document.rows.forEach((row, index) => {
      map.set(row.rowId, (counts.get(row.label) ?? 0) > 1 ? `${row.label} (row ${index + 1})` : row.label)
    })
    return map
  }, [document.rows])
  const label = (id: string) => labels.get(id) ?? id
  const candidate = (selectedRowId || undefined) ?? (localSelection?.result === document.resultId ? localSelection.row : undefined)
  const selected = document.rows.find(row => row.rowId === candidate) ?? document.rows[0]
  const needsReferenceFetch = Boolean(stats && !stats.pairs_complete && referenceSimilarityUrl && selected && document.rows.length > 1)
  const cacheKey = needsReferenceFetch && selected && referenceSimilarityUrl ? JSON.stringify([referenceSimilarityUrl, document.resultId, selected.rowId]) : ''

  useEffect(() => {
    if (!needsReferenceFetch || !referenceSimilarityUrl || !selected || !cacheKey) return
    const cached = cacheRef.current.get(cacheKey)
    if (cached) {
      setRefFetch({key: cacheKey, data: cached, loading: false})
      return
    }
    const controller = new AbortController()
    setRefFetch({key: cacheKey, loading: true})
    api.get<AlignmentReferenceSimilarity>(referenceSimilarityUrl, {
      params: {reference_row_id: selected.rowId},
      signal: controller.signal,
    }).then(({data}) => {
      if (controller.signal.aborted) return
      cacheRef.current.set(cacheKey, data)
      if (cacheRef.current.size > REFERENCE_CACHE_LIMIT) {
        const oldest = cacheRef.current.keys().next().value
        if (oldest !== undefined) cacheRef.current.delete(oldest)
      }
      setRefFetch({key: cacheKey, data, loading: false})
    }).catch((err: unknown) => {
      if (controller.signal.aborted) return
      setRefFetch({key: cacheKey, error: err, loading: false})
    })
    return () => controller.abort()
  }, [needsReferenceFetch, referenceSimilarityUrl, selected?.rowId, cacheKey])

  const filteredRows = useMemo(() => {
    const needle = filterQuery.trim().toLowerCase()
    if (!needle) return document.rows
    return document.rows.filter(row => {
      const display = labels.get(row.rowId) ?? row.label
      return display.toLowerCase().includes(needle) || row.rowId.toLowerCase().includes(needle)
    })
  }, [document.rows, filterQuery, labels])

  if (!stats) return null
  const select = (id: string) => { setLocalSelection({result: document.resultId, row: id}); onSelectRow?.(id) }
  const cachedRef = cacheKey ? cacheRef.current.get(cacheKey) : undefined
  const activeRef = cachedRef ?? (refFetch?.key === cacheKey ? refFetch.data : undefined)
  const refLoading = Boolean(needsReferenceFetch && !activeRef && (refFetch?.key !== cacheKey ? true : refFetch.loading))
  const refError = needsReferenceFetch && refFetch?.key === cacheKey ? refFetch.error : undefined
  const referenceUnavailable = Boolean(!stats.pairs_complete && (!referenceSimilarityUrl || (activeRef && !activeRef.pairs_complete)))
  const pairs = stats.pairs_complete
    ? (selected ? stats.pairs.filter(pair => pair.left_row_id === selected.rowId || pair.right_row_id === selected.rowId) : [])
    : (activeRef?.pairs_complete ? activeRef.pairs : [])
  const deferBinTooltips = pairs.length > DEFERRED_BIN_TOOLTIP_THRESHOLD
  const showFilter = document.rows.length > FILTER_ROW_THRESHOLD

  return <section aria-label="Sequence similarity" className="alignment-similarity">
    <div><strong>Identity at nongap positions: {percent(stats.mean_pairwise_identity_percent)}</strong>{' '}
      <span>{stats.pairs_complete ? '(mean across all comparable pairs)' : '(all-pairs mean exceeds quick-summary limits)'}</span>
    </div>
    <p className="alignment-hint">Identity counts matching symbols where neither sequence has a gap. Read it alongside both aligned percentages: 100% identity here does not mean the full sequences are identical. Matching ambiguity symbols, such as N, do not confirm a known base.</p>
    <h3>Compare one sequence against the others</h3>
    <p>{document.rows.length} sequences · {stats.pair_count.toLocaleString()} unique sequence pairs</p>
    {!referenceUnavailable && document.rows.length > 1 && <>
      <p>Click a sequence name below or a base in the viewer to use that sequence as the reference.</p>
      {showFilter && <label className="alignment-reference-filter">Filter sequences{' '}
        <input type="search" value={filterQuery} placeholder="Search sequence names" onChange={event => setFilterState({result: document.resultId, query: event.target.value})}/>
        {filterQuery.trim() && <span>Showing {filteredRows.length} of {document.rows.length}</span>}
      </label>}
      <div className="alignment-reference-list" aria-label="Comparison reference">
        {filteredRows.length > 0
          ? filteredRows.map(row => <button type="button" key={row.rowId} aria-pressed={selected?.rowId === row.rowId} onClick={() => select(row.rowId)}>{label(row.rowId)}</button>)
          : <span>No sequences match “{filterQuery.trim()}”.</span>}
      </div>
      {selected && <>
        <h4>Reference: {label(selected.rowId)} · {(document.rows.length - 1).toLocaleString()} comparisons</h4>
        <p>Identity = matches ÷ paired positions. Aligned % = paired positions ÷ the displayed sequence’s length after any trimming, counting both matches and mismatches. It is not full-source coverage when an input was trimmed.</p>
        {refLoading && <p role="status">Loading comparisons for {label(selected.rowId)}…</p>}
        {Boolean(refError) && <p role="alert">Reference comparisons unavailable: {errorText(refError)}</p>}
        {!!pairs.length && <>
          <div className="alignment-map-legend"><span><i style={{background: colors[0]}}/>Identical</span><span><i style={{background: colors[1]}}/>Mismatch</span><span><i style={{background: colors[2]}}/>Gap in other sequence</span></div>
          <p className="alignment-map-note">Maps run from the start to the end of the selected sequence, with alignment gaps removed. Extra positions in the other sequence appear when you select it. These are views of the current alignment, not new pairwise alignments.</p>
          <div className="alignment-comparison-scroll"><table className="alignment-comparison-table"><thead><tr><th>Other sequence / map on reference</th><th>Identity</th><th>Reference aligned</th><th>Other aligned</th><th>Identical / paired</th></tr></thead><tbody>{pairs.map(pair => {
            const view = oriented(pair, selected.rowId)
            return <tr key={view.otherId}><td><button type="button" className="alignment-sequence-link" title="Use this sequence as the reference" onClick={() => select(view.otherId)}>{label(view.otherId)}</button>
              {view.bins && view.length != null ? <><ComparisonMap bins={view.bins} length={view.length} label={`${label(selected.rowId)} against ${label(view.otherId)}`} deferBinTooltips={deferBinTooltips}/><div className="alignment-map-axis"><span>{view.length ? '1' : '0'}</span><span>{view.length.toLocaleString()} positions</span></div></> : <span>Map unavailable</span>}
            </td><td>{percent(pair.identity_percent)}</td><td title={`${pair.compared.toLocaleString()} paired / ${view.length?.toLocaleString() ?? 'unknown'} reference positions`}>{percent(view.selectedCoverage)}</td><td title={`${pair.compared.toLocaleString()} paired / ${view.otherLength?.toLocaleString() ?? 'unknown'} other positions`}>{percent(view.otherCoverage)}</td><td>{pair.identical.toLocaleString()} / {pair.compared.toLocaleString()}{pair.compared === 0 ? ' (no comparable positions)' : ''}</td></tr>
          })}</tbody></table></div>
        </>}
      </>}
    </>}
    {referenceUnavailable && activeRef && !activeRef.pairs_complete && <p role="status">Reference comparisons omitted: this alignment exceeds the per-reference limit of {activeRef.pair_count_limit.toLocaleString()} other sequences or {activeRef.pair_cell_limit.toLocaleString()} pair × column comparisons. No pairs have been sampled.</p>}
    {!stats.pairs_complete && !referenceSimilarityUrl && <p role="status">Pairwise maps and percentages omitted: this alignment exceeds the quick-summary limit of {stats.pair_count_limit} pairs or {stats.pair_cell_limit.toLocaleString()} pair × column comparisons. No pairs have been sampled.</p>}
    {stats.pair_count === 0 && <p>At least two rows are needed for pairwise identity.</p>}
    <details><summary>All {stats.pair_count.toLocaleString()} unique pairs and calculation details</summary>
      <p>Each row compares two sequences, not a separate region. Each pair appears once; sequence names repeat because each sequence has several partners.</p>
      <p>{stats.policy} All rows are included, even when hidden in the viewer. Identity does not establish biological function or alignment quality.</p>
      <p>Same symbol in columns with no gaps in any row: {percent(stats.conserved_column_percent)} ({stats.identical_columns.toLocaleString()} / {stats.compared_columns.toLocaleString()}).</p>
      {!stats.pairs_complete && <p role="status">All-pairs mean and full pair table omitted: this alignment exceeds the quick-summary limit of {stats.pair_count_limit} pairs or {stats.pair_cell_limit.toLocaleString()} pair × column comparisons. No pairs have been sampled.</p>}
      {!!stats.pairs.length && <div className="alignment-comparison-scroll"><table><thead><tr><th>Sequence pair (A ↔ B)</th><th>Identity</th><th>A aligned</th><th>B aligned</th><th>Identical / paired</th></tr></thead><tbody>{stats.pairs.map(pair => <tr key={JSON.stringify([pair.left_row_id, pair.right_row_id])}><td>{label(pair.left_row_id)} ↔ {label(pair.right_row_id)}</td><td>{percent(pair.identity_percent)}</td><td>{percent(pair.left_aligned_percent)}</td><td>{percent(pair.right_aligned_percent)}</td><td>{pair.identical.toLocaleString()} / {pair.compared.toLocaleString()}</td></tr>)}</tbody></table></div>}
    </details>
  </section>
})
