import type { AntibodyIterationAction } from '../../../lib/api';
import { ExecutionTargetPicker } from '../../../components/ExecutionTargetPicker';
import { buildAntibodyContinuationParamOverrides } from '../../../components/antibodyContinuationParams.js';
import { MAX_BULK_SELECTION_DESIGNS } from '../constants';
import type { ReviewSourceSelectorValue } from '../types';
import { useResultsView } from '../resultsViewContext';
import { BoltzgenClusterPanel } from './BoltzgenClusterPanel';
import { PipelineOverridesPanel } from './PipelineOverridesPanel';

export function ReviewWorkingSetPanel() {
    const {
        selectedJobId,
        selectedDesignIds,
        iterationMessage,
        setIterationMessage,
        topSelectionCount,
        setTopSelectionCount,
        savedFilterSetName,
        setSavedFilterSetName,
        appliedSavedFilterSetId,
        isPostRFantibodyReview,
        reviewSelectionRequired,
        activeReviewSourceSelection,
        applySavedReviewFilterSet,
        clearReviewSourceSelection,
        handleReviewSourceSelectionChange,
        activeJob,
        isAntibodyContext,
        showReviewWorkingSetPanel,
        rfRawCount,
        rfFilteredCount,
        savedReviewFilterSets,
        pipelineOverrides,
        frustratometerSettings,
        workflowOnlyRefinement,
        showParamOverrides,
        setShowParamOverrides,
        openPipelineReorchestration,
        launchIterationMutation,
        continueProteinLocalReviewMutation,
        frustraLoopTarget,
        setFrustraLoopTarget,
        frustraLoopMutation,
        launchBusy,
        clearSelectedDesigns,
        selectVisibleDesigns,
        bulkSelectionMutation,
        clusterSelectionMutation,
        selectAllFilteredDesigns,
        selectTopRankedDesigns,
        totalDesigns,
        tableDesigns,
        visibleDesignIds,
        allVisibleSelected,
        parsedTopSelectionCount,
        loadedSavedReviewFilterSet,
        loadedSavedDatasetDesignCount,
        canLaunchWorkingSet,
        activeResultSetLabel,
        saveFilterSetMutation,
        deleteFilterSetMutation,
    } = useResultsView();
    if (!showReviewWorkingSetPanel) return null;
    return (
        <div className="mb-4 rounded-xl border border-indigo-500/25 bg-indigo-500/5 p-4">
            <div className="flex flex-col gap-3 lg:flex-row lg:items-center lg:justify-between">
                    <div>
                        <div className="text-sm font-medium text-indigo-100">
                            {isAntibodyContext ? 'Antibody Refinement' : 'Review Working Set'}
                        </div>
                        <p className="mt-1 text-xs text-slate-400">
                            {isAntibodyContext
                                ? 'Promote visible, filtered, or top-ranked outputs into antibody refinement.'
                                : 'Select designs, then continue the paused workflow or optionally analyze them with PyTorch Frustratometer.'}
                        </p>
                    <div className="mt-2 flex flex-wrap items-center gap-2 text-xs">
                        <span className="rounded-full border border-indigo-500/30 bg-slate-900/70 px-2 py-1 text-indigo-100">
                            {selectedDesignIds.length} selected
                        </span>
                        {loadedSavedReviewFilterSet && (
                            <span className="rounded-full border border-sky-500/30 bg-sky-500/10 px-2 py-1 text-sky-100">
                                Loaded dataset '{loadedSavedReviewFilterSet.name}' ({loadedSavedDatasetDesignCount.toLocaleString()} outputs)
                            </span>
                        )}
                        <span className="rounded-full border border-slate-700 bg-slate-900/70 px-2 py-1 text-slate-400">
                            {reviewSelectionRequired && isPostRFantibodyReview
                                ? 'No RF review source selected'
                                : `${tableDesigns.length} visible in ${activeResultSetLabel}`}
                        </span>
                        {loadedSavedReviewFilterSet && (
                            <span className="rounded-full border border-sky-500/30 bg-sky-500/10 px-2 py-1 text-sky-100">
                                Saved dataset
                            </span>
                        )}
                        {loadedSavedReviewFilterSet && selectedDesignIds.length > 0 && (
                            <span className="rounded-full border border-amber-500/30 bg-amber-500/10 px-2 py-1 text-amber-200">
                                Manual selection overrides the loaded dataset at launch
                            </span>
                        )}
                        {isPostRFantibodyReview && (
                            <>
                                <span className={`rounded-full border px-2 py-1 ${activeReviewSourceSelection === 'live:raw' ? 'border-blue-500/30 bg-blue-500/10 text-blue-200' : 'border-slate-700 bg-slate-900/70 text-slate-400'}`}>
                                    Raw {rfRawCount.toLocaleString()}
                                </span>
                                <span className={`rounded-full border px-2 py-1 ${activeReviewSourceSelection === 'live:filtered' ? 'border-emerald-500/30 bg-emerald-500/10 text-emerald-200' : 'border-slate-700 bg-slate-900/70 text-slate-400'}`}>
                                    Screened {rfFilteredCount.toLocaleString()}
                                </span>
                            </>
                        )}
                        {!isPostRFantibodyReview && (
                            <span className="rounded-full border border-slate-700 bg-slate-900/70 px-2 py-1 text-slate-400">
                                {totalDesigns.toLocaleString()} total after filters
                            </span>
                        )}
                        {launchBusy && (
                            <span className="rounded-full border border-amber-500/30 bg-amber-500/10 px-2 py-1 text-amber-200">
                                {continueProteinLocalReviewMutation.isPending
                                    ? 'Continuing protein local redesign...'
                                    : `Launching ${launchIterationMutation.isPending
                                        ? launchIterationMutation.variables?.action
                                        : 'manual_mutagenesis'}...`}
                            </span>
                        )}
                        {bulkSelectionMutation.isPending && (
                            <span className="rounded-full border border-sky-500/30 bg-sky-500/10 px-2 py-1 text-sky-200">
                                Building working set...
                            </span>
                        )}
                        {clusterSelectionMutation.isPending && (
                            <span className="rounded-full border border-amber-500/30 bg-amber-500/10 px-2 py-1 text-amber-200">
                                Building BoltzGen representative set...
                            </span>
                        )}
                    </div>
                    <BoltzgenClusterPanel />
                    <div className="mt-3 flex flex-wrap items-center gap-2">
                        <input
                            type="text"
                            value={savedFilterSetName}
                            onChange={(event) => setSavedFilterSetName(event.target.value)}
                            placeholder="Save current dataset..."
                            className="min-w-[220px] rounded-lg border border-slate-700 bg-slate-900/70 px-3 py-2 text-xs text-slate-100 outline-none placeholder:text-slate-500"
                        />
                        <button
                            type="button"
                            onClick={() => {
                                setIterationMessage(null);
                                saveFilterSetMutation.mutate();
                            }}
                            disabled={!selectedJobId || saveFilterSetMutation.isPending || reviewSelectionRequired}
                            className="rounded-lg border border-indigo-500/40 bg-indigo-500/10 px-3 py-2 text-xs text-indigo-100 transition-colors hover:border-indigo-400 disabled:cursor-not-allowed disabled:opacity-50"
                        >
                            {saveFilterSetMutation.isPending ? 'Saving…' : 'Save Dataset'}
                        </button>
                        {isPostRFantibodyReview && (
                            <>
                                <select
                                    value={activeReviewSourceSelection}
                                    onChange={(event) => handleReviewSourceSelectionChange(event.target.value as ReviewSourceSelectorValue)}
                                    className="min-w-[220px] rounded-lg border border-slate-700 bg-slate-900/70 px-3 py-2 text-xs text-slate-100 outline-none disabled:cursor-not-allowed disabled:opacity-50"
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
                                        className="rounded-lg border border-slate-700 bg-slate-800/80 px-3 py-2 text-xs text-slate-200 transition-colors hover:border-slate-600"
                                    >
                                        Clear Selection
                                    </button>
                                )}
                            </>
                        )}
                    </div>
                    {savedReviewFilterSets.length > 0 && (
                        <div className="mt-3 flex flex-wrap gap-2">
                            {savedReviewFilterSets.map((filterSet) => (
                                <div key={filterSet.id} className="min-w-[220px] rounded-xl border border-slate-700/70 bg-slate-900/65 px-3 py-2 text-xs">
                                    <div className="flex items-start justify-between gap-3">
                                            <div>
                                                <div className="font-medium text-slate-100">{filterSet.name}</div>
                                                <div className="mt-1 flex flex-wrap gap-2 text-[10px] text-slate-400">
                                                    <span>{filterSet.filter_state.rf_review_set === 'raw' ? 'Raw' : 'Screened'}</span>
                                                    {filterSet.filter_state.selected_backbone_id != null && (
                                                        <span>BB {filterSet.filter_state.selected_backbone_id}</span>
                                                    )}
                                                    {filterSet.design_ids?.length ? (
                                                        <span>{filterSet.design_ids.length.toLocaleString()} frozen outputs</span>
                                                    ) : filterSet.visible_count != null && (
                                                        <span>{filterSet.visible_count.toLocaleString()} visible</span>
                                                    )}
                                                </div>
                                            </div>
                                            <div className="flex gap-2">
                                                <button
                                                    type="button"
                                                    onClick={() => applySavedReviewFilterSet(filterSet)}
                                                    className="rounded border border-emerald-500/40 bg-emerald-500/10 px-2 py-1 text-[10px] text-emerald-100"
                                                >
                                                    {appliedSavedFilterSetId === filterSet.id ? 'Loaded' : 'Load Dataset'}
                                                </button>
                                                {isAntibodyContext && (
                                                <button
                                                    type="button"
                                                    onClick={() => openPipelineReorchestration(filterSet)}
                                                    className="rounded border border-indigo-500/40 bg-indigo-500/10 px-2 py-1 text-[10px] text-indigo-100"
                                                >
                                                    Refine Dataset
                                                </button>
                                                )}

                                                <button
                                                    type="button"
                                                    onClick={() => {
                                                        setIterationMessage(null);
                                                    deleteFilterSetMutation.mutate(filterSet.id);
                                                }}
                                                disabled={deleteFilterSetMutation.isPending}
                                                className="rounded border border-slate-700 bg-slate-800 px-2 py-1 text-[10px] text-slate-300 disabled:cursor-not-allowed disabled:opacity-50"
                                            >
                                                Delete
                                            </button>
                                        </div>
                                    </div>
                                </div>
                            ))}
                        </div>
                    )}
                </div>

                <div className="flex flex-wrap gap-2">
                    <button
                        type="button"
                        onClick={selectVisibleDesigns}
                        disabled={visibleDesignIds.length === 0}
                        className="rounded-lg border border-slate-700 bg-slate-800/80 px-3 py-2 text-xs text-slate-200 transition-colors hover:border-slate-600 disabled:cursor-not-allowed disabled:opacity-50"
                    >
                        {allVisibleSelected ? 'Visible Rows Selected' : 'Add Visible Rows'}
                    </button>
                    <button
                        type="button"
                        onClick={selectAllFilteredDesigns}
                        disabled={totalDesigns === 0 || bulkSelectionMutation.isPending}
                        className="rounded-lg border border-slate-700 bg-slate-800/80 px-3 py-2 text-xs text-slate-200 transition-colors hover:border-slate-600 disabled:cursor-not-allowed disabled:opacity-50"
                    >
                        Select All Filtered
                    </button>
                    <div className="flex items-center gap-2 rounded-lg border border-slate-700 bg-slate-900/70 px-2 py-1.5">
                        <input
                            type="number"
                            min={1}
                            max={MAX_BULK_SELECTION_DESIGNS}
                            value={topSelectionCount}
                            onChange={(event) => setTopSelectionCount(event.target.value)}
                            className="w-16 rounded border border-slate-700 bg-slate-950 px-2 py-1 text-xs text-slate-100 outline-none"
                        />
                        <button
                            type="button"
                            onClick={selectTopRankedDesigns}
                            disabled={totalDesigns === 0 || bulkSelectionMutation.isPending || parsedTopSelectionCount < 1}
                            className="text-xs font-medium text-slate-200 transition-colors hover:text-white disabled:cursor-not-allowed disabled:opacity-50"
                        >
                            Select Top N
                        </button>
                    </div>
                    <button
                        type="button"
                        onClick={clearSelectedDesigns}
                        disabled={selectedDesignIds.length === 0}
                        className="rounded-lg border border-slate-700 bg-slate-800/80 px-3 py-2 text-xs text-slate-200 transition-colors hover:border-slate-600 disabled:cursor-not-allowed disabled:opacity-50"
                    >
                        Clear
                    </button>
                    {isAntibodyContext ? (
                        <button
                            type="button"
                            onClick={() => openPipelineReorchestration()}
                            disabled={!canLaunchWorkingSet}
                            className="flex items-center gap-1.5 rounded-lg border border-indigo-500/60 bg-indigo-500/20 px-4 py-2 text-xs font-semibold text-indigo-100 transition-colors hover:border-indigo-400 hover:bg-indigo-500/30 disabled:cursor-not-allowed disabled:opacity-50 shadow-sm shadow-indigo-900/20"
                            title={selectedDesignIds.length > 0
                                ? 'Open the antibody refinement workflow using the highlighted outputs as the locked input set.'
                                : loadedSavedReviewFilterSet
                                    ? `Open antibody refinement from the loaded saved dataset '${loadedSavedReviewFilterSet.name}'.`
                                    : 'Load a saved dataset or select outputs before opening antibody refinement.'}
                        >
                            Open Antibody Refinement
                        </button>
                    ) : (
                        <button
                            type="button"
                            onClick={() => continueProteinLocalReviewMutation.mutate()}
                            disabled={!canLaunchWorkingSet || continueProteinLocalReviewMutation.isPending}
                            className="flex items-center gap-1.5 rounded-lg border border-emerald-500/60 bg-emerald-500/20 px-4 py-2 text-xs font-semibold text-emerald-100 transition-colors hover:border-emerald-400 hover:bg-emerald-500/30 disabled:cursor-not-allowed disabled:opacity-50 shadow-sm shadow-emerald-900/20"
                            title={selectedDesignIds.length > 0
                                ? 'Continue the paused Protein Local Redesign workflow from the highlighted outputs.'
                                : loadedSavedReviewFilterSet
                                    ? `Continue from the loaded saved dataset '${loadedSavedReviewFilterSet.name}'.`
                                    : 'Load a saved dataset or select outputs before continuing.'}
                        >
                            Continue Workflow
                        </button>
                    )}
                    {!isAntibodyContext && activeJob?.awaiting_stage === 'post_structure_validation' && (
                        <><ExecutionTargetPicker value={frustraLoopTarget ?? ''} onChange={setFrustraLoopTarget} disabled={frustraLoopMutation.isPending} />
                        <button
                            type="button"
                            onClick={() => frustraLoopMutation.mutate()}
                            disabled={selectedDesignIds.length === 0 || frustraLoopMutation.isPending}
                            className="flex items-center gap-1.5 rounded-lg border border-cyan-500/60 bg-cyan-500/20 px-4 py-2 text-xs font-semibold text-cyan-100 disabled:opacity-50"
                            title="Optional: run PyTorch Frustratometer on the highlighted designs for guidance. Does not change this workflow."
                        >
                            Analyze with Frustratometer
                        </button></>
                    )}
                    {!workflowOnlyRefinement && isAntibodyContext && (
                        <>
                            <button
                                type="button"
                                onClick={() => setShowParamOverrides(!showParamOverrides)}
                                className={`rounded-lg border px-3 py-2 text-xs transition-colors ${showParamOverrides ? 'border-indigo-500/40 bg-indigo-500/10 text-indigo-200' : 'border-slate-700 bg-slate-800/80 text-slate-200 hover:border-slate-600'}`}
                                title="Override pipeline parameters for the next round (JSON format)"
                            >
                                ⚙️ Overrides
                            </button>
                            {([
                                ['validate_boltz2', 'Boltz-2'],
                                ['validate_protenix', 'Protenix'],
                                ['validate_opendde', 'OpenDDE v2'],
                                ['ppiflow_backbone_refine', 'PPIFlow Backbone'],
                                ['ppiflow_maturation', 'PPIFlow Maturation'],
                                ['fampnn_redesign', 'FAMPNN'],
                                ['pytorch_frustratometer', 'Frustration analysis'],
                            ] as Array<[AntibodyIterationAction, string]>).map(([action, label]) => (
                                <button
                                    key={action}
                                    type="button"
                                    onClick={() => {
                                        setIterationMessage(null);
                                        let paramOverrides: Record<string, unknown> | undefined = undefined;

                                        if (showParamOverrides) {
                                            paramOverrides = buildAntibodyContinuationParamOverrides({
                                                ...(pipelineOverrides.run_structure_validation && {
                                                    run_structure_validation: true,
                                                    structure_validator: pipelineOverrides.structure_validator,
                                                    interactive_gate_stage: 'post_structure_validation'
                                                }),
                                                ...(pipelineOverrides.run_ppiflow && {
                                                    run_ppiflow_maturation: true,
                                                    run_maturation: true,
                                                    ppiflow_stage_mode: 'post_fampnn',
                                                    run_post_validation_maturation: false,
                                                    run_post_boltz_maturation: false,
                                                    maturation_redesign_temp: pipelineOverrides.maturation_redesign_temp,
                                                }),
                                                lock_target_chains: pipelineOverrides.lock_target_chains,
                                                lock_antibody_framework: pipelineOverrides.lock_antibody_framework,
                                                interactive_gating: pipelineOverrides.interactive_gating
                                            }, pipelineOverrides.run_frustratometer, frustratometerSettings);
                                        }

                                        launchIterationMutation.mutate({
                                            action,
                                            paramOverrides: action === 'pytorch_frustratometer' ? undefined : paramOverrides,
                                            frustratometerSettings: action === 'pytorch_frustratometer'
                                                ? frustratometerSettings
                                                : undefined,
                                        });
                                    }}
                                    disabled={!canLaunchWorkingSet || launchBusy}
                                    className="hidden"
                                >
                                    {label}
                                </button>
                            ))}
                        </>
                    )}
                </div>
            </div>

            <PipelineOverridesPanel />

            {iterationMessage && (
                <div
                    className={`mt-3 rounded-lg border px-3 py-2 text-xs ${iterationMessage.kind === 'success'
                        ? 'border-emerald-500/30 bg-emerald-500/10 text-emerald-200'
                        : 'border-red-500/30 bg-red-500/10 text-red-200'
                        }`}
                >
                    {iterationMessage.text}
                </div>
            )}
        </div>
    );
}
