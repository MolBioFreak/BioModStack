import { FampnnAnalysisControls } from '../../components/FampnnAnalysisControls';
import { QualitySettingsPanel } from '../../components/QualitySettingsPanel';
import { ModelIntegrationControl } from '../../components/ModelIntegrationControl';
import { FrustratometerSettingsPanel } from '../../components/frustratometer/FrustratometerSettingsPanel';
import { resolveOpenDDEValidationEntityLayout, themedInsetStyle, themedMutedInsetStyle, themedPanelStyle, themedSelectedStyle } from './helpers';
import type { AntibodyDenovoController } from './useAntibodyDenovoController';

interface OperationsSettingsPanelProps {
    controller: AntibodyDenovoController;
}

export const OperationsSettingsPanel = ({ controller }: OperationsSettingsPanelProps) => {
    const {
        deNovoGenerator, sectionHidden, frustratometerIntegrationQuery, runFrustratometer, updateRunFrustratometer, frustratometerSettings,
        setFrustratometerSettings, runAnarciiPost, setRunAnarciiPost, anarciiIncludeChildren, setAnarciiIncludeChildren,
        interactiveWorkflow, setInteractiveWorkflow, interactiveGateStage, setInteractiveGateStage, interactiveWorkflowTouchedRef,
        interactiveGateStageTouchedRef, structureValidator, setStructureValidator, qualitySettings, setQualitySettings,
        showOnlyCoreGeneratorStep, effectiveSeqDesigner, effectiveRunStructureValidation, showExecutionModePanel, showStructureValidatorPanel,
        showQualitySettingsPanel, showQcPanels, showRfQualitySettings, showStructureValidationQualitySettings, showFampnnQualitySettings,
        showCalibyQualitySettings, fampnnOverrides, setFampnnOverrides,
    } = controller;
    const { isRefinementMode, refinementSourceIsPpiFlow } = controller.refinement;
    const { selectedResidues = new Set<string>(), selectedChain = null, parsedChains = [] } = controller.target ?? {};
    const { frameworkType = 'standard-fv', parsedFrameworkChains = [] } = controller.framework ?? {};
    const openddeLayout = resolveOpenDDEValidationEntityLayout({
        isRefinementMode,
        deNovoGenerator,
        frameworkType,
        parsedFrameworkChains,
        selectedChain,
        parsedChains,
        selectedResidues,
    });
    return (
        <div hidden={sectionHidden('operations')} className="space-y-5">
        {!isRefinementMode && showOnlyCoreGeneratorStep && (
            <div className="rounded-lg border p-4" style={themedInsetStyle}>
                <div className="text-sm font-semibold text-[var(--text-primary)]">Generator-Only Batch</div>
                <p className="mt-1 text-xs text-[var(--text-secondary)]">
                    Controls stay hidden until enabled in orchestration above.
                </p>
            </div>
        )}
        {showExecutionModePanel && (
        <div className="space-y-4 rounded-lg border p-4" style={themedPanelStyle}>
            <div>
                <h3 className="text-sm font-semibold text-[var(--text-primary)]">Execution Mode</h3>
                <p className="mt-1 text-xs text-[var(--text-secondary)]">
                    {isRefinementMode
                        ? 'Choose whether the refinement loop pauses for manual review or runs through without intervention.'
                        : deNovoGenerator === 'ppiflow'
                            ? 'Straight run or pause for review before refinement.'
                        : deNovoGenerator === 'boltzgen'
                            ? 'Straight run or pause for review before refinement.'
                            : 'Choose whether the workflow pauses for manual review or runs through without intervention.'}
                </p>
            </div>

            <div className="grid grid-cols-2 gap-3">
                <button
                    type="button"
                    onClick={() => {
                        interactiveWorkflowTouchedRef.current = true;
                        setInteractiveWorkflow(false);
                    }}
                    className="rounded-lg border px-3 py-2 text-sm transition-colors"
                    style={!interactiveWorkflow ? themedSelectedStyle('var(--success)') : themedInsetStyle}
                >
                    Static
                </button>
                <button
                    type="button"
                    onClick={() => {
                        interactiveWorkflowTouchedRef.current = true;
                        setInteractiveWorkflow(true);
                    }}
                    className="rounded-lg border px-3 py-2 text-sm transition-colors"
                    style={interactiveWorkflow ? themedSelectedStyle('var(--warning)') : themedInsetStyle}
                >
                    Interactive
                </button>
            </div>

            {interactiveWorkflow && deNovoGenerator === 'boltzgen' && !isRefinementMode ? (
                <div className="space-y-2 rounded-lg border p-3" style={themedInsetStyle}>
                    <div className="text-xs font-medium text-[var(--text-primary)]">BoltzGen Review Loop</div>
                    <p className="text-xs text-[var(--text-secondary)]">
                        Pause after generation/filtering, shortlist, then open <span className="font-medium text-[var(--text-primary)]">Antibody Refinement</span>.
                    </p>
                </div>
            ) : interactiveWorkflow && deNovoGenerator === 'ppiflow' && !isRefinementMode ? (
                <div className="space-y-2 rounded-lg border p-3" style={themedInsetStyle}>
                    <div className="text-xs font-medium text-[var(--text-primary)]">PPIFlow Review Loop</div>
                    <p className="text-xs text-[var(--text-secondary)]">
                        Pause after generation/filtering, shortlist, then open <span className="font-medium text-[var(--text-primary)]">Antibody Refinement</span>.
                    </p>
                </div>
            ) : interactiveWorkflow && (
                <div className="space-y-2 rounded-lg border p-3" style={themedInsetStyle}>
                    <label className="block text-xs text-[var(--text-secondary)]">Pause After</label>
                    <div className="grid grid-cols-1 gap-3 sm:grid-cols-4">
                        <button
                            type="button"
                            onClick={() => {
                                interactiveGateStageTouchedRef.current = true;
                                setInteractiveGateStage('post_rfantibody');
                            }}
                            className="rounded-lg border px-3 py-2 text-sm transition-colors"
                            style={interactiveGateStage === 'post_rfantibody' ? themedSelectedStyle('var(--success)') : themedMutedInsetStyle}
                        >
                            Backbone Review
                        </button>
                        <button
                            type="button"
                            onClick={() => {
                                interactiveGateStageTouchedRef.current = true;
                                setInteractiveGateStage('post_fampnn');
                            }}
                            className="rounded-lg border px-3 py-2 text-sm transition-colors"
                            style={interactiveGateStage === 'post_fampnn' ? themedSelectedStyle('var(--link)') : themedMutedInsetStyle}
                        >
                            FAMPNN Review
                        </button>
                        <button
                            type="button"
                            onClick={() => {
                                interactiveGateStageTouchedRef.current = true;
                                setInteractiveGateStage('post_caliby');
                            }}
                            className="rounded-lg border px-3 py-2 text-sm transition-colors"
                            style={interactiveGateStage === 'post_caliby' ? themedSelectedStyle('var(--warning)') : themedMutedInsetStyle}
                        >
                            Caliby Review
                        </button>
                        <button
                            type="button"
                            onClick={() => {
                                interactiveGateStageTouchedRef.current = true;
                                setInteractiveGateStage('post_structure_validation');
                            }}
                            className="rounded-lg border px-3 py-2 text-sm transition-colors"
                            style={interactiveGateStage === 'post_structure_validation' ? themedSelectedStyle('var(--accent-primary)') : themedMutedInsetStyle}
                        >
                            Structure Review
                        </button>
                    </div>
                    <p className="text-xs text-[var(--text-secondary)]">
                        {interactiveGateStage === 'post_rfantibody'
                            ? 'Pause after backbone generation/refinement before sequence design and validation.'
                            : interactiveGateStage === 'post_fampnn'
                                ? 'Pause after FAMPNN filtering before structure validation.'
                                : interactiveGateStage === 'post_caliby'
                                    ? 'Pause after Caliby sequence design before maturation or validation.'
                                : 'Pause after validation; review metrics and relaunch refinement from Results.'}
                    </p>
                </div>
            )}
        </div>
        )}

        {showStructureValidatorPanel && (
        <div className="space-y-4 rounded-lg border p-4" style={themedPanelStyle}>
            <div>
                <h3 className="text-sm font-semibold text-[var(--text-primary)]">Structure Validator</h3>
                <p className="mt-1 text-xs text-[var(--text-secondary)]">
                    Select the structural validation backend for candidate evaluation.
                </p>
            </div>

            <div className="grid grid-cols-2 sm:grid-cols-4 gap-3">
                <button
                    type="button"
                    onClick={() => setStructureValidator('boltz2')}
                    className="rounded-lg border px-3 py-2 text-sm transition-colors"
                    style={structureValidator === 'boltz2' ? themedSelectedStyle('var(--accent-primary)') : themedInsetStyle}
                >
                    Boltz-2
                </button>
                <button
                    type="button"
                    onClick={() => setStructureValidator('protenix')}
                    className="rounded-lg border px-3 py-2 text-sm transition-colors"
                    style={structureValidator === 'protenix' ? themedSelectedStyle('var(--link)') : themedInsetStyle}
                >
                    Protenix
                </button>
                <button
                    type="button"
                    onClick={() => setStructureValidator('opendde')}
                    className="rounded-lg border px-3 py-2 text-sm transition-colors"
                    style={structureValidator === 'opendde' ? themedSelectedStyle('var(--accent-secondary)') : themedInsetStyle}
                >
                    OpenDDE v2
                </button>
                <button
                    type="button"
                    onClick={() => setStructureValidator('esmfold2')}
                    className="rounded-lg border px-3 py-2 text-sm transition-colors"
                    style={structureValidator === 'esmfold2' ? themedSelectedStyle('var(--success)') : themedInsetStyle}
                >
                    ESMFold2
                </button>
            </div>
            <p className="text-xs text-[var(--text-secondary)]">
                {structureValidator === 'protenix'
                    ? 'Protenix runtime controls live in Quality Settings; flexible co-fold is default.'
                    : structureValidator === 'opendde'
                        ? 'OpenDDE v2 (v2-only) runtime, kernel, opt-in epitope/TFG conditioning, and context-parallel controls live in Quality Settings; blind refolding is default, controller-prepared API MSAs only.'
                        : structureValidator === 'esmfold2'
                            ? 'ESMFold2 performs fast MSA-free sequence/complex co-folding. It does not provide ipSAE, and iPTM is not used as a substitute.'
                            : 'Boltz-2 runtime controls and filters live in Quality Settings.'}
            </p>
        </div>
        )}

        {/* Quality Settings Panel */}
        {showQualitySettingsPanel && (
        <QualitySettingsPanel
            settings={qualitySettings}
            onSettingsChange={setQualitySettings}
            structureValidator={structureValidator}
            allowPostPpiFlowRetry={refinementSourceIsPpiFlow}
            showRfantibodySettings={isRefinementMode && showRfQualitySettings}
            showStructureValidationSettings={showStructureValidationQualitySettings}
            showFampnnSettings={showFampnnQualitySettings}
            showCalibySettings={showCalibyQualitySettings}
            showPreValidationFiltering={effectiveSeqDesigner === 'fampnn' && effectiveRunStructureValidation}
            showPostValidationFiltering={effectiveRunStructureValidation && structureValidator !== 'esmfold2'}
            selectedHotspots={Array.from(selectedResidues).sort()}
            binderEntityIndices={openddeLayout.binderEntityIndices}
            targetEntityIndex={openddeLayout.targetEntityIndex}
            targetChains={openddeLayout.targetChains}
            targetChainResidues={parsedChains}
        />
        )}

        {/* ANARCII Polishing */}
        {showQcPanels && (
        <div className="bg-slate-900/30 border border-slate-700/50 rounded-lg p-4">
            <div className="flex items-center justify-between">
                <div>
                    <h3 className="text-sm font-semibold text-slate-200">ANARCII CDR Annotation</h3>
                    <p className="text-xs text-slate-500 mt-1">
                        Post-pipeline CDR annotation for final designs.
                    </p>
                </div>
                <label className="flex items-center gap-2 text-sm text-slate-300">
                    <input
                        type="checkbox"
                        checked={runAnarciiPost}
                        onChange={(e) => setRunAnarciiPost(e.target.checked)}
                        className="w-4 h-4 rounded bg-slate-900 border-slate-700 text-amber-600"
                    />
                    Enable
                </label>
            </div>
            {runAnarciiPost && (
                <div className="mt-3 space-y-2 text-xs text-slate-500">
                    <label className="flex items-center gap-2 text-slate-300">
                        <input
                            type="checkbox"
                            checked={anarciiIncludeChildren}
                            onChange={(e) => setAnarciiIncludeChildren(e.target.checked)}
                            className="w-4 h-4 rounded bg-slate-900 border-slate-700 text-amber-600"
                        />
                        Include child jobs (recommended for orchestrated runs)
                    </label>
                </div>
            )}
        </div>
        )}

        {/* Globally configured frustration analysis */}
        {!isRefinementMode && showQcPanels && (
        <div className="bg-slate-900/30 border border-slate-700/50 rounded-lg p-4">
            <ModelIntegrationControl
                modelId="pytorch_frustratometer"
                workflowId="antibody_design"
                checked={runFrustratometer}
                onChange={updateRunFrustratometer}
                fallbackLabel="Frustration analysis"
                integration={frustratometerIntegrationQuery.data}
                settingsControl=<FrustratometerSettingsPanel value={frustratometerSettings} onChange={setFrustratometerSettings} />
            />
        </div>
        )}

        {effectiveSeqDesigner === 'fampnn' && (
            <FampnnAnalysisControls
                value={fampnnOverrides}
                onChange={setFampnnOverrides}
                allowSummaryOverride={false}
                summaryDefault="Sequence-designed antibody region, including already-authorized framework design"
                mutationDefault="Resolved CDR residues minus fixed/protected positions"
            />
        )}

        </div>
    );
};
