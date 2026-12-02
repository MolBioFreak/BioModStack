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

    return (
        <div className="space-y-4 p-3 text-sm">
            <div>
                <h4 className="font-semibold text-slate-200">Assembly</h4>
                <p className="mt-1 text-xs leading-5 text-slate-500">
                    Fragment-driven cloning workspace with explicit end or overlap contracts. End compatibility follows the supplied metadata; it does not establish experimental success.
                </p>
            </div>

            <SavedGibsonWorkupLibrary onLoad={onLoadSavedWorkup} />
            <SavedGibsonWorkup operationParams={sequenceData.operationParams} />
            {ctrl.mode !== 'golden_gate' && suggestionPanel}

            <div className="flex flex-wrap gap-2">
                {[['ligation', 'Ligation'], ['gibson', 'Gibson'], ['golden_gate', 'Golden Gate']].map(([value, label]) => (
                    <button
                        key={value}
                        type="button"
                        onClick={() => ctrl.resetForMode(value as AssemblyMode)}
                        className={`rounded-full px-3 py-1.5 text-xs font-medium transition-colors ${ctrl.mode === value ? 'bg-violet-600 text-white' : 'bg-slate-800 text-slate-300 hover:bg-slate-700'}`}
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
            ) : (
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

                    {!(ctrl.mode === 'gibson' && ctrl.gibsonWorkflow === 'plan') && (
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
                    )}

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

                    <AssemblyFragmentList
                        fragments={ctrl.fragments}
                        mode={ctrl.mode}
                        gibsonWorkflow={ctrl.gibsonWorkflow}
                        gibsonPreparations={ctrl.gibsonPreparations}
                        onMoveFragment={ctrl.moveFragment}
                        onRemoveFragment={ctrl.removeFragment}
                        onUpdateFragment={ctrl.updateFragment}
                        onPreparationChange={(fragmentId, preparation) => ctrl.setGibsonPreparations((current) => ({ ...current, [fragmentId]: preparation }))}
                        onAppendEndOperationChild={(child) => { ctrl.setFragments((current) => [...current, child]); ctrl.setDnaWeaverPlan(null); }}
                    />

                    <div className="space-y-3 rounded-xl border border-slate-700 bg-slate-900/50 p-3">
                        <input value={ctrl.saveName} onChange={(event) => ctrl.setSaveName(event.target.value)} placeholder="Product name" className="w-full rounded border border-slate-600 bg-slate-800 px-3 py-2" />
                        <textarea value={ctrl.saveDescription} onChange={(event) => ctrl.setSaveDescription(event.target.value)} rows={2} placeholder="Optional description or provenance notes" className="w-full rounded border border-slate-600 bg-slate-800 px-3 py-2 text-xs" />
                        {!(ctrl.mode === 'gibson' && ctrl.gibsonWorkflow === 'design') && (
                            <div className="flex gap-2">
                                <button type="button" onClick={() => void ctrl.execute('simulate')} disabled={ctrl.loading !== null || ctrl.planning} className="flex-1 rounded-lg bg-violet-600 px-3 py-2 font-medium text-white transition-colors hover:bg-violet-500 disabled:opacity-50">
                                    {ctrl.mode === 'gibson' && ctrl.gibsonWorkflow === 'plan' ? (ctrl.planning ? 'Planning…' : 'Re-plan and validate') : (ctrl.loading === 'simulate' ? 'Validating…' : 'Simulate')}
                                </button>
                                <button type="button" onClick={() => void ctrl.execute('save')} disabled={ctrl.loading !== null} className="flex-1 rounded-lg bg-emerald-600 px-3 py-2 font-medium text-white transition-colors hover:bg-emerald-500 disabled:opacity-50">
                                    {ctrl.loading === 'save' ? 'Saving…' : ctrl.mode === 'gibson' && ctrl.gibsonWorkflow === 'plan' ? 'Save computed plan' : 'Validate + Save'}
                                </button>
                            </div>
                        )}
                    </div>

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
                        />
                    )}

                    {!(ctrl.mode === 'gibson' && ctrl.gibsonWorkflow === 'design') && ctrl.error && (
                        <div className="rounded border border-red-800 bg-red-900/30 px-3 py-2 text-sm text-red-300">{ctrl.error}</div>
                    )}

                    {!(ctrl.mode === 'gibson' && ctrl.gibsonWorkflow === 'design') && ctrl.result && (
                        <AssemblyResultSummary result={ctrl.result} mode={ctrl.mode} onLoadResult={ctrl.loadResult} />
                    )}
                </>
            )}
        </div>
    );
}
