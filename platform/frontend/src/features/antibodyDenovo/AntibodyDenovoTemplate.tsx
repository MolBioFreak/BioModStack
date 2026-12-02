import type React from 'react';
import { ExecutionTargetPicker } from '../../components/ExecutionTargetPicker';
import { FampnnAnalysisControls } from '../../components/FampnnAnalysisControls';
import { DeNovoModalityNotice } from '../../components/DeNovoModalityNotice';
import { BinderWorkflowWorkspace } from '../../components/BinderWorkflowWorkspace';
import { BinderRoundSettings } from '../../components/BinderRoundSettings';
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
import type { AntibodyDenovoTemplateProps } from './types';

export const AntibodyDenovoTemplate: React.FC<AntibodyDenovoTemplateProps> = (props) => {
    const controller = useAntibodyDenovoController(props);
    const {
        onBack, initialValues, initialEngineChooserOpen, location, jobName,
        roundDraft, setRoundDraft, workspaceSection, setWorkspaceSection,
        deNovoGenerator, selectDeNovoGenerator, openNativeRoute, workspaceSections,
        sectionHidden, effectiveSeqDesigner, fampnnOverrides, setFampnnOverrides,
    } = controller;
    const { isRefinementMode } = controller.refinement;
    const { retainedSourceError } = controller.target;
    const { workflowRequest } = controller.submission;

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
                    executionControls={<ExecutionTargetPicker workflowRequest={workflowRequest} />}
                    submitControls={<SubmitActionBar controller={controller} />}
                    library={<TemplateLibraryModal controller={controller} />}
                >
                    {retainedSourceError && (
                        <p role="status">{retainedSourceError} Saved source identity and settings are retained.</p>
                    )}
                    {!isRefinementMode && (
                        <div hidden={sectionHidden('generation')}>
                            <BinderRoundSettings values={roundDraft} onChange={setRoundDraft} />
                        </div>
                    )}
                    <DeNovoModalityNotice generator={deNovoGenerator} />
                    <ModelDocumentationLinks
                        topics={['boltzgen', 'ppiflow', 'bindcraft2', 'fampnn', 'caliby', 'proteinmpnn', 'protonpottsmpnn', 'protenix', 'boltz2', 'esmfold2']}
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
                    {effectiveSeqDesigner === 'fampnn' && (
                        <FampnnAnalysisControls
                            value={fampnnOverrides}
                            onChange={setFampnnOverrides}
                            allowSummaryOverride={false}
                            summaryDefault="Sequence-designed antibody region, including already-authorized framework design"
                            mutationDefault="Resolved CDR residues minus fixed/protected positions"
                        />
                    )}
                </BinderWorkflowWorkspace>
            </div>
        </>
    );
};

export default AntibodyDenovoTemplate;
