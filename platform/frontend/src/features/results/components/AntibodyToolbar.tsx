import type { Design, RfScreeningScope } from '../../../lib/api';
import { getOutputSourceBadgeClass, getOutputSourceLabel } from '../../../components/designOutputSource';
import { OUTPUT_SOURCE_FILTER_ORDER, RF_SCOPE_LABELS, SCOPED_OUTPUT_SOURCE_FILTERS } from '../constants';
import { getDesignSelectorMetricLabel, getFriendlyDesignName } from '../metricHelpers';
import { getDefaultSortDirection } from '../reviewSortFilterHelpers';
import { useResultsView } from '../resultsViewContext';

export function AntibodyToolbar({ selectedDesign }: { selectedDesign: Design }) {
    const {
        selectedDesignId,
        selectDesign,
        antibodySourceFilter,
        setAntibodySourceFilter,
        rfMetricScope,
        setRfMetricScope,
        filterDraft,
        setFilterDraft,
        updateFilterDraft,
        applyDraftFilters,
        filterDraftDirty,
        handleDraftFilterKeyDown,
        isPostRFantibodyReview,
        selectedDesignCanRunAntibodyAnalysis,
        availableSortOptions,
        clearRfaFilters,
        tableHasNativeConfidence,
        selectedDesignRfLoopSummary,
        rfMetricLabels,
        antibodyDesignGroups,
        antibodyTabDesigns,
        selectedDesignSource,
    } = useResultsView();
    return (
        <>
            {!selectedDesignCanRunAntibodyAnalysis && (
                <div className="rounded-xl border border-amber-500/30 bg-amber-500/10 p-4 text-sm text-amber-100">
                    Antibody review applies to this result, but the required structure artifact is unavailable. Analysis actions are disabled.
                </div>
            )}
            <div className="rounded-xl border border-slate-700/50 bg-slate-800/40 p-4">
                <div className="flex flex-col gap-4">
                    <div className="flex flex-col gap-3 lg:flex-row lg:items-center lg:justify-between">
                        <div>
                            <div className="text-sm font-semibold text-white">Binder Info Inspector</div>
                            <div className="mt-1 text-xs text-slate-400">
                                Inspect CDR annotation, validation metrics, frustration hotspots, and antibody-specific structure overlays for the selected design.
                            </div>
                        </div>
                        <div className="relative">
                            <select
                                value={selectedDesignId ?? ''}
                                onChange={(e) => selectDesign(e.target.value)}
                                className="appearance-none rounded-lg border border-slate-600/50 bg-slate-700/60 px-3 py-2 pr-8 text-xs text-blue-300 transition-colors hover:bg-slate-600/60 min-w-[280px]"
                            >
                                {SCOPED_OUTPUT_SOURCE_FILTERS
                                    .filter((source) => antibodyDesignGroups[source].length > 0 && (antibodySourceFilter === 'all' || antibodySourceFilter === source))
                                    .map((source) => (
                                        <optgroup key={source} label={`${getOutputSourceLabel(antibodyDesignGroups[source][0])} (${antibodyDesignGroups[source].length})`}>
                                            {antibodyDesignGroups[source].map((d) => (
                                                <option key={d.id} value={d.id}>
                                                    {getFriendlyDesignName(d)}{getDesignSelectorMetricLabel(d) ? ` | ${getDesignSelectorMetricLabel(d)}` : ''}
                                                </option>
                                            ))}
                                        </optgroup>
                                    ))}
                            </select>
                            <div className="pointer-events-none absolute right-2 top-1/2 -translate-y-1/2 text-slate-400 text-xs">▾</div>
                        </div>
                    </div>
                    <div className="flex flex-wrap gap-2">
                        {OUTPUT_SOURCE_FILTER_ORDER.map((source) => {
                            const count = source === 'all' ? antibodyDesignGroups.all.length : antibodyDesignGroups[source].length;
                            if (source !== 'all' && count === 0) return null;
                            const active = antibodySourceFilter === source;
                            return (
                                <button
                                    key={source}
                                    type="button"
                                    onClick={() => setAntibodySourceFilter(source)}
                                    className={`rounded-lg border px-3 py-1.5 text-xs transition-colors ${active ? getOutputSourceBadgeClass(source) : 'border-slate-700 bg-slate-900/50 text-slate-400 hover:border-slate-600'}`}
                                >
                                    {source === 'all' ? 'All Outputs' : getOutputSourceLabel(antibodyDesignGroups[source][0] || selectedDesign || {})} <span className="opacity-70">{count}</span>
                                </button>
                            );
                        })}
                    </div>
                    <div className="text-[11px] text-slate-500">
                        Current set: {antibodyTabDesigns.length} design{antibodyTabDesigns.length === 1 ? '' : 's'}{selectedDesign ? ` • inspecting ${getOutputSourceLabel(selectedDesign)}` : ''}.
                    </div>
                    <div className="flex flex-wrap items-center gap-3 rounded-lg border border-slate-700/50 bg-slate-900/50 p-3">
                            <label className="flex items-center gap-2 text-xs text-slate-400">
                                <span>Sort by</span>
                                <select
                                value={filterDraft.sortField}
                                onChange={(e) => {
                                    const field = e.target.value;
                                    setFilterDraft((current) => ({
                                        ...current,
                                        sortField: field,
                                        sortDir: getDefaultSortDirection(field),
                                    }));
                                }}
                                className="rounded border border-slate-700 bg-slate-950 px-2 py-1 text-xs text-white"
                            >
                                {availableSortOptions.map((option) => (
                                    <option key={option.value} value={option.value}>{tableHasNativeConfidence && ['plddt_overall', 'ptm', 'iptm'].includes(option.value) ? `Legacy ${option.label}` : option.label}</option>
                                ))}
                            </select>
                        </label>
                        <button
                            type="button"
                            onClick={() => updateFilterDraft('sortDir', filterDraft.sortDir === 'asc' ? 'desc' : 'asc')}
                            className="rounded border border-slate-700 bg-slate-950 px-2 py-1 text-xs text-slate-200"
                        >
                            {filterDraft.sortDir === 'asc' ? 'Asc ↑' : 'Desc ↓'}
                        </button>
                        <label className="flex items-center gap-2 text-xs text-slate-400">
                            <span>{isPostRFantibodyReview ? 'CDR Epi Cts ≥' : 'Epi Cts ≥'}</span>
                            <input
                                type="number"
                                min="0"
                                value={filterDraft.contactsMin}
                                onChange={(e) => updateFilterDraft('contactsMin', Number(e.target.value || 0))}
                                onKeyDown={handleDraftFilterKeyDown}
                                className="w-14 rounded border border-slate-700 bg-slate-950 px-2 py-1 font-mono text-xs text-white"
                            />
                        </label>
                        <label className="flex items-center gap-2 text-xs text-slate-400">
                            <span>{isPostRFantibodyReview ? 'CDR Tgt Cts ≥' : 'Any Tgt Cts ≥'}</span>
                            <input
                                type="number"
                                min="0"
                                value={filterDraft.targetContactsMin}
                                onChange={(e) => updateFilterDraft('targetContactsMin', Number(e.target.value || 0))}
                                onKeyDown={handleDraftFilterKeyDown}
                                className="w-14 rounded border border-slate-700 bg-slate-950 px-2 py-1 font-mono text-xs text-white"
                            />
                        </label>
                        <label className="flex items-center gap-2 text-xs text-slate-400">
                            <span>{isPostRFantibodyReview ? 'CDR Epi Dist ≤' : 'Epi Dist ≤'}</span>
                            <input
                                type="number"
                                min="0"
                                step="0.5"
                                value={filterDraft.epitopeMaxDist}
                                onChange={(e) => updateFilterDraft('epitopeMaxDist', e.target.value)}
                                onKeyDown={handleDraftFilterKeyDown}
                                className="w-16 rounded border border-slate-700 bg-slate-950 px-2 py-1 font-mono text-xs text-white"
                            />
                        </label>
                        <label className="flex items-center gap-2 text-xs text-slate-400">
                            <span>{isPostRFantibodyReview ? 'CDR-Tgt Dist ≤' : 'Any-Tgt Dist ≤'}</span>
                            <input
                                type="number"
                                min="0"
                                step="0.5"
                                value={filterDraft.targetMaxDist}
                                onChange={(e) => updateFilterDraft('targetMaxDist', e.target.value)}
                                onKeyDown={handleDraftFilterKeyDown}
                                className="w-16 rounded border border-slate-700 bg-slate-950 px-2 py-1 font-mono text-xs text-white"
                            />
                        </label>
                        <label className="flex items-center gap-2 text-xs text-slate-400">
                            <span>H3</span>
                            <input
                                type="number"
                                min="0"
                                value={filterDraft.cdrH3Min}
                                onChange={(e) => updateFilterDraft('cdrH3Min', e.target.value)}
                                onKeyDown={handleDraftFilterKeyDown}
                                placeholder="min"
                                className="w-14 rounded border border-slate-700 bg-slate-950 px-2 py-1 font-mono text-xs text-white"
                            />
                            <span>–</span>
                            <input
                                type="number"
                                min="0"
                                value={filterDraft.cdrH3Max}
                                onChange={(e) => updateFilterDraft('cdrH3Max', e.target.value)}
                                onKeyDown={handleDraftFilterKeyDown}
                                placeholder="max"
                                className="w-14 rounded border border-slate-700 bg-slate-950 px-2 py-1 font-mono text-xs text-white"
                            />
                        </label>
                        <button
                            type="button"
                            onClick={applyDraftFilters}
                            disabled={!filterDraftDirty}
                            className={`rounded border px-2 py-1 text-xs transition-colors ${filterDraftDirty ? 'border-blue-500/50 bg-blue-500/10 text-blue-200 hover:bg-blue-500/20' : 'border-slate-700 bg-slate-950 text-slate-500'}`}
                        >
                            Apply Filters
                        </button>
                        <button
                            type="button"
                            onClick={clearRfaFilters}
                            className="rounded border border-slate-700 bg-slate-950 px-2 py-1 text-xs text-slate-300"
                        >
                            Clear
                        </button>
                    </div>
                    <div className="text-[11px] text-slate-500">
                        {selectedDesignSource === 'rfantibody'
                            ? `${rfMetricLabels.short} engagement shown. Whole-antibody lens includes framework contacts.`
                            : 'Any-Target: whole target. Epitope: selected residues.'}
                    </div>
                </div>
            </div>

            {selectedDesignSource === 'rfantibody' && (
                <div className="mb-4 rounded-xl border border-violet-500/20 bg-violet-500/5 p-4">
                    <div className="flex flex-wrap items-center justify-between gap-3">
                        <div>
                            <div className="text-[11px] uppercase tracking-wider text-violet-200">RF Screening Lens</div>
                            <div className="mt-1 text-sm text-slate-300">
                                Headline engagement metrics are currently showing <span className="font-semibold text-white">{rfMetricLabels.short}</span>.
                            </div>
                        </div>
                        <div className="inline-flex rounded-lg border border-slate-700/70 bg-slate-950/60 p-1">
                            {(['cdr_loops', 'whole_antibody'] as RfScreeningScope[]).map((scope) => {
                                const active = rfMetricScope === scope;
                                return (
                                    <button
                                        key={scope}
                                        type="button"
                                        onClick={() => setRfMetricScope(scope)}
                                        className={`rounded-md px-3 py-1.5 text-xs transition-colors ${active
                                            ? 'bg-violet-500/20 text-violet-100'
                                            : 'text-slate-400 hover:text-slate-200'}`}
                                    >
                                        {RF_SCOPE_LABELS[scope].short}
                                    </button>
                                );
                            })}
                        </div>
                    </div>
                    {Array.isArray(selectedDesignRfLoopSummary?.redesign_candidate_loops) && selectedDesignRfLoopSummary.redesign_candidate_loops.length > 0 && (
                        <div className="mt-3 text-xs text-amber-200">
                            Suggested redesign loops: {(selectedDesignRfLoopSummary.redesign_candidate_loops as string[]).join(', ')}
                        </div>
                    )}
                </div>
            )}
        </>
    );
}
