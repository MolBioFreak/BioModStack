import { Suspense, useCallback, useMemo, useState, type ComponentType } from 'react'
import { anchorAt, type AlignmentDocument, type ResidueAnchor } from '../../lib/alignmentCoordinates'
import type { RendererState } from './viewerState'
import AlignmentShared, { type Mark, type View } from './AlignmentShared'
import ViewerBoundary from './ViewerBoundary'
import AlignmentSimilaritySummary from './AlignmentSimilaritySummary'

export type AlignmentViewerId = 'jbrowse' | 'alignment-viewer-2' | 'biojs'
export interface AlignmentViewerProps {
  document: AlignmentDocument
  selection?: ResidueAnchor
  onSelect: (anchor: ResidueAnchor) => void
  marks?: Mark[]
  rendererState?: RendererState
  onRendererStateChange?: (state: RendererState) => void
}
export interface AlignmentWorkspaceProps {
  importedStateIds?: string[];
  initialRowId?: string
  projectLabel?: string
  projectId?: string
  receiptId?: string
  document?: AlignmentDocument
  referenceSimilarityUrl?: string
  viewers?: Partial<Record<AlignmentViewerId, ComponentType<AlignmentViewerProps>>>
  onSelectionChange?: (anchor: ResidueAnchor) => void
  // Already-authorized artifact URLs supplied by the caller; this component never fetches external data.
  downloads?: { label: string; href: string }[]
}

const viewerNames: Record<AlignmentViewerId, string> = {
  jbrowse: 'JBrowseMSA', 'alignment-viewer-2': 'AlignmentViewer 2', biojs: 'BioJS MSAViewer',
}

