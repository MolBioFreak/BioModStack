import { PAGE_SIZE_OPTIONS } from '../constants';
import { useResultsView } from '../resultsViewContext';

export function ResultsPaginationBar() {
    const {
        activeTab,
        sortField,
        sortDir,
        pageSize,
        setPageSize,
        currentPage,
        setCurrentPage,
        totalDesigns,
        totalPages,
        paginationSubject,
    } = useResultsView();
    if (!(totalDesigns > 0 && activeTab !== 'structure')) return null;
    return (
        <div className="flex items-center justify-between px-4 py-2 mb-2 bg-gradient-to-r from-slate-800/60 to-slate-900/60 rounded-lg border border-slate-700/50">
            <div className="flex items-center gap-3">
                <span className="text-xs text-slate-400">
                    {pageSize === 0 ? (
                        <>Showing <span className="text-blue-400 font-semibold">all {totalDesigns.toLocaleString()}</span> {paginationSubject}</>
                    ) : (
                        <>Showing <span className="text-white font-medium">{((currentPage - 1) * pageSize) + 1}-{Math.min(currentPage * pageSize, totalDesigns)}</span> of <span className="text-blue-400 font-semibold">{totalDesigns.toLocaleString()}</span> {paginationSubject}</>
                    )}
                    {sortField !== 'name' && <span className="ml-2 text-emerald-400">(sorted by {sortField} {sortDir})</span>}
                </span>
                <select
                    value={pageSize}
                    onChange={(e) => {
                        setPageSize(Number(e.target.value));
                        setCurrentPage(1);
                    }}
                    className="bg-slate-700 border border-slate-600 rounded px-2 py-0.5 text-xs text-white cursor-pointer"
                >
                    {PAGE_SIZE_OPTIONS.map(size => (
                        <option key={size} value={size}>{size === 0 ? 'All' : `${size} per page`}</option>
                    ))}
                </select>
            </div>
            {/* Only show nav if not viewing all */}
            {pageSize !== 0 && totalPages > 1 && (
                <div className="flex items-center gap-1">
                    <button
                        onClick={() => setCurrentPage(1)}
                        disabled={currentPage === 1}
                        className="px-2 py-0.5 text-xs bg-slate-700 hover:bg-slate-600 disabled:opacity-50 disabled:cursor-not-allowed rounded"
                    >
                        ⏮
                    </button>
                    <button
                        onClick={() => setCurrentPage(p => Math.max(1, p - 1))}
                        disabled={currentPage === 1}
                        className="px-2 py-0.5 text-xs bg-slate-700 hover:bg-slate-600 disabled:opacity-50 disabled:cursor-not-allowed rounded"
                    >
                        ←
                    </button>
                    <span className="px-2 py-0.5 text-xs text-white bg-blue-600/30 rounded border border-blue-500/40">
                        {currentPage} / {totalPages}
                    </span>
                    <button
                        onClick={() => setCurrentPage(p => Math.min(totalPages, p + 1))}
                        disabled={currentPage >= totalPages}
                        className="px-2 py-0.5 text-xs bg-slate-700 hover:bg-slate-600 disabled:opacity-50 disabled:cursor-not-allowed rounded"
                    >
                        →
                    </button>
                    <button
                        onClick={() => setCurrentPage(totalPages)}
                        disabled={currentPage >= totalPages}
                        className="px-2 py-0.5 text-xs bg-slate-700 hover:bg-slate-600 disabled:opacity-50 disabled:cursor-not-allowed rounded"
                    >
                        ⏭
                    </button>
                </div>
            )}
        </div>
    );
}
