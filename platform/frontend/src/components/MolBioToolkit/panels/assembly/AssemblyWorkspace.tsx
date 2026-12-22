import { lazy, Suspense } from 'react';
import { GibsonDesignWorkspace } from '../GibsonDesignWorkspace';
import { SuggestPlan } from '../SuggestPlan';
import type { AssemblyMode, AssemblyPanelProps } from './assemblyHelpers';
import { SavedGibsonWorkup, SavedGibsonWorkupLibrary } from './SavedGibsonWorkupViews';
import { AssemblyFragmentAddBar, AssemblyFragmentList } from './AssemblyFragmentEditors';
import {
    AssemblyResultSummary,
    GibsonModeSection,
    GibsonOverlapControls,
    GoldenGateManualSettings,
} from './AssemblyModeControls';
import { GibsonStairsView } from './GibsonStairsView';
import { LigationTwoStrandWorkbench } from './LigationTwoStrandWorkbench';
import { useAssemblyController } from './useAssemblyController';

const GoldenGateWorkflowWorkspace = lazy(() => import('../golden-gate/GoldenGateWorkflowWorkspace'));

export function AssemblyPanel({
    transferredFragments,
    sequenceData,
    selection,
    selectedSequenceId,
    onLoadProduct,
    onLoadSavedWorkup,
}: AssemblyPanelProps) {
    const ctrl = useAssemblyController({
        transferredFragments,
        sequenceData,
        selection,
        selectedSequenceId,
        onLoadProduct,
    });

    const suggestionPanel = (
        <SuggestPlan
            builder={ctrl.mode === 'golden_gate' && ctrl.targetBuilder}
            goldenGateOptions={ctrl.goldenGateOptions}
            selection={selection}
            sequenceData={sequenceData}
            selectedSequenceId={selectedSequenceId}
            onUseGibson={ctrl.restoreGibsonDesign}
            onUseGoldenGate={(request) => {
                ctrl.setMode('golden_gate');
                ctrl.setTargetBuilder(false);
                ctrl.setRawGoldenGate(true);
                ctrl.setSuggestedGoldenGate({ request });
            }}
            onUseRestriction={(request) => {
                ctrl.setMode('ligation');
                ctrl.setRawGoldenGate(false);
                ctrl.setFragments(request.fragments);
                ctrl.setLigationCircular(request.circular ?? true);
                ctrl.setSaveName(request.new_name ?? '');
                ctrl.setDnaWeaverPlan(null);
                ctrl.setResult(null);
            }}
        />
    );

    const handlePreparationChange = (fragmentId: string, preparation: 'pcr' | 'ready_linear') => {
        ctrl.setGibsonPreparations((current) => ({ ...current, [fragmentId]: preparation }));
    };

    const actionCard = (
        <div className="space-y-3 rounded-xl border border-slate-700 bg-slate-900 p-3.5">
            <input
                value={ctrl.saveName}
                onChange={(event) => ctrl.setSaveName(event.target.value)}
                placeholder="Product name"
                className="w-full rounded-lg border border-slate-700 bg-slate-950 px-3 py-2 text-slate-100 placeholder:text-slate-500"
            />
            <textarea
                value={ctrl.saveDescription}
                onChange={(event) => ctrl.setSaveDescription(event.target.value)}
                rows={2}
                placeholder="Optional description or provenance notes"
                className="w-full rounded-lg border border-slate-700 bg-slate-950 px-3 py-2 text-xs text-slate-100 placeholder:text-slate-500"
            />
            {!(ctrl.mode === 'gibson' && ctrl.gibsonWorkflow === 'design') && (
                <div className="flex gap-2">
                    <button
                        type="button"
                        onClick={() => void ctrl.execute('simulate')}
                        disabled={ctrl.loading !== null || ctrl.planning}
                        className="flex-1 rounded-lg bg-gradient-to-b from-blue-500 to-blue-600 px-3 py-2 font-semibold text-white shadow-sm transition-colors hover:from-blue-400 hover:to-blue-500 disabled:opacity-50"
                    >
                        {ctrl.mode === 'gibson' && ctrl.gibsonWorkflow === 'plan'
                            ? (ctrl.planning ? 'Planning…' : 'Re-plan and validate')
                            : (ctrl.loading === 'simulate' ? 'Validating…' : 'Simulate')}
                    </button>
                    <button
                        type="button"
                        onClick={() => void ctrl.execute('save')}
                        disabled={ctrl.loading !== null}
                        className="flex-1 rounded-lg bg-emerald-600 px-3 py-2 font-semibold text-white transition-colors hover:bg-emerald-500 disabled:opacity-50"
                    >
                        {ctrl.loading === 'save'
                            ? 'Saving…'
                            : ctrl.mode === 'gibson' && ctrl.gibsonWorkflow === 'plan'
                                ? 'Save computed plan'
                                : 'Validate + Save'}
                    </button>
                </div>
            )}
        </div>
    );

    const fragmentAddBar = (
        <AssemblyFragmentAddBar
            hasActiveSelection={Boolean(ctrl.activeSelection)}
            pasteName={ctrl.pasteName}
            pasteSequence={ctrl.pasteSequence}
            onPasteNameChange={ctrl.setPasteName}
            onPasteSequenceChange={ctrl.setPasteSequence}
            onAddWholeConstruct={ctrl.addWholeConstruct}
            onAddSelection={ctrl.addSelectionFragment}
            onPickSavedFragment={ctrl.pickSavedFragment}
            onAddPastedFragment={ctrl.addPastedFragment}
        />
    );

    const fragmentList = (
        <AssemblyFragmentList
            fragments={ctrl.fragments}
            mode={ctrl.mode}
            gibsonWorkflow={ctrl.gibsonWorkflow}
            gibsonPreparations={ctrl.gibsonPreparations}
            onMoveFragment={ctrl.moveFragment}
            onRemoveFragment={ctrl.removeFragment}
            onUpdateFragment={ctrl.updateFragment}
            onPreparationChange={handlePreparationChange}
            onAppendEndOperationChild={(child) => { ctrl.setFragments((current) => [...current, child]); ctrl.setDnaWeaverPlan(null); }}
        />
    );

    const activeGibsonJunctions = ctrl.dnaWeaverPlan?.selected_product.junctions ?? ctrl.result?.product.junctions;

    return (
        <div className="@container space-y-4 p-3 text-sm">
            <div className="flex flex-wrap items-start justify-between gap-3">
                <div>
                    <h4 className="font-semibold text-slate-100">Assembly</h4>
                    <p className="mt-1 text-xs leading-5 text-slate-400">
                        Fragment-driven cloning workspace with explicit end or overlap contracts. End compatibility follows the supplied metadata; it does not establish experimental success.
                    </p>
                </div>
                <div className="flex flex-wrap items-center gap-1.5 text-[11px]">
                    <span className="rounded-full border border-blue-500/35 bg-blue-600/15 px-2.5 py-0.5 font-semibold text-blue-300">
                        {ctrl.mode === 'ligation' ? 'Restriction-Ligation · 2-Strand' : ctrl.mode === 'gibson' ? 'HiFi / Gibson · DNAWeaver + pydna' : 'Golden Gate · Type IIS'}
                    </span>
                </div>
            </div>

            {ctrl.mode === 'gibson' && <SavedGibsonWorkupLibrary onLoad={onLoadSavedWorkup} />}
            <SavedGibsonWorkup operationParams={sequenceData.operationParams} />
            {ctrl.mode !== 'golden_gate' && suggestionPanel}

            <div className="flex flex-wrap items-center gap-2 border-b border-slate-800 pb-3">
                {[['ligation', 'Ligation'], ['gibson', 'Gibson'], ['golden_gate', 'Golden Gate']].map(([value, label]) => (
                    <button
                        key={value}
                        type="button"
                        onClick={() => ctrl.resetForMode(value as AssemblyMode)}
                        className={`rounded-lg border px-3.5 py-1.5 text-xs font-semibold transition-colors ${
                            ctrl.mode === value
                                ? value === 'gibson'
                                    ? 'border-teal-400/60 bg-teal-500/20 text-teal-100 shadow-sm'
                                    : 'border-blue-400/60 bg-blue-600/25 text-white shadow-sm'
                                : 'border-slate-700 bg-slate-900 text-slate-300 hover:border-slate-500 hover:bg-slate-800'
                        }`}
                    >
                        {label}
                    </button>
                ))}
            </div>

            {ctrl.mode === 'golden_gate' && (
                <div className="flex flex-wrap gap-2">
                    <button type="button" className={`rounded-full px-3 py-1.5 text-xs font-medium ${ctrl.targetBuilder ? 'bg-violet-600 text-white' : 'bg-slate-800 text-slate-300'}`} onClick={() => ctrl.setTargetBuilder(true)}>Build target</button>
                    <button type="button" className={`rounded-full px-3 py-1.5 text-xs font-medium ${!ctrl.targetBuilder && !ctrl.rawGoldenGate ? 'bg-violet-600 text-white' : 'bg-slate-800 text-slate-300'}`} onClick={() => { ctrl.setTargetBuilder(false); ctrl.setRawGoldenGate(false); }}>Manual / prepared fragments</button>
                    <button type="button" className={`rounded-full px-3 py-1.5 text-xs font-medium ${!ctrl.targetBuilder && ctrl.rawGoldenGate ? 'bg-violet-600 text-white' : 'bg-slate-800 text-slate-300'}`} onClick={() => { ctrl.setTargetBuilder(false); ctrl.setRawGoldenGate(true); }}>Raw design / evaluate / optimize / split</button>
                </div>
            )}
            {ctrl.mode === 'golden_gate' && ctrl.targetBuilder && suggestionPanel}
            {ctrl.mode === 'golden_gate' && ctrl.targetBuilder ? null : ctrl.mode === 'golden_gate' && ctrl.rawGoldenGate ? (
                <Suspense fallback={<p>Loading Golden Gate workflow…</p>}>
                    <GoldenGateWorkflowWorkspace sequenceData={sequenceData} options={ctrl.goldenGateOptions} onLoadProduct={onLoadProduct} operationId={ctrl.goldenGateOperationId} suggested={ctrl.suggestedGoldenGate} />
                </Suspense>
            ) : ctrl.mode === 'ligation' ? (
                /* LIGATION 2-COLUMN STUDIO LAYOUT */
                <div className="grid grid-cols-1 gap-4 @4xl:grid-cols-[minmax(0,1.05fr)_minmax(0,1.15fr)]">
                    <div className="min-w-0 space-y-4">
                        <div className="flex flex-wrap items-center justify-between gap-2">
                            <span className="text-[11px] font-bold uppercase tracking-[0.06em] text-slate-400">
                                Fragment Basket ({ctrl.fragments.length})
                            </span>
                            <span className="rounded-full border border-blue-500/35 bg-blue-600/15 px-2.5 py-0.5 text-[11px] font-semibold text-blue-300">
                                Restriction-Ligation
                            </span>
                        </div>
                        {fragmentAddBar}
                        {fragmentList}
                        {actionCard}
                        {ctrl.error && (
                            <div className="rounded-lg border border-red-800 bg-red-900/30 px-3 py-2 text-sm text-red-300">{ctrl.error}</div>
                        )}
                    </div>

                    <div className="min-w-0 space-y-4">
                        <LigationTwoStrandWorkbench
                            fragments={ctrl.fragments}
                            circular={ctrl.ligationCircular ?? sequenceData.circular}
                            assemblyResult={ctrl.result}
                            onApplyEndOperation={ctrl.handleApplyEndOperation}
                            onLoadResult={ctrl.loadResult}
                        />
                        {ctrl.result && (
                            <AssemblyResultSummary result={ctrl.result} mode={ctrl.mode} onLoadResult={ctrl.loadResult} />
                        )}
                    </div>
                </div>
            ) : (
                /* GIBSON / GOLDEN GATE MANUAL WORKSPACE */
                <>
                    {ctrl.mode === 'gibson' && (
                        <GibsonModeSection
                            gibsonWorkflow={ctrl.gibsonWorkflow}
                            sequenceData={sequenceData}
                            plannerMinFragmentLength={ctrl.plannerMinFragmentLength}
                            plannerMaxFragmentLength={ctrl.plannerMaxFragmentLength}
                            plannerOverlapLength={ctrl.plannerOverlapLength}
                            plannerVendorName={ctrl.plannerVendorName}
                            plannerPricePerBp={ctrl.plannerPricePerBp}
                            plannerLeadTimeDays={ctrl.plannerLeadTimeDays}
                            planning={ctrl.planning}
                            dnaWeaverPlan={ctrl.dnaWeaverPlan}
                            onWorkflowChange={(workflow) => { ctrl.setGibsonWorkflow(workflow); ctrl.setResult(null); ctrl.setError(null); }}
                            onPlannerMinChange={(v) => { ctrl.setPlannerMinFragmentLength(v); ctrl.setDnaWeaverPlan(null); }}
                            onPlannerMaxChange={(v) => { ctrl.setPlannerMaxFragmentLength(v); ctrl.setDnaWeaverPlan(null); }}
                            onPlannerOverlapChange={(v) => { ctrl.setPlannerOverlapLength(v); ctrl.setDnaWeaverPlan(null); }}
                            onPlannerVendorChange={(v) => { ctrl.setPlannerVendorName(v); ctrl.setDnaWeaverPlan(null); }}
                            onPlannerPriceChange={(v) => { ctrl.setPlannerPricePerBp(v); ctrl.setDnaWeaverPlan(null); }}
                            onPlannerLeadTimeChange={(v) => { ctrl.setPlannerLeadTimeDays(v); ctrl.setDnaWeaverPlan(null); }}
                            onPlanVendorFragments={() => void ctrl.planDnaWeaverVendorFragments()}
                            onDownloadVendorOrder={ctrl.downloadVendorOrder}
                        />
                    )}

                    {ctrl.mode === 'gibson' && ctrl.gibsonWorkflow !== 'design' && ctrl.fragments.length > 0 && (
                        <GibsonStairsView
                            fragments={ctrl.fragments}
                            circular={sequenceData.circular}
                            workflowLabel={ctrl.gibsonWorkflow === 'plan' ? 'DNAWeaver + pydna' : 'pydna Validation'}
                            preparations={ctrl.gibsonPreparations}
                            junctions={activeGibsonJunctions}
                            configuredOverlap={ctrl.gibsonWorkflow === 'plan' ? ctrl.plannerOverlapLength : ctrl.gibsonPreferredOverlap}
                            warnings={ctrl.dnaWeaverPlan?.warnings ?? ctrl.result?.product.warnings}
                            validationNotes={ctrl.dnaWeaverPlan?.validation_notes ?? ctrl.result?.product.validation_notes}
                            qualityChecks={ctrl.dnaWeaverPlan?.quality_checks}
                            hasDesignResult={Boolean(ctrl.dnaWeaverPlan || ctrl.result)}
                            candidateCount={ctrl.dnaWeaverPlan?.pydna_exact_candidate_count}
                            engineLabel={ctrl.dnaWeaverPlan ? `${ctrl.dnaWeaverPlan.planner_engine} + ${ctrl.dnaWeaverPlan.validator_engine}` : 'pydna'}
                            onUpdateFragment={ctrl.updateFragment}
                            onPreparationChange={handlePreparationChange}
                            onMoveFragment={ctrl.moveFragment}
                            onPreferredOverlapChange={ctrl.gibsonWorkflow === 'validate' ? ctrl.setGibsonPreferredOverlap : undefined}
                            minOverlap={ctrl.gibsonMinOverlap}
                            maxOverlap={ctrl.gibsonMaxOverlap}
                        />
                    )}

                    {!(ctrl.mode === 'gibson' && ctrl.gibsonWorkflow === 'plan') && fragmentAddBar}

                    {ctrl.mode === 'gibson' && ctrl.gibsonWorkflow === 'validate' && (
                        <GibsonOverlapControls
                            minOverlap={ctrl.gibsonMinOverlap}
                            preferredOverlap={ctrl.gibsonPreferredOverlap}
                            maxOverlap={ctrl.gibsonMaxOverlap}
                            onMinChange={ctrl.setGibsonMinOverlap}
                            onPreferredChange={ctrl.setGibsonPreferredOverlap}
                            onMaxChange={ctrl.setGibsonMaxOverlap}
                        />
                    )}

                    {ctrl.mode === 'golden_gate' && (
                        <GoldenGateManualSettings
                            goldenGateEnzyme={ctrl.goldenGateEnzyme}
                            goldenGateOptions={ctrl.goldenGateOptions}
                            onEnzymeChange={ctrl.setGoldenGateEnzyme}
                        />
                    )}

                    {fragmentList}

                    {actionCard}

                    {ctrl.mode === 'gibson' && ctrl.gibsonWorkflow === 'design' && (
                        <GibsonDesignWorkspace
                            fragments={ctrl.fragments}
                            preparations={ctrl.gibsonPreparations}
                            saveName={ctrl.saveName}
                            saveDescription={ctrl.saveDescription}
                            sequenceName={sequenceData.name}
                            initialCircular={sequenceData.circular}
                            restored={ctrl.restoredGibson?.request ?? null}
                            onSaved={() => void ctrl.refreshSavedWorkups()}
                            onLoadProduct={onLoadProduct}
                            onUpdateFragment={ctrl.updateFragment}
                            onPreparationChange={handlePreparationChange}
                            onMoveFragment={ctrl.moveFragment}
                        />
                    )}

                    {!(ctrl.mode === 'gibson' && ctrl.gibsonWorkflow === 'design') && ctrl.error && (
                        <div className="rounded-lg border border-red-800 bg-red-900/30 px-3 py-2 text-sm text-red-300">{ctrl.error}</div>
                    )}

                    {!(ctrl.mode === 'gibson' && ctrl.gibsonWorkflow === 'design') && ctrl.result && (
                        <AssemblyResultSummary result={ctrl.result} mode={ctrl.mode} onLoadResult={ctrl.loadResult} />
                    )}
                </>
            )}
        </div>
    );
}