/** Host for real viewer adapters. It never silently substitutes a fake renderer. */
export default function AlignmentWorkspace({ initialRowId, projectLabel, projectId, receiptId, document, referenceSimilarityUrl, viewers = {}, downloads = [], onSelectionChange, importedStateIds }: AlignmentWorkspaceProps) {
  const [viewerId, setViewerId] = useState<AlignmentViewerId>('jbrowse')
  const [selection, setSelection] = useState<ResidueAnchor>()
  const [chosenRow, setRowId] = useState<string>()
  const rowId = chosenRow ?? document?.rows.find(row=>row.rowId===initialRowId)?.rowId ?? ''
  const [column, setColumn] = useState('1')
  const [layouts, setLayouts] = useState<Record<string, {order: string[]; hidden: string[]}>>({})
  const [marks, setMarks] = useState<Mark[]>([])
  const [selectedMarks, setSelectedMarks] = useState<string[]>([])
  const [rendererStates, setRendererStates] = useState<Record<string, RendererState>>({})
  const stateKey = JSON.stringify([projectId, document?.resultId, viewerId])
  const rendererState = rendererStates[stateKey]
  const updateRendererState = (state: RendererState) => setRendererStates(old => JSON.stringify(old[stateKey]) === JSON.stringify(state) ? old : {...old, [stateKey]: state})
  const layout = document ? layouts[document.resultId] : undefined
  const order = useMemo(() => document ? [...(layout?.order ?? []).filter(id => document.rows.some(row => row.rowId === id)), ...document.rows.map(row => row.rowId).filter(id => !(layout?.order ?? []).includes(id))] : [], [document, layout])
  const hidden = layout?.hidden ?? []
  const updateLayout = (order: string[], hidden: string[]) => { if (document) setLayouts(old => ({...old, [document.resultId]: {order, hidden}})) }
  const displayed = useMemo(() => document && {...document, rows: order.filter(id => !(layout?.hidden ?? []).includes(id)).map(id => document.rows.find(row => row.rowId === id)!)}, [document, order, layout])
  const Viewer = viewers[viewerId]
  const localDownloads = downloads.filter(item => item.href.startsWith('/') && !item.href.startsWith('//') && !item.href.includes('\\'))
  const currentSelection = selection?.resultId === document?.resultId ? selection : undefined
  const selectRow = useCallback((id: string) => { setRowId(id); setSelection(undefined) }, [])
  function select(anchor: ResidueAnchor) {
    setRowId(anchor.rowId)
    setColumn(String(anchor.column + 1))
    setSelection(anchor)
    onSelectionChange?.(anchor)
  }
  const columns = document ? Math.max(0, ...document.rows.map(row => row.aligned.length)) : 0
  return <section aria-label="Alignments workspace" className="alignment-workspace">
    {!document ? <><p>Project: {projectLabel || 'No project selected'}</p><p>No alignment open.</p></> : <>
      <div className="alignment-result-bar">
        <div className="alignment-result-title">
          <h2 title={document.resultId}>{document.rows.length} sequences × {columns} columns</h2>
          <p><span>Project: {projectLabel || 'No project selected'}</span></p>
        </div>
        <label htmlFor="alignment-renderer" className="alignment-viewer-pick">Viewer{' '}
          <select id="alignment-renderer" value={viewerId} onChange={event => setViewerId(event.target.value as AlignmentViewerId)}>
            {(Object.keys(viewerNames) as AlignmentViewerId[]).map(id => <option key={id} value={id}>{viewerNames[id]}{viewers[id] ? '' : ' (not installed)'}</option>)}
          </select>
        </label>
      </div>
      <p className="alignment-hint">Each row is a sequence and each column a position. Dashes are gaps. Click a residue to see its position in the original sequence.</p>
      <AlignmentSimilaritySummary document={document} selectedRowId={currentSelection?.rowId ?? rowId} onSelectRow={selectRow} referenceSimilarityUrl={referenceSimilarityUrl}/>
      <div className="alignment-viewer-slot">
        {Viewer ? <ViewerBoundary key={viewerId} name={viewerNames[viewerId]}><Suspense fallback={<p role="status">Loading {viewerNames[viewerId]}…</p>}><Viewer document={displayed!} selection={currentSelection} onSelect={select} marks={marks.filter(mark => selectedMarks.includes(mark.id))} rendererState={rendererState} onRendererStateChange={updateRendererState} /></Suspense></ViewerBoundary> : <p role="status">{viewerNames[viewerId]} is not available; try another viewer. The files can still be downloaded below.</p>}
      </div>
      {currentSelection && <p className="alignment-selection" title={currentSelection.rowId}>Row {document.rows.find(row => row.rowId === currentSelection.rowId)?.label ?? currentSelection.rowId}, column {currentSelection.column + 1}, {currentSelection.residue === null ? 'gap' : `residue ${currentSelection.residue + 1}`}{currentSelection.sourcePosition === undefined ? '; sequence position unknown' : `; sequence position ${currentSelection.sourcePosition + 1}`}{document.rows.find(row => row.rowId === currentSelection.rowId)?.sourceOrientation === 'reverse_complement' ? '; reverse-complemented from the saved sequence' : ''}</p>}
      <div className="alignment-tools">
        <details className="alignment-panel">
          <summary>Rows ({order.length - hidden.length} of {order.length} shown)</summary>
          <fieldset><legend>Row order and visibility</legend>
            <ol className="alignment-row-list">{order.map((id, index) => <li key={id} className={hidden.includes(id) ? 'is-hidden' : undefined}><span title={id}>{document.rows.find(row => row.rowId === id)?.label ?? id}</span>
              <span className="alignment-row-actions"><button type="button" onClick={() => updateLayout(order, hidden.includes(id) ? hidden.filter(x => x !== id) : [...hidden, id])}>{hidden.includes(id) ? 'Show' : 'Hide'}</button>
              <button type="button" disabled={index === 0} onClick={() => { const next = [...order]; [next[index - 1], next[index]] = [next[index], next[index - 1]]; updateLayout(next, hidden) }}>Move up</button></span>
            </li>)}</ol>
          </fieldset>
        </details>
        <details className="alignment-panel">
          <summary>Inspect a position</summary>
          <fieldset>
            <legend>Inspect a position</legend>
            <label>Row <select value={rowId} onChange={event => { setRowId(event.target.value); setSelection(undefined) }}>
              <option value="">Choose a row</option>{document.rows.map(row => <option key={row.rowId} value={row.rowId} title={row.rowId}>{row.label}</option>)}
            </select></label>{' '}
            <label>Alignment column (1-based) <input type="number" min="1" value={column} onChange={event => setColumn(event.target.value)} /></label>{' '}
            <button type="button" onClick={() => { const anchor = anchorAt(document, rowId, Number(column) - 1); if (anchor) select(anchor) }}>Inspect</button>
          </fieldset>
        </details>
      </div>
      {projectId && receiptId && <AlignmentShared molecule={document.molecule} importedStateIds={importedStateIds} key={projectId} projectId={projectId} receiptId={receiptId} artifactId={document.resultId} rendererState={rendererState} onMarksChange={setMarks} selectedMarks={selectedMarks} onSelectedMarksChange={setSelectedMarks} selection={currentSelection} viewer={viewerId} rowOrder={order} hiddenRowIds={hidden} selectedRowId={document.rows.some(row => row.rowId === rowId) ? rowId : undefined} applyView={(view: View) => { setSelectedMarks(view.selected_marks ?? []); if (view.viewer) setRendererStates(old => ({...old, [JSON.stringify([projectId, document.resultId, view.viewer])]: view.renderer_state ?? {}})); if (view.viewer && view.viewer in viewerNames) setViewerId(view.viewer as AlignmentViewerId); updateLayout(view.row_order, view.hidden_row_ids); if (view.selected_row_id != null && view.selected_column != null) { const anchor = anchorAt(document, view.selected_row_id, view.selected_column); if (anchor) { setRowId(anchor.rowId); setColumn(String(anchor.column + 1)); select(anchor) } } else { setSelection(undefined); setRowId(view.selected_row_id ?? "") } }} applyViewer={value => { if (value in viewerNames) setViewerId(value as AlignmentViewerId) }}/>}
    </>}
    {localDownloads.length > 0 && <section aria-label="Downloads" style={{overflowWrap:'anywhere'}}><h2>Downloads</h2><ul>{localDownloads.map(item => <li key={`${item.label}:${item.href}`}><a href={item.href} download>{item.label}</a></li>)}</ul></section>}
  </section>
}
