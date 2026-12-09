import type React from 'react';
import { ExecutionTargetPicker } from '../../components/ExecutionTargetPicker';
import { DeNovoModalityNotice } from '../../components/DeNovoModalityNotice';
import { BinderWorkflowWorkspace } from '../../components/BinderWorkflowWorkspace';
import { BinderRoundSettings, InitialInvocationSettings } from '../../components/BinderRoundSettings';
import { BinderGeneratorChooser } from '../../components/BinderGeneratorChooser';
import { ModelDocumentationLinks } from '../../components/ModelDocumentationLinks';
import { useAntibodyDenovoController } from './useAntibodyDenovoController';
import { BindCraft2WorkspacePanel } from './BindCraft2WorkspacePanel';
import { DeNovoOperationsHeader } from './DeNovoOperationsHeader';
import { WorkflowPipelineSummary } from './WorkflowPipelineSummary';
import { RefinementOrchestrationPanel } from './RefinementOrchestrationPanel';
import { TargetSourcesPanel } from './TargetSourcesPanel';
import { BoltzgenConfigPanel } from './BoltzgenConfigPanel';
import { PpiFlowGeneratorPanel } from './PpiFlowGeneratorPanel';
import { FrameworkSelectionPanel } from './FrameworkSelectionPanel';
import { DesignModeAndCdrPanel } from './DesignModeAndCdrPanel';
import { OperationsSettingsPanel } from './OperationsSettingsPanel';
import { GenerationAndBatchPanel } from './GenerationAndBatchPanel';
import { ExpertDebugPanel } from './ExpertDebugPanel';
import { SubmitActionBar } from './SubmitActionBar';
import { TemplateLibraryModal } from './TemplateLibraryModal';
import { resolveOpenDDEValidationEntityLayout } from './helpers';
import type { AntibodyDenovoTemplateProps } from './types';

