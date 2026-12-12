import type { ReviewSourceSelectorValue } from '../types';
import { useResultsView } from '../resultsViewContext';

export function PostRfAntibodyBar() {
    const {
        rfReviewSet,
        isPostRFantibodyReview,
        reviewSelectionRequired,
        activeReviewSourceSelection,
        applySavedReviewFilterSet,
        clearReviewSourceSelection,
        handleReviewSourceSelectionChange,
        rfRawCount,
        rfFilteredCount,
        savedReviewFilterSets,
        loadedSavedReviewFilterSet,
    } = useResultsView();
    if (!isPostRFantibodyReview) return null;
    return (
        <div className="border-b border-slate-800/80 px-6 py-3">
            <div className="flex flex-wrap items-center gap-3">
                <span className="text-xs text-slate-400">Review source</span>
                <select
                    value={activeReviewSourceSelection}
                    onChange={(event) => handleReviewSourceSelectionChange(event.target.value as ReviewSourceSelectorValue)}
                    className="min-w-[280px] rounded-lg border border-slate-700 bg-slate-900/70 px-3 py-2 text-xs text-slate-100 outline-none"
                >
                    <option value="">Select review source...</option>
                    <option value="live:filtered">Live screened ({rfFilteredCount.toLocaleString()})</option>
                    <option value="live:raw">Live raw ({rfRawCount.toLocaleString()})</option>
                    {savedReviewFilterSets.length > 0 && (
                        <optgroup label="Saved datasets">
                            {savedReviewFilterSets.map((filterSet) => (
                                <option key={filterSet.id} value={`saved:${filterSet.id}`}>
                                    {filterSet.name} ({filterSet.design_ids?.length ?? filterSet.visible_count ?? 0})
                                </option>
                            ))}
                        </optgroup>
                    )}
                </select>
                {!!activeReviewSourceSelection && (
                    <button
                        type="button"
                        onClick={clearReviewSourceSelection}
                        className="rounded-lg border border-slate-700 bg-slate-900/70 px-3 py-2 text-xs text-slate-200 transition-colors hover:border-slate-600"
                    >
                        Clear
                    </button>
                )}
                <span className="text-xs text-slate-500">
                    {reviewSelectionRequired
                        ? 'Select a live review set or saved dataset to render the cached RF review data.'
                        : loadedSavedReviewFilterSet
                            ? `Viewing '${loadedSavedReviewFilterSet.name}' on ${rfReviewSet === 'filtered' ? 'screened' : 'raw'} RF backbones.`
                            : rfReviewSet === 'filtered'
                                ? 'Viewing the live screened RF backbones.'
                                : 'Viewing the live raw RF backbones.'}
                </span>
            </div>
            {savedReviewFilterSets.length > 0 && (
                <div className="mt-3 flex flex-wrap gap-2">
                    {savedReviewFilterSets.map((filterSet) => (
                        <button
                            key={filterSet.id}
                            type="button"
                            onClick={() => applySavedReviewFilterSet(filterSet)}
                            className={`rounded-full border px-3 py-1 text-[11px] transition-colors ${loadedSavedReviewFilterSet?.id === filterSet.id
                                ? 'border-sky-500/40 bg-sky-500/15 text-sky-100'
                                : 'border-slate-700 bg-slate-900/70 text-slate-300 hover:border-slate-600 hover:text-slate-100'
                                }`}
                        >
                            {filterSet.name}
                            {filterSet.visible_count != null ? ` (${filterSet.visible_count})` : ''}
                        </button>
                    ))}
                </div>
            )}
        </div>
    );
}
