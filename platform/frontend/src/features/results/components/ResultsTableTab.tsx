import { PAGE_SIZE_OPTIONS } from '../constants';
import { useResultsView } from '../resultsViewContext';
import { ResultsTableBackboneFilter } from './ResultsTableBackboneFilter';
import { ResultsTableQualityFilters } from './ResultsTableQualityFilters';
import { ResultsTableSearchAndExport } from './ResultsTableSearchAndExport';
import { ResultsTableHeader } from './ResultsTableHeader';
import { ResultsTableRow } from './ResultsTableRow';

export function ResultsTableTab() {
    const {
        pageSize,
        setPageSize,
        currentPage,
        setCurrentPage,
        totalDesigns,
        totalPages,
        tableDesigns,
        predictionDataTable,
        tableScrollViewportRef,
        beginTablePan,
        moveTablePan,
        endTablePan,
        isLoading,
    } = useResultsView();
    return (
        <div className="p-4">
            {isLoading && <p role="status">Loading matching results…</p>}
            <ResultsTableBackboneFilter />
            <ResultsTableQualityFilters />
            <ResultsTableSearchAndExport />
            <div className="mb-3 flex flex-wrap items-center justify-between gap-2 rounded-lg border border-slate-700/50 bg-slate-900/40 px-3 py-2 text-[11px] text-slate-400">
                <span>{predictionDataTable ? 'Only retained native scalar scores are shown. A missing scalar PAE does not mean the PAE matrix is missing; inspect Charts for the matrix.' : 'Drag inside the table to pan horizontally or vertically. Scrollbars still work.'}</span>
                <span>{pageSize === 0 ? 'Windowed table view enabled' : 'Use page size + drag-to-pan for dense scans'}</span>
            </div>
            <div
                ref={tableScrollViewportRef}
                onPointerDown={beginTablePan}
                onPointerMove={moveTablePan}
                onPointerUp={endTablePan}
                onPointerCancel={endTablePan}
                className="w-full max-h-[70vh] overflow-auto rounded-xl border border-slate-700/60 bg-slate-950/30 pb-2 cursor-grab active:cursor-grabbing select-none [scrollbar-width:thin] [&_table]:text-[11px] [&_table]:leading-tight [&_thead_th]:sticky [&_thead_th]:top-0 [&_thead_th]:z-10 [&_thead_th]:bg-slate-950/95 [&_thead_th]:backdrop-blur [&_th]:px-2 [&_th]:py-1.5 [&_th]:text-[10px] [&_th]:uppercase [&_th]:tracking-[0.04em] [&_td]:px-2 [&_td]:py-1.5"
            >
                <table className={predictionDataTable ? 'w-full' : 'w-full min-w-[2700px]'}>
                    <ResultsTableHeader />
                    <tbody>
                        {tableDesigns.map((d) => (
                            <ResultsTableRow key={d.id} design={d} />
                        ))}
                    </tbody>
                </table>
            </div>
            {/* Pagination Controls */}
            <div className="mt-4 flex items-center justify-between px-4 py-3 bg-slate-800/50 rounded-lg border border-slate-700/50">
                {/* Page Size Selector */}
                <div className="flex items-center gap-2">
                    <span className="text-xs text-slate-400">Per page:</span>
                    <select
                        value={pageSize}
                        onChange={(e) => {
                            setPageSize(Number(e.target.value));
                            setCurrentPage(1); // Reset to page 1 on size change
                        }}
                        className="bg-slate-700 border border-slate-600 rounded px-2 py-1 text-xs text-white cursor-pointer"
                    >
                        {PAGE_SIZE_OPTIONS.map(size => (
                            <option key={size} value={size}>{size}</option>
                        ))}
                    </select>
                </div>

                {/* Page Info */}
                <div className="text-xs text-slate-400">
                    Showing {((currentPage - 1) * pageSize) + 1} - {Math.min(currentPage * pageSize, totalDesigns)} of {totalDesigns.toLocaleString()}
                </div>

                {/* Navigation Buttons */}
                <div className="flex items-center gap-2">
                    <button
                        onClick={() => setCurrentPage(1)}
                        disabled={currentPage === 1}
                        className="px-2 py-1 text-xs bg-slate-700 hover:bg-slate-600 disabled:opacity-50 disabled:cursor-not-allowed rounded border border-slate-600"
                    >
                        ⏮
                    </button>
                    <button
                        onClick={() => setCurrentPage(p => Math.max(1, p - 1))}
                        disabled={currentPage === 1}
                        className="px-3 py-1 text-xs bg-slate-700 hover:bg-slate-600 disabled:opacity-50 disabled:cursor-not-allowed rounded border border-slate-600"
                    >
                        ← Prev
                    </button>
                    <span className="px-3 py-1 text-xs text-white bg-blue-600/30 rounded border border-blue-500/40">
                        Page {currentPage} / {totalPages}
                    </span>
                    <button
                        onClick={() => setCurrentPage(p => Math.min(totalPages, p + 1))}
                        disabled={currentPage >= totalPages}
                        className="px-3 py-1 text-xs bg-slate-700 hover:bg-slate-600 disabled:opacity-50 disabled:cursor-not-allowed rounded border border-slate-600"
                    >
                        Next →
                    </button>
                    <button
                        onClick={() => setCurrentPage(totalPages)}
                        disabled={currentPage >= totalPages}
                        className="px-2 py-1 text-xs bg-slate-700 hover:bg-slate-600 disabled:opacity-50 disabled:cursor-not-allowed rounded border border-slate-600"
                    >
                        ⏭
                    </button>
                </div>
            </div>
        </div>
    );
}