export const AntibodyDenovoTemplate: React.FC<AntibodyDenovoTemplateProps> = (props) => {
    const controller = useAntibodyDenovoController(props);
    const {
        onBack, initialValues, initialEngineChooserOpen, location, jobName,
        roundDraft, setRoundDraft, initialInvocationDraft, setInitialInvocationDraft,
        legacyBinderRoundMode, hasHistoricalValues, workspaceSection, setWorkspaceSection,
        deNovoGenerator, selectDeNovoGenerator, openNativeRoute, workspaceSections,
        sectionHidden,
    } = controller;
    const { isRefinementMode } = controller.refinement;
    const { retainedSourceError, selectedResidues = new Set<string>(), selectedChain = null, parsedChains = [] } = controller.target ?? {};
    const { frameworkType = 'standard-fv', parsedFrameworkChains = [] } = controller.framework ?? {};
    const selectedHotspots = Array.from(selectedResidues).sort();
    const openddeLayout = resolveOpenDDEValidationEntityLayout({
        isRefinementMode,
        deNovoGenerator,
        frameworkType,
        parsedFrameworkChains,
        selectedChain,
        parsedChains,
        selectedResidues,
    });
    const { workflowRequest, validationError, clearValidationError } = controller.submission;
    const requiredGpus = controller.structureValidator === 'opendde'
        ? Math.max(1, controller.qualitySettings.opendde_cp_size ?? 1)
        : controller.structureValidator === 'protenix'
            ? Math.max(1, controller.qualitySettings.protenix_gpu_count ?? 1)
            : controller.structureValidator === 'boltz2'
                ? Math.max(1, controller.qualitySettings.boltz_gpu_count ?? 1)
                : 1;

    if (!isRefinementMode && deNovoGenerator === 'bindcraft2') {
        return <BindCraft2WorkspacePanel controller={controller} />;
    }

    return (
        <>
            <div>
                <BinderWorkflowWorkspace
                    title={isRefinementMode ? 'Antibody Refinement' : 'De Novo Binder Design'}
                    description={
                        <>
                            <button type="button" onClick={onBack}>← Back</button>
                            <span className="ml-3">Model-native settings; optional operations remain explicit.</span>
                        </>
                    }
                    sections={isRefinementMode ? [] : workspaceSections}
                    activeSection={workspaceSection}
                    onSectionChange={setWorkspaceSection}
                    initialEngineChooserOpen={
                        initialEngineChooserOpen || (
                            !isRefinementMode &&
                            !initialValues?.denovo_generator &&
                            !initialValues?.model_id &&
                            !new URLSearchParams(location.search).get('engine')
                        )
                    }
                    engineChooser={
                        !isRefinementMode && (
                            <BinderGeneratorChooser
                                generator={deNovoGenerator}
                                onSelect={selectDeNovoGenerator}
                                onOpenNativeRoute={openNativeRoute}
                            />
                        )
                    }
                    summary={<span>{deNovoGenerator ?? 'Unrecognized saved generator'} · {jobName || 'Unnamed request'}</span>}
                    executionControls={<ExecutionTargetPicker workflowRequest={workflowRequest} requiredGpus={requiredGpus} />}
                    submitControls={<SubmitActionBar controller={controller} />}
                    library={<TemplateLibraryModal controller={controller} />}
                >
                    {retainedSourceError && (
                        <p role="status">{retainedSourceError} Saved source identity and settings are retained.</p>
                    )}
                    {validationError && (
                        <div
                            role="alert"
                            data-antibody-validation-error="true"
                            className="mb-4 flex items-start justify-between gap-3 rounded-lg border border-rose-500/50 bg-rose-950/50 px-3.5 py-2.5 text-xs text-rose-100"
                        >
                            <span className="whitespace-pre-line">{validationError}</span>
                            <button
                                type="button"
                                onClick={clearValidationError}
                                className="shrink-0 rounded border border-rose-400/50 px-2 py-0.5 text-[11px] text-rose-100 hover:bg-rose-900/60"
                            >
                                Dismiss
                            </button>
                        </div>
                    )}
                    {!isRefinementMode && deNovoGenerator === 'boltzgen' && openNativeRoute && hasHistoricalValues && (
                        <div className="mb-4 flex flex-wrap items-center justify-between gap-3 rounded-lg border border-amber-500/40 bg-amber-500/10 px-3 py-2 text-xs text-amber-100">
                            <span>Historical BoltzGen nanobody wrapper preserved for read/clone compatibility. Fresh launches use the native BoltzGen workspace.</span>
                            <button
                                type="button"
                                onClick={() => openNativeRoute({ modelId: 'boltzgen', mode: 'nanobody_binder' })}
                                className="rounded border border-amber-400/60 bg-amber-500/20 px-2.5 py-1 text-xs font-medium text-amber-100 hover:bg-amber-500/30"
                            >
                                Open in native BoltzGen workspace
                            </button>
                        </div>
                    )}
                    {!isRefinementMode && (
                        <div hidden={sectionHidden('generation')}>
                            {legacyBinderRoundMode ? (
                                <BinderRoundSettings
                                    values={roundDraft}
                                    onChange={setRoundDraft}
                                    selectedHotspots={selectedHotspots}
                                    binderEntityIndices={openddeLayout.binderEntityIndices}
                                    targetEntityIndex={openddeLayout.targetEntityIndex}
                                    targetChains={openddeLayout.targetChains}
                                    targetChainResidues={parsedChains}
                                />
                            ) : (
                                <InitialInvocationSettings
                                    draft={initialInvocationDraft}
                                    onChange={(draft) => setInitialInvocationDraft(draft)}
                                    selectedHotspots={selectedHotspots}
                                    binderEntityIndices={openddeLayout.binderEntityIndices}
                                    targetEntityIndex={openddeLayout.targetEntityIndex}
                                    targetChains={openddeLayout.targetChains}
                                    targetChainResidues={parsedChains}
                                />
                            )}
                        </div>
                    )}
                    <DeNovoModalityNotice generator={deNovoGenerator} />
                    <ModelDocumentationLinks
                        topics={['boltzgen', 'ppiflow', 'bindcraft2', 'opendde', 'fampnn', 'caliby', 'proteinmpnn', 'protonpottsmpnn', 'antifold', 'anarcii', 'pyrosetta', 'protenix', 'boltz2', 'esmfold2', 'pytorch_frustratometer']}
                        summary="Generator and validator background is linked out; this launcher keeps controls and review gates up front."
                        compact
                        className="mb-6"
                    />
                    <DeNovoOperationsHeader controller={controller} />
                    <WorkflowPipelineSummary controller={controller} />
                    <RefinementOrchestrationPanel controller={controller} />
                    <div className="space-y-5">
                        <div className="space-y-5">
                            <TargetSourcesPanel controller={controller} />
                            <div hidden={sectionHidden('design')} className="space-y-5">
                                {!isRefinementMode && deNovoGenerator === 'boltzgen' ? (
                                    <BoltzgenConfigPanel controller={controller} />
                                ) : !isRefinementMode && deNovoGenerator === 'ppiflow' ? (
                                    <PpiFlowGeneratorPanel controller={controller} />
                                ) : (
                                    <>
                                        <FrameworkSelectionPanel controller={controller} />
                                        <DesignModeAndCdrPanel controller={controller} />
                                    </>
                                )}
                            </div>
                        </div>
                        <div className="space-y-5">
                            <OperationsSettingsPanel controller={controller} />
                            <GenerationAndBatchPanel controller={controller} />
                            <ExpertDebugPanel controller={controller} />
                        </div>
                    </div>
                </BinderWorkflowWorkspace>
            </div>
        </>
    );
};

export default AntibodyDenovoTemplate;
