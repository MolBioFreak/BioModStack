import { predictionJobLabel } from '../../../lib/designFriendlyLabel';
import { NativeScalarControls } from '../../../components/predictionScalarEvidence';
import { getDefaultSortDirection } from '../reviewSortFilterHelpers';
import { useResultsView } from '../resultsViewContext';

export function ResultsTableQualityFilters() {
    const {
        queryClient,
        selectedDesignIds,
        iterationMessage,
        nativeQuery,
        setNativeQuery,
        nativeRetryFilters,
        setNativeRetryFilters,
        nativeExportScope,
        setNativeExportScope,
        currentPage,
        setCurrentPage,
        topSelectionCount,
        setTopSelectionCount,
        savedFilterSetName,
        setSavedFilterSetName,
        appliedSavedFilterSetId,
        setAppliedSavedFilterSetId,
        filterDraft,
        setFilterDraft,
        updateFilterDraft,
        applyDraftFilters,
        filterDraftDirty,
        handleDraftFilterKeyDown,
        isPostRFantibodyReview,
        nativeResultsAvailable,
        nativeResults,
        designsError,
        tableReviewCapabilities,
        availableSortOptions,
        showingPreviousPage,
        refetchDesigns,
        applySavedReviewFilterSet,
        clearRfaFilters,
        jobsById,
        savedReviewFilterSets,
        appliedSavedReviewFilterSet,
        selectVisibleDesigns,
        selectAllFilteredDesigns,
        selectTopRankedDesigns,
        nativeExportMutation,
        nativeReadChanged,
        totalDesigns,
        tableDesigns,
        predictionDataTable,
        tableHasNativeConfidence,
        nativeEnvelope,
        nativeMatchingIds,
        saveFilterSetMutation,
        rfMetricLabels,
        selectedDesignSource,
    } = useResultsView();
    return (
        <div className="mb-4 p-3 bg-slate-800/50 rounded-xl border border-slate-700/50">
            {nativeResults && <>
                {iterationMessage && <p role="status">{iterationMessage.text}</p>}
                {designsError && <p role="status">Scalar read failed; any displayed rows are the previous successfully loaded page, not the requested page. Selected IDs and independent Structure/Charts remain available. Refresh to retry.</p>}
                {showingPreviousPage && !designsError && <p role="status">Loading requested page; showing the previous page meanwhile.</p>}
                {nativeReadChanged && <p role="status">Population or scalar evidence changed since the preceding read. These pages are not a snapshot; refresh or export in one read.</p>}
                {nativeRetryFilters && <p role="status">Retrying the original live scope, not the saved subset.</p>}
                {appliedSavedReviewFilterSet?.filter_state.native_snapshot?.partial && <p role="status">
                    Partial snapshot: only received identities are shown; {appliedSavedReviewFilterSet.filter_state.native_snapshot.unread_ids.length} unread and {appliedSavedReviewFilterSet.filter_state.native_snapshot.unresolved_ids.length} unresolved identities at save. Read identity: {appliedSavedReviewFilterSet.filter_state.native_snapshot.read_identity}.
                    {appliedSavedReviewFilterSet.filter_state.native_snapshot.transport_error && <> Page transport failed: {appliedSavedReviewFilterSet.filter_state.native_snapshot.transport_error}. The saved subset contains the last received page, not a complete matching read; counts and read identity above belong to that preceding read.</>}
                    <button onClick={() => {
                        const snapshot = appliedSavedReviewFilterSet.filter_state.native_snapshot!;
                        setNativeRetryFilters(snapshot.retry_filters); setNativeQuery(snapshot.retry_filters.native ?? {});
                        setAppliedSavedFilterSetId(null); setCurrentPage(1);
                        queryClient.invalidateQueries({queryKey: ['designs']});
                    }}>Retry original live scope</button>
                </p>}
                <NativeScalarControls query={nativeQuery!} result={nativeEnvelope} jobLabel={id => { const job = jobsById.get(id); return job ? predictionDataTable ? predictionJobLabel(job) : job.name : undefined; }} onChange={query => {setNativeQuery(query); setCurrentPage(1);}} />
                <div className="mt-2 flex flex-wrap gap-2 text-xs">
                    <button onClick={selectVisibleDesigns}>Select visible</button>
                    <button onClick={selectAllFilteredDesigns}>Select all matching</button>
                    <input aria-label="Native Top N" className="w-16 bg-slate-900" value={topSelectionCount} onChange={e => setTopSelectionCount(e.target.value)} />
                    <button onClick={selectTopRankedDesigns}>Top N in chosen cohort</button>
                    <span>{selectedDesignIds.length} selected · {selectedDesignIds.filter(id => !nativeMatchingIds.has(id)).length} outside current matches</span>
                    <select aria-label="Scalar export scope" className="bg-slate-900" value={nativeExportScope} onChange={e => setNativeExportScope(e.target.value as typeof nativeExportScope)}>
                        <option value="matching">Matching scalar rows</option><option value="selected">Explicit selection (including off-page)</option><option value="population">All in job/model population</option>
                    </select>
                    <button onClick={() => nativeExportMutation.mutate('csv')}>Scalar CSV</button>
                    <button onClick={() => nativeExportMutation.mutate('json')}>Scalar JSON</button>
                    <button onClick={() => refetchDesigns()}>Refresh scalar read</button>
                    <input aria-label="Native dataset name" className="bg-slate-900" placeholder="Dataset name" value={savedFilterSetName} onChange={e => setSavedFilterSetName(e.target.value)} />
                    <button onClick={() => saveFilterSetMutation.mutate()}>Save matching dataset</button>
                    <select aria-label="Saved native dataset" className="bg-slate-900" value={appliedSavedFilterSetId ?? ''} onChange={e => {
                        const saved = savedReviewFilterSets.find(item => item.id === e.target.value);
                        if (saved) applySavedReviewFilterSet(saved); else {setAppliedSavedFilterSetId(null); setNativeRetryFilters(null); setCurrentPage(1);}
                    }}>
                        <option value="">Live population</option>
                        {savedReviewFilterSets.map(saved => <option key={saved.id} value={saved.id}>{saved.name}{saved.filter_state.native_snapshot?.partial ? ' (partial snapshot)' : ''}{saved.filter_state.native == null ? ' (legacy filters)' : ''}</option>)}
                    </select>
                </div>
            </>}
            {!nativeResults && tableHasNativeConfidence && <p className="mb-3 text-xs text-[var(--text-secondary)]">Legacy saved filters use stored scores, not native confidence. {nativeResultsAvailable && <button onClick={() => {setNativeQuery({}); setCurrentPage(1);}}>Use native controls (clear legacy interpretation)</button>}</p>}
            <div className={nativeResults ? 'hidden' : 'flex items-center gap-4 flex-wrap'}>
                <label className="flex items-center gap-2">
                    <span className="text-xs text-slate-500">Sort by</span>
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
                        className="rounded border border-slate-700 bg-slate-800 px-2 py-1 text-xs text-slate-200"
                    >
                        {availableSortOptions.map((option) => (
                            <option key={option.value} value={option.value}>{tableHasNativeConfidence && ['plddt_overall', 'ptm', 'iptm'].includes(option.value) ? `Legacy ${option.label}` : option.label}</option>
                        ))}
                    </select>
                </label>
                <button
                    type="button"
                    onClick={() => updateFilterDraft('sortDir', filterDraft.sortDir === 'asc' ? 'desc' : 'asc')}
                    className="rounded border border-slate-700 bg-slate-800 px-2 py-1 text-xs text-slate-300"
                >
                    {filterDraft.sortDir === 'asc' ? 'Asc ↑' : 'Desc ↓'}
                </button>
                <div className="flex items-center gap-2">
                    <span className="text-xs text-slate-500">{isPostRFantibodyReview ? 'RF pLDDT ≥' : tableHasNativeConfidence ? 'Legacy pLDDT ≥' : 'pLDDT ≥'}</span>
                    <input
                        type="range"
                        min="0"
                        max="100"
                        value={filterDraft.plddtMin}
                        onChange={(e) => updateFilterDraft('plddtMin', Number(e.target.value))}
                        className="w-24 h-1 bg-slate-700 rounded-lg appearance-none cursor-pointer accent-blue-500"
                    />
                    <span className="text-xs text-blue-400 font-mono w-8">{filterDraft.plddtMin}</span>
                </div>
                {tableReviewCapabilities.interface && (
                    <>
                <div className="flex items-center gap-2">
                    <span className="text-xs text-slate-500">{tableHasNativeConfidence ? 'Legacy iPTM ≥' : 'iPTM ≥'}</span>
                    <input
                        type="range"
                        min="0"
                        max="1"
                        step="0.05"
                        value={filterDraft.iptmMin}
                        onChange={(e) => updateFilterDraft('iptmMin', Number(e.target.value))}
                        className="w-24 h-1 bg-slate-700 rounded-lg appearance-none cursor-pointer accent-emerald-500"
                    />
                    <span className="text-xs text-emerald-400 font-mono w-8">{filterDraft.iptmMin.toFixed(2)}</span>
                </div>
                <div className="flex items-center gap-2">
                    <span className="text-xs text-slate-500">ipSAE ≥</span>
                    <input
                        type="range"
                        min="0"
                        max="1"
                        step="0.05"
                        value={filterDraft.ipsaeMin}
                        onChange={(e) => updateFilterDraft('ipsaeMin', Number(e.target.value))}
                        className="w-24 h-1 bg-slate-700 rounded-lg appearance-none cursor-pointer accent-cyan-500"
                    />
                    <span className="text-xs text-cyan-400 font-mono w-8">{filterDraft.ipsaeMin.toFixed(2)}</span>
                </div>
                <div className="flex items-center gap-2">
                    <span className="text-xs text-slate-500">Contacts ≥</span>
                    <input
                        type="range"
                        min="0"
                        max="20"
                        value={filterDraft.contactsMin}
                        onChange={(e) => updateFilterDraft('contactsMin', Number(e.target.value))}
                        className="w-24 h-1 bg-slate-700 rounded-lg appearance-none cursor-pointer accent-amber-500"
                    />
                    <span className="text-xs text-amber-400 font-mono w-8">{filterDraft.contactsMin}</span>
                </div>
                <div className="flex items-center gap-2">
                    <span className="text-xs text-slate-500">Any Tgt Cts ≥</span>
                    <input
                        type="range"
                        min="0"
                        max="80"
                        value={filterDraft.targetContactsMin}
                        onChange={(e) => updateFilterDraft('targetContactsMin', Number(e.target.value))}
                        className="w-24 h-1 bg-slate-700 rounded-lg appearance-none cursor-pointer accent-lime-500"
                    />
                    <span className="text-xs text-lime-400 font-mono w-8">{filterDraft.targetContactsMin}</span>
                </div>
                <div className="flex items-center gap-2">
                    <span className="text-xs text-slate-500" title="Maximum nearest CA distance from the binder to the selected epitope residues">Epi Dist ≤</span>
                    <input
                        type="number"
                        min="0"
                        step="0.5"
                        value={filterDraft.epitopeMaxDist}
                        onChange={(e) => updateFilterDraft('epitopeMaxDist', e.target.value)}
                        onKeyDown={handleDraftFilterKeyDown}
                        placeholder="max (Å)"
                        className="w-16 bg-slate-800 border border-slate-700 rounded px-2 py-1 text-xs text-slate-200 font-mono"
                    />
                </div>
                <div className="flex items-center gap-2">
                    <span className="text-xs text-slate-500" title="Maximum nearest CA distance from the binder to unknown target residue">Any-Tgt Dist ≤</span>
                    <input
                        type="number"
                        min="0"
                        step="0.5"
                        value={filterDraft.targetMaxDist}
                        onChange={(e) => updateFilterDraft('targetMaxDist', e.target.value)}
                        onKeyDown={handleDraftFilterKeyDown}
                        placeholder="max (Å)"
                        className="w-16 bg-slate-800 border border-slate-700 rounded px-2 py-1 text-xs text-slate-200 font-mono"
                    />
                </div>
                    </>
                )}
                {tableReviewCapabilities.antibody && (
                    <>
                <div className="flex items-center gap-2">
                    <span className="text-xs text-slate-500">Size</span>
                    <input
                        type="number"
                        min="0"
                        step="1"
                        value={filterDraft.binderSizeMin}
                        onChange={(e) => updateFilterDraft('binderSizeMin', e.target.value)}
                        onKeyDown={handleDraftFilterKeyDown}
                        placeholder="min"
                        className="w-16 bg-slate-800 border border-slate-700 rounded px-2 py-1 text-xs text-slate-200 font-mono"
                    />
                    <span className="text-xs text-slate-500">–</span>
                    <input
                        type="number"
                        min="0"
                        step="1"
                        value={filterDraft.binderSizeMax}
                        onChange={(e) => updateFilterDraft('binderSizeMax', e.target.value)}
                        onKeyDown={handleDraftFilterKeyDown}
                        placeholder="max"
                        className="w-16 bg-slate-800 border border-slate-700 rounded px-2 py-1 text-xs text-slate-200 font-mono"
                    />
                </div>
                <div className="flex items-center gap-2">
                    <span className="text-xs text-slate-500">H1</span>
                    <input
                        type="number"
                        min="0"
                        step="1"
                        value={filterDraft.cdrH1Min}
                        onChange={(e) => updateFilterDraft('cdrH1Min', e.target.value)}
                        onKeyDown={handleDraftFilterKeyDown}
                        placeholder="min"
                        className="w-14 bg-slate-800 border border-slate-700 rounded px-2 py-1 text-xs text-slate-200 font-mono"
                    />
                    <span className="text-xs text-slate-500">–</span>
                    <input
                        type="number"
                        min="0"
                        step="1"
                        value={filterDraft.cdrH1Max}
                        onChange={(e) => updateFilterDraft('cdrH1Max', e.target.value)}
                        onKeyDown={handleDraftFilterKeyDown}
                        placeholder="max"
                        className="w-14 bg-slate-800 border border-slate-700 rounded px-2 py-1 text-xs text-slate-200 font-mono"
                    />
                </div>
                <div className="flex items-center gap-2">
                    <span className="text-xs text-slate-500">H2</span>
                    <input
                        type="number"
                        min="0"
                        step="1"
                        value={filterDraft.cdrH2Min}
                        onChange={(e) => updateFilterDraft('cdrH2Min', e.target.value)}
                        onKeyDown={handleDraftFilterKeyDown}
                        placeholder="min"
                        className="w-14 bg-slate-800 border border-slate-700 rounded px-2 py-1 text-xs text-slate-200 font-mono"
                    />
                    <span className="text-xs text-slate-500">–</span>
                    <input
                        type="number"
                        min="0"
                        step="1"
                        value={filterDraft.cdrH2Max}
                        onChange={(e) => updateFilterDraft('cdrH2Max', e.target.value)}
                        onKeyDown={handleDraftFilterKeyDown}
                        placeholder="max"
                        className="w-14 bg-slate-800 border border-slate-700 rounded px-2 py-1 text-xs text-slate-200 font-mono"
                    />
                </div>
                <div className="flex items-center gap-2">
                    <span className="text-xs text-slate-500">H3</span>
                    <input
                        type="number"
                        min="0"
                        step="1"
                        value={filterDraft.cdrH3Min}
                        onChange={(e) => updateFilterDraft('cdrH3Min', e.target.value)}
                        onKeyDown={handleDraftFilterKeyDown}
                        placeholder="min"
                        className="w-14 bg-slate-800 border border-slate-700 rounded px-2 py-1 text-xs text-slate-200 font-mono"
                    />
                    <span className="text-xs text-slate-500">–</span>
                    <input
                        type="number"
                        min="0"
                        step="1"
                        value={filterDraft.cdrH3Max}
                        onChange={(e) => updateFilterDraft('cdrH3Max', e.target.value)}
                        onKeyDown={handleDraftFilterKeyDown}
                        placeholder="max"
                        className="w-14 bg-slate-800 border border-slate-700 rounded px-2 py-1 text-xs text-slate-200 font-mono"
                    />
                </div>
                    </>
                )}
                <div className="flex items-center gap-2">
                    <span className="text-xs text-slate-500">RoG</span>
                    <input
                        type="number"
                        min="0"
                        step="0.1"
                        value={filterDraft.rogMin}
                        onChange={(e) => updateFilterDraft('rogMin', e.target.value)}
                        onKeyDown={handleDraftFilterKeyDown}
                        placeholder="min"
                        className="w-16 bg-slate-800 border border-slate-700 rounded px-2 py-1 text-xs text-slate-200 font-mono"
                    />
                    <span className="text-xs text-slate-500">–</span>
                    <input
                        type="number"
                        min="0"
                        step="0.1"
                        value={filterDraft.rogMax}
                        onChange={(e) => updateFilterDraft('rogMax', e.target.value)}
                        onKeyDown={handleDraftFilterKeyDown}
                        placeholder="max"
                        className="w-16 bg-slate-800 border border-slate-700 rounded px-2 py-1 text-xs text-slate-200 font-mono"
                    />
                </div>
                <div className="flex items-center gap-2">
                    <span className="text-xs text-slate-500">RFD RoG</span>
                    <input
                        type="number"
                        min="0"
                        step="0.1"
                        value={filterDraft.rfdRogMin}
                        onChange={(e) => updateFilterDraft('rfdRogMin', e.target.value)}
                        onKeyDown={handleDraftFilterKeyDown}
                        placeholder="min"
                        className="w-16 bg-slate-800 border border-slate-700 rounded px-2 py-1 text-xs text-slate-200 font-mono"
                    />
                    <span className="text-xs text-slate-500">–</span>
                    <input
                        type="number"
                        min="0"
                        step="0.1"
                        value={filterDraft.rfdRogMax}
                        onChange={(e) => updateFilterDraft('rfdRogMax', e.target.value)}
                        onKeyDown={handleDraftFilterKeyDown}
                        placeholder="max"
                        className="w-16 bg-slate-800 border border-slate-700 rounded px-2 py-1 text-xs text-slate-200 font-mono"
                    />
                </div>
                <button
                    type="button"
                    onClick={applyDraftFilters}
                    disabled={!filterDraftDirty}
                    className={`rounded border px-2 py-1 text-xs transition-colors ${filterDraftDirty ? 'border-blue-500/50 bg-blue-500/10 text-blue-200 hover:bg-blue-500/20' : 'border-slate-700 bg-slate-800 text-slate-500'}`}
                >
                    Apply Filters
                </button>
                <button
                    type="button"
                    onClick={clearRfaFilters}
                    className="rounded border border-slate-700 bg-slate-800 px-2 py-1 text-xs text-slate-300"
                >
                    Clear Filters
                </button>
                <span className="text-xs text-slate-500 ml-auto">
                    Page {currentPage} • Showing {tableDesigns.length} of {totalDesigns.toLocaleString()} designs
                </span>
            </div>
            <div className="mt-2 text-[11px] text-slate-500">
                {selectedDesignSource === 'rfantibody'
                    ? `RF lens: ${rfMetricLabels.short}. Toggle loop/whole-antibody in review.`
                    : predictionDataTable ? 'Native confidence scores; original identities remain in row details.' : 'Any-Target uses whole target; Epitope uses selected residues.'}
            </div>
        </div>
    );
}
