import { OUTPUT_SOURCE_BUTTON_LABELS, RESULT_SET_BUTTON_LABELS } from '../constants';
import { useResultsView } from '../resultsViewContext';

export function ResultsTableSearchAndExport() {
    const {
        selectedJobId,
        outputSourceFilter,
        setOutputSourceFilter,
        resultSetFilter,
        setResultSetFilter,
        manualOutputSourceSelectionRef,
        outputSourceSelectionJobRef,
        filterText,
        setFilterText,
        pageSize,
        setCurrentPage,
        nativeResults,
        orderedDesigns,
        showPpiflowColumns,
        tableReviewCapabilities,
        exportFasta,
        resultSetCounts,
        totalDesigns,
        tableDesigns,
    } = useResultsView();
    return (
        <>
            <div className="mb-4 flex items-center gap-4">
                <input
                    type="text"
                    placeholder="Filter by name..."
                    value={filterText}
                    onChange={e => setFilterText(e.target.value)}
                    className="bg-slate-800 border border-slate-700 rounded-lg px-4 py-2 text-sm w-64"
                />
                <span className="text-xs text-slate-500">
                    Check rows to build a launch set. The header checkbox now selects all visible rows, and row clicks still open the structure view.
                </span>
            </div>
            <div className={nativeResults ? 'hidden' : 'mb-4 flex flex-wrap items-center gap-2'}>
                {OUTPUT_SOURCE_BUTTON_LABELS.filter(([value]) => (
                    (value !== 'rfantibody' || tableReviewCapabilities.antibody)
                    && (value !== 'ppiflow' || showPpiflowColumns)
                )).map(([value, label]) => (
                    <button
                        key={value}
                        type="button"
                        onClick={() => {
                            manualOutputSourceSelectionRef.current = true;
                            outputSourceSelectionJobRef.current = selectedJobId || null;
                            setOutputSourceFilter(value);
                            setCurrentPage(1);
                        }}
                        className={`rounded-lg border px-3 py-1.5 text-xs transition-colors ${outputSourceFilter === value
                            ? 'border-cyan-500/40 bg-cyan-500/10 text-cyan-200'
                            : 'border-slate-700 bg-slate-800 text-slate-300 hover:border-slate-600'
                            }`}
                    >
                        {label}
                    </button>
                ))}
                <span className="mx-1 h-5 w-px bg-slate-700" aria-hidden="true" />
                {RESULT_SET_BUTTON_LABELS.filter(([value]) => (
                    (value !== 'rfantibody_backbones' || tableReviewCapabilities.antibody)
                    && (value !== 'ppiflow_candidates' || showPpiflowColumns)
                    && (value !== 'sequence_designs' || tableReviewCapabilities.sequenceDesign)
                )).map(([value, label]) => {
                    const count = value === 'all' ? orderedDesigns.length : (resultSetCounts.get(value) || 0);
                    const disabled = value !== 'all' && count === 0;
                    return (
                        <button
                            key={value}
                            type="button"
                            onClick={() => {
                                if (disabled) return;
                                setResultSetFilter(value);
                                setCurrentPage(1);
                            }}
                            disabled={disabled}
                            className={`rounded-lg border px-3 py-1.5 text-xs transition-colors ${resultSetFilter === value
                                ? 'border-fuchsia-500/40 bg-fuchsia-500/10 text-fuchsia-200'
                                : 'border-slate-700 bg-slate-800 text-slate-300 hover:border-slate-600 disabled:cursor-not-allowed disabled:opacity-40'
                                }`}
                            title={`${label} (${count.toLocaleString()})`}
                        >
                            {label}
                            {value !== 'all' ? ` · ${count.toLocaleString()}` : ''}
                        </button>
                    );
                })}
                <span className="text-xs text-slate-500">
                    {pageSize === 0
                        ? `${tableDesigns.length} rows in current output set`
                        : `${tableDesigns.length} rows loaded in current output set • ${totalDesigns.toLocaleString()} total after filters`}
                </span>
                {tableReviewCapabilities.antibody && (
                    <span className="flex items-center gap-1.5 ml-auto">
                    <button
                        type="button"
                        onClick={() => exportFasta('binder')}
                        disabled={!selectedJobId}
                        className="flex items-center gap-1 rounded border border-teal-500/40 bg-teal-500/10 px-2 py-1 text-[11px] text-teal-200 transition-colors hover:border-teal-400 hover:bg-teal-500/20 disabled:opacity-40 disabled:cursor-not-allowed"
                        title="Export full binder sequences for all designs in this job as FASTA"
                    >
                        <svg className="w-3 h-3" fill="none" viewBox="0 0 24 24" stroke="currentColor"><path strokeLinecap="round" strokeLinejoin="round" strokeWidth={2} d="M4 16v1a3 3 0 003 3h10a3 3 0 003-3v-1m-4-4l-4 4m0 0l-4-4m4 4V4" /></svg>
                        Binder FASTA
                    </button>
                    <button
                        type="button"
                        onClick={() => exportFasta('cdr')}
                        disabled={!selectedJobId}
                        className="flex items-center gap-1 rounded border border-teal-500/40 bg-teal-500/10 px-2 py-1 text-[11px] text-teal-200 transition-colors hover:border-teal-400 hover:bg-teal-500/20 disabled:opacity-40 disabled:cursor-not-allowed"
                        title="Export CDR loop sequences for all designs in this job as FASTA"
                    >
                        <svg className="w-3 h-3" fill="none" viewBox="0 0 24 24" stroke="currentColor"><path strokeLinecap="round" strokeLinejoin="round" strokeWidth={2} d="M4 16v1a3 3 0 003 3h10a3 3 0 003-3v-1m-4-4l-4 4m0 0l-4-4m4 4V4" /></svg>
                        CDR FASTA
                    </button>
                    </span>
                )}
            </div>
        </>
    );
}
