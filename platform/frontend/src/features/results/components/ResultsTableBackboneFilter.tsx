import { formatMetricRange } from '../metricHelpers';
import { useResultsView } from '../resultsViewContext';

export function ResultsTableBackboneFilter() {
    const {
        selectedBackboneId,
        setSelectedBackboneId,
        isPostRFantibodyReview,
        backboneFilterApplies,
        reviewBackboneRows,
        reviewBackboneTotal,
        selectedReviewBackbone,
    } = useResultsView();
    if (!(reviewBackboneRows.length > 0 && backboneFilterApplies)) return null;
    return (
        <div className="mb-4 p-3 bg-slate-800/50 rounded-xl border border-slate-700/50">
            <div className="flex flex-col gap-3 lg:flex-row lg:items-start lg:justify-between">
                <div>
                    <div className="text-xs font-medium text-slate-200">
                        {isPostRFantibodyReview ? 'Backbone families' : 'Backbone'}
                    </div>
                    <div className="mt-2 flex flex-wrap gap-2 text-[11px]">
                        <span className={`rounded-full border px-2 py-1 ${selectedBackboneId == null ? 'border-blue-500/40 bg-blue-500/15 text-blue-100' : 'border-slate-700 bg-slate-900/70 text-slate-400'}`}>
                            All {reviewBackboneTotal}
                        </span>
                    {selectedReviewBackbone && (
                        <span className="rounded-full border border-emerald-500/30 bg-emerald-500/10 px-2 py-1 text-emerald-100">
                            ID {selectedReviewBackbone.id} | {selectedReviewBackbone.count} in current set
                        </span>
                    )}
                        {isPostRFantibodyReview && selectedReviewBackbone && (
                            <span className="rounded-full border border-slate-700 bg-slate-900/70 px-2 py-1 text-slate-300">
                                S {selectedReviewBackbone.filteredCount ?? selectedReviewBackbone.candidateCount ?? 0} | R {selectedReviewBackbone.rawCount ?? 0}
                            </span>
                        )}
                    </div>
                    {selectedReviewBackbone && (
                        <div className="mt-2 flex flex-wrap gap-x-4 gap-y-1 text-[11px] text-slate-300">
                            <span>
                                <span className="text-slate-500">Avg Any</span>{' '}
                                {formatMetricRange(
                                    selectedReviewBackbone.avgTargetContacts,
                                    selectedReviewBackbone.minTargetContacts,
                                    selectedReviewBackbone.maxTargetContacts,
                                    1,
                                )}
                            </span>
                            <span>
                                <span className="text-slate-500">Avg Epi</span>{' '}
                                {formatMetricRange(
                                    selectedReviewBackbone.avgEpitopeContacts,
                                    selectedReviewBackbone.minEpitopeContacts,
                                    selectedReviewBackbone.maxEpitopeContacts,
                                    1,
                                )}
                            </span>
                            <span>
                                <span className="text-slate-500">Avg Epi Dist</span>{' '}
                                {formatMetricRange(
                                    selectedReviewBackbone.avgEpitopeDistance,
                                    selectedReviewBackbone.minEpitopeDistance,
                                    selectedReviewBackbone.maxEpitopeDistance,
                                    1,
                                    ' Å',
                                )}
                            </span>
                        </div>
                    )}
                </div>
                {isPostRFantibodyReview && (
                    <div className="text-[11px] text-slate-400">
                        Screened / raw counts come from the paused stage gate payload.
                    </div>
                )}
            </div>
            <div className="mt-3 grid max-h-64 grid-cols-1 gap-2 overflow-y-auto pr-1 sm:grid-cols-2 lg:grid-cols-3 xl:grid-cols-4 2xl:grid-cols-5">
                <button
                    onClick={() => setSelectedBackboneId(null)}
                    className={`rounded-xl border px-3 py-2 text-left transition-colors ${selectedBackboneId === null
                        ? 'border-blue-500/40 bg-blue-500/15 text-blue-100'
                        : 'border-slate-700 bg-slate-900/60 text-slate-300 hover:border-slate-600 hover:bg-slate-800/70'
                        }`}
                >
                    <div className="flex items-center justify-between gap-2">
                        <span className="text-xs font-semibold uppercase tracking-wider">All</span>
                        <span className="rounded-full bg-slate-950/80 px-2 py-0.5 text-[10px] font-medium text-slate-300">
                            {reviewBackboneTotal}
                        </span>
                    </div>
                    <div className="mt-1 text-[11px] text-slate-400">
                        Entire current review set
                    </div>
                </button>
                {reviewBackboneRows.map((row) => (
                    <button
                        key={row.id}
                        onClick={() => setSelectedBackboneId(row.id)}
                        className={`rounded-xl border px-3 py-3 text-left transition-colors ${selectedBackboneId === row.id
                            ? 'border-emerald-500/40 bg-emerald-500/15 text-emerald-100 shadow-sm shadow-emerald-950/30'
                            : 'border-slate-700 bg-slate-900/60 text-slate-300 hover:border-slate-600 hover:bg-slate-800/70'
                            }`}
                        title={
                            row.representative?.name
                                ? `Representative: ${row.representative.name} | Avg Any: ${formatMetricRange(row.avgTargetContacts, row.minTargetContacts, row.maxTargetContacts, 1)} | Avg Epi: ${formatMetricRange(row.avgEpitopeContacts, row.minEpitopeContacts, row.maxEpitopeContacts, 1)}`
                                : `Avg Any: ${formatMetricRange(row.avgTargetContacts, row.minTargetContacts, row.maxTargetContacts, 1)} | Avg Epi: ${formatMetricRange(row.avgEpitopeContacts, row.minEpitopeContacts, row.maxEpitopeContacts, 1)}`
                        }
                    >
                        <div className="flex items-start justify-between gap-3">
                            <div>
                                <div className="text-sm font-semibold text-slate-100">
                                    ID {row.id}
                                </div>
                                <div className="mt-1 text-[11px] text-slate-400">
                                    {row.count} in current set
                                </div>
                            </div>
                            <span className="rounded-full bg-slate-950/80 px-2 py-0.5 text-[10px] font-medium text-slate-300">
                                {row.count}
                            </span>
                        </div>
                        {isPostRFantibodyReview && (
                            <div className="mt-3 space-y-2">
                                <div className="text-[10px] text-slate-400">
                                    S {row.filteredCount ?? row.candidateCount ?? 0}
                                    {row.rawCount != null ? ` | R ${row.rawCount}` : ''}
                                </div>
                                <div className="grid gap-1.5 text-[11px]">
                                    <div className="flex items-center justify-between gap-3">
                                        <span className="text-slate-500">Avg Any</span>
                                        <span className="font-mono text-emerald-200">
                                            {formatMetricRange(row.avgTargetContacts, row.minTargetContacts, row.maxTargetContacts, 1)}
                                        </span>
                                    </div>
                                    <div className="flex items-center justify-between gap-3">
                                        <span className="text-slate-500">Avg Epi</span>
                                        <span className="font-mono text-cyan-200">
                                            {formatMetricRange(row.avgEpitopeContacts, row.minEpitopeContacts, row.maxEpitopeContacts, 1)}
                                        </span>
                                    </div>
                                    <div className="flex items-center justify-between gap-3">
                                        <span className="text-slate-500">Avg Epi Dist</span>
                                        <span className="font-mono text-amber-200">
                                            {formatMetricRange(row.avgEpitopeDistance, row.minEpitopeDistance, row.maxEpitopeDistance, 1, ' Å')}
                                        </span>
                                    </div>
                                </div>
                            </div>
                        )}
                        {!isPostRFantibodyReview && (
                            <div className="mt-2 text-[10px] text-slate-500">
                                pLDDT {row.avgPlddt ?? '—'}
                                {row.avgH3 != null ? ` | H3 ${row.avgH3}` : ''}
                            </div>
                        )}
                    </button>
                ))}
            </div>
        </div>
    );
}
