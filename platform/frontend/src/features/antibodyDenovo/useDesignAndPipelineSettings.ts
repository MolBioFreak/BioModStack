import { useCallback, useEffect, useRef, useState } from 'react';
import type { RfScreeningScope } from '../../lib/api';
import { hydrateFampnnOverrides } from '../../components/FampnnAnalysisControls';
import type { QualitySettings, PPIFlowStageMode } from '../../components/QualitySettingsPanel';
import { PRESETS, applyPpiFlowStageMode } from '../../components/qualitySettingsLogic';
import type { CDRDefinition } from '../../components/CDRRangeSelector';
import { useModelIntegrationConfig } from '../../components/ModelIntegrationControl';
import {
    applyModelIntegrationChoice,
    applyModelIntegrationDefault,
    createModelIntegrationSelection,
} from '../../components/modelIntegrationControlState';
import { hydrateFrustratometerSettings } from '../../lib/frustratometerApi';
import {
    mergeQualitySettingsFromParams,
    normalizeLoopScopeInput,
    normalizePpiFlowRegionMode,
    normalizeRfScreeningScope,
    parseLoopLengthRanges,
} from './helpers';
import type {
    DeNovoGenerator,
    DeNovoOrchestrationStage,
    DesignMode,
    InteractiveGateStage,
    LoopLengthMode,
    LoopLengthRange,
    ParallelMode,
    SeqDesigner,
    StructureValidator,
} from './types';

interface UseDesignAndPipelineSettingsParams {
    initialValues?: Record<string, UntypedApiValue>;
    isRefinementMode: boolean;
    refinementSourceIsPpiFlow: boolean;
    refinementBlocksImmediatePpiFlowBackbone: boolean;
    deNovoGenerator: DeNovoGenerator | null;
    deNovoStageSelection: Record<DeNovoOrchestrationStage, boolean>;
}

export const useDesignAndPipelineSettings = ({
    initialValues,
    isRefinementMode,
    refinementSourceIsPpiFlow,
    refinementBlocksImmediatePpiFlowBackbone,
    deNovoGenerator,
    deNovoStageSelection,
}: UseDesignAndPipelineSettingsParams) => {
    const [jobName, setJobName] = useState('antibody_design');
    const [pinnedGpus, setPinnedGpus] = useState<number[]>(initialValues?.pinned_gpus ?? []);
    const [lockGpus, setLockGpus] = useState(false);
    const [numDesigns, setNumDesigns] = useState(10);
    const [seqDesigner, setSeqDesigner] = useState<SeqDesigner>('fampnn');
    const [fampnnOverrides, setFampnnOverrides] = useState<unknown>(initialValues?.fampnn_analysis_overrides);
    let fampnnError = '';
    try { hydrateFampnnOverrides(fampnnOverrides, false); } catch (error) { fampnnError = String(error); }
    const [fampnnConstraintMode, setFampnnConstraintMode] = useState<'generic' | 'antibody'>('antibody');
    const [useAntiberty, setUseAntiberty] = useState(false);

    const frustratometerIntegrationQuery = useModelIntegrationConfig('pytorch_frustratometer');
    const initialFrustratometerSelection = createModelIntegrationSelection(initialValues?.run_frustratometer, false);
    const frustratometerSelectionRef = useRef(initialFrustratometerSelection);
    const [runFrustratometer, setRunFrustratometer] = useState(initialFrustratometerSelection.value);
    const [frustratometerSettings, setFrustratometerSettings] = useState(() =>
        hydrateFrustratometerSettings(initialValues?.frustratometer_settings)
    );
    const configuredFrustratometerDefault = frustratometerIntegrationQuery.data?.workflows?.antibody_design?.default_enabled;
    useEffect(() => {
        const previous = frustratometerSelectionRef.current;
        const next = applyModelIntegrationDefault(previous, configuredFrustratometerDefault);
        frustratometerSelectionRef.current = next;
        if (next !== previous) setRunFrustratometer(next.value);
    }, [configuredFrustratometerDefault]);
    const updateRunFrustratometer = useCallback((checked: boolean) => {
        const next = applyModelIntegrationChoice(frustratometerSelectionRef.current, checked);
        frustratometerSelectionRef.current = next;
        setRunFrustratometer(next.value);
    }, []);

    const [runStructureValidation, setRunStructureValidation] = useState(initialValues?.run_structure_validation !== false);
    const [runAnarciiPost, setRunAnarciiPost] = useState(false);
    const [anarciiIncludeChildren, setAnarciiIncludeChildren] = useState(true);
    const [interactiveWorkflow, setInteractiveWorkflow] = useState(
        initialValues?.interactive_swa ?? initialValues?.interactive_gating ?? true
    );
    const [interactiveGateStage, setInteractiveGateStage] = useState<InteractiveGateStage>(
        initialValues?.interactive_gate_stage === 'post_structure_validation'
            ? 'post_structure_validation'
            : initialValues?.interactive_gate_stage === 'post_boltzgen'
                ? 'post_boltzgen'
                : initialValues?.interactive_gate_stage === 'post_ppiflow_generator'
                    ? 'post_ppiflow_generator'
                    : initialValues?.interactive_gate_stage === 'post_caliby'
                        ? 'post_caliby'
                        : initialValues?.interactive_gate_stage === 'post_fampnn'
                            ? 'post_fampnn'
                            : 'post_rfantibody'
    );
    const [structureValidator, setStructureValidator] = useState<StructureValidator>(
        initialValues?.structure_validator === 'protenix'
            ? 'protenix'
            : initialValues?.structure_validator === 'opendde' || initialValues?.structure_validator === 'opendde_v2'
                ? 'opendde'
                : initialValues?.structure_validator === 'esmfold2'
                    ? 'esmfold2'
                    : 'boltz2'
    );
    const [seqsPerDesign, setSeqsPerDesign] = useState(8);
    const [parallelMode, setParallelMode] = useState<ParallelMode>('standard');
    const [designsPerJob, setDesignsPerJob] = useState(5);
    const [pdBsPerJob, setPdBsPerJob] = useState(5);
    const [seqsPerBoltzJob, setSeqsPerBoltzJob] = useState(10);
    const [showTemplateManager, setShowTemplateManager] = useState(false);
    const interactiveWorkflowTouchedRef = useRef(false);
    const interactiveGateStageTouchedRef = useRef(false);

    const [designMode, setDesignMode] = useState<DesignMode>('cdr_only');
    const [selectedCDRLoops, setSelectedCDRLoops] = useState<Set<string>>(new Set(['H1', 'H2', 'H3', 'L1', 'L2', 'L3']));
    const [protectTetrad, setProtectTetrad] = useState(true);
    const [rfantibodyLoopLengthMode, setRfantibodyLoopLengthMode] = useState<LoopLengthMode>(
        initialValues?.rfantibody_loop_length_mode === 'custom_ranges' ? 'custom_ranges' : 'defaults'
    );
    const [rfantibodyLoopLengthRanges, setRfantibodyLoopLengthRanges] = useState<Record<string, LoopLengthRange>>(
        () => parseLoopLengthRanges(initialValues?.rfantibody_loop_length_ranges_config || initialValues?.rfantibody_loop_length_ranges)
    );
    const [enableRfantibodyFilter, setEnableRfantibodyFilter] = useState<boolean>(
        isRefinementMode ? false : initialValues?.enable_rfantibody_filter === true
    );
    const [rfantibodyScreenReferenceScope, setRfantibodyScreenReferenceScope] = useState<RfScreeningScope>(
        normalizeRfScreeningScope(initialValues?.rfantibody_screen_reference_scope)
    );
    const [rfantibodyMinEpitopeContacts, setRfantibodyMinEpitopeContacts] = useState<number>(
        Number.isFinite(Number(initialValues?.rfantibody_min_epitope_contacts)) ? Math.max(0, Number(initialValues?.rfantibody_min_epitope_contacts)) : 1
    );
    const [rfantibodyMaxEpitopeDistance, setRfantibodyMaxEpitopeDistance] = useState<number>(
        Number.isFinite(Number(initialValues?.rfantibody_max_epitope_distance)) ? Math.max(0, Number(initialValues?.rfantibody_max_epitope_distance)) : 20
    );
    const [rfantibodyMinTargetContacts, setRfantibodyMinTargetContacts] = useState<number>(
        Number.isFinite(Number(initialValues?.rfantibody_min_target_contacts)) ? Math.max(0, Number(initialValues?.rfantibody_min_target_contacts)) : 3
    );
    const [rfantibodyMaxTargetDistance, setRfantibodyMaxTargetDistance] = useState<number>(
        Number.isFinite(Number((initialValues as UntypedApiValue)?.rfantibody_max_target_distance)) ? Math.max(0, Number((initialValues as UntypedApiValue)?.rfantibody_max_target_distance)) : 0
    );
    const [rfantibodyMaxEpitopeCentroidDistance, setRfantibodyMaxEpitopeCentroidDistance] = useState<number>(
        Number.isFinite(Number(initialValues?.rfantibody_max_epitope_centroid_distance)) ? Math.max(0, Number(initialValues?.rfantibody_max_epitope_centroid_distance)) : 40
    );
    const [rfantibodyContactDistanceThreshold, setRfantibodyContactDistanceThreshold] = useState<number>(
        Number.isFinite(Number(initialValues?.rfantibody_contact_distance_threshold)) ? Math.max(0, Number(initialValues?.rfantibody_contact_distance_threshold)) : 8
    );
    const [rfantibodyTargetContactDistanceThreshold, setRfantibodyTargetContactDistanceThreshold] = useState<number>(
        Number.isFinite(Number(initialValues?.rfantibody_target_contact_distance_threshold)) ? Math.max(0, Number(initialValues?.rfantibody_target_contact_distance_threshold)) : 12
    );
    const rfantibodyScopeLabel = rfantibodyScreenReferenceScope === 'whole_antibody' ? 'whole-antibody' : 'CDR-loop';
    const [manualCDRDefinitions, setManualCDRDefinitions] = useState<CDRDefinition[]>([]);
    const [showCDREditor, setShowCDREditor] = useState(false);
    const [qualitySettings, setQualitySettings] = useState<QualitySettings>(() => mergeQualitySettingsFromParams(initialValues));
    const [targetDnaSeq, setTargetDnaSeq] = useState<string>('');
    const [showDnaInput, setShowDnaInput] = useState(false);
    const [showDebugSettings, setShowDebugSettings] = useState(false);
    const [skipRFantibody, setSkipRFantibody] = useState(initialValues?.skip_rfantibody === true);
    const [rfantibodyInputPdbs, setRfantibodyInputPdbs] = useState<string>(typeof initialValues?.rfantibody_input_pdbs === 'string' ? initialValues.rfantibody_input_pdbs : '');
    const [skipFampnn, setSkipFampnn] = useState(initialValues?.skip_fampnn === true);
    const [fampnnCollectedPdbs, setFampnnCollectedPdbs] = useState<string>(typeof initialValues?.fampnn_collected_pdbs === 'string' ? initialValues.fampnn_collected_pdbs : '');
    const [customOutputDir, setCustomOutputDir] = useState<string>(initialValues?.out_dir || '');

    const resolvedFampnnCheckpoint = qualitySettings.fampnn_checkpoint.trim() || PRESETS.balanced.fampnn_checkpoint;
    const resolvedPpiFlowCheckpoint = qualitySettings.ppiflow_checkpoint.trim() || PRESETS.balanced.ppiflow_checkpoint;
    const selectedLoopList = Array.from(selectedCDRLoops).sort();
    const ppiflowStageMode = (qualitySettings.ppiflow_stage_mode || (qualitySettings.run_maturation ? 'post_fampnn' : 'off')) as PPIFlowStageMode;
    const hasEnabledDeNovoDownstreamStages = deNovoStageSelection.ppiflow || deNovoStageSelection.qc;
    const showOnlyCoreGeneratorStep = !isRefinementMode && !hasEnabledDeNovoDownstreamStages;
    const boltzgenGeneratorSelected = !isRefinementMode && deNovoGenerator === 'boltzgen';
    const ppiflowGeneratorSelected = !isRefinementMode && deNovoGenerator === 'ppiflow';
    const deNovoDownstreamLocked = boltzgenGeneratorSelected || ppiflowGeneratorSelected;
    const effectiveSeqDesigner: SeqDesigner = isRefinementMode ? seqDesigner : 'none';
    const effectivePpiFlowStageMode: PPIFlowStageMode = (!isRefinementMode && (!deNovoStageSelection.ppiflow || deNovoDownstreamLocked)) ? 'off' : ppiflowStageMode;
    const runPpiFlowBackboneRefine = effectivePpiFlowStageMode === 'post_rfantibody' || effectivePpiFlowStageMode === 'post_ppiflow' || effectivePpiFlowStageMode === 'both';
    const runPpiFlowMaturation = effectivePpiFlowStageMode === 'post_fampnn' || effectivePpiFlowStageMode === 'both';
    const anyPpiFlowStageEnabled = runPpiFlowBackboneRefine || runPpiFlowMaturation;
    const effectiveRunStructureValidation = isRefinementMode && runStructureValidation;
    const effectiveUseAntiberty = (!isRefinementMode && (!deNovoStageSelection.qc || deNovoDownstreamLocked)) ? false : useAntiberty;
    const effectiveRunFrustratometer = (!isRefinementMode && (!deNovoStageSelection.qc || deNovoDownstreamLocked)) ? false : runFrustratometer;
    const effectiveRunAnarciiPost = (!isRefinementMode && (!deNovoStageSelection.qc || deNovoDownstreamLocked)) ? false : runAnarciiPost;
    const showExecutionModePanel = true;
    const showStructureValidatorPanel = isRefinementMode;
    const showQualitySettingsPanel = isRefinementMode || (!deNovoDownstreamLocked && hasEnabledDeNovoDownstreamStages);
    const showSequenceDesignerPanel = isRefinementMode;
    const showQcPanels = isRefinementMode || (!deNovoDownstreamLocked && deNovoStageSelection.qc);
    const showRfQualitySettings = false;
    const showStructureValidationQualitySettings = effectiveRunStructureValidation && structureValidator !== 'esmfold2';
    const showFampnnQualitySettings = effectiveSeqDesigner === 'fampnn' || (anyPpiFlowStageEnabled && qualitySettings.maturation_redesign_enabled !== false);
    const showCalibyQualitySettings = effectiveSeqDesigner === 'caliby';
    const showOrchestratorPanel = true;
    const showDebugPanel = true;
    const ppiflowBackboneRegionMode = normalizePpiFlowRegionMode(qualitySettings.ppiflow_backbone_region_mode);
    const ppiflowMaturationRegionMode = normalizePpiFlowRegionMode(qualitySettings.ppiflow_maturation_region_mode);
    const effectivePpiFlowBackboneLoopScope = ppiflowBackboneRegionMode === 'selected_cdrs' ? (normalizeLoopScopeInput(qualitySettings.ppiflow_backbone_loop_scope) || selectedLoopList.join(',')) : undefined;
    const effectivePpiFlowMaturationLoopScope = ppiflowMaturationRegionMode === 'selected_cdrs' ? (normalizeLoopScopeInput(qualitySettings.ppiflow_maturation_loop_scope) || selectedLoopList.join(',')) : undefined;

    useEffect(() => {
        if (refinementSourceIsPpiFlow) {
            if (ppiflowStageMode !== 'post_rfantibody' && ppiflowStageMode !== 'both') return;
            setQualitySettings((current) => {
                const currentMode = (current.ppiflow_stage_mode || (current.run_maturation ? 'post_fampnn' : 'off')) as PPIFlowStageMode;
                if (currentMode !== 'post_rfantibody' && currentMode !== 'both') return current;
                return applyPpiFlowStageMode(current, 'post_ppiflow');
            });
            return;
        }
        if (!refinementBlocksImmediatePpiFlowBackbone) return;
        if (ppiflowStageMode !== 'post_rfantibody' && ppiflowStageMode !== 'both') return;
        setQualitySettings((current) => {
            const currentMode = (current.ppiflow_stage_mode || (current.run_maturation ? 'post_fampnn' : 'off')) as PPIFlowStageMode;
            if (currentMode !== 'post_rfantibody' && currentMode !== 'both') return current;
            return applyPpiFlowStageMode(current, currentMode === 'both' ? 'post_fampnn' : 'off');
        });
    }, [ppiflowStageMode, refinementBlocksImmediatePpiFlowBackbone, refinementSourceIsPpiFlow]);

    useEffect(() => {
        if (isRefinementMode) setSkipRFantibody(true);
    }, [isRefinementMode]);

    return {
        jobName, setJobName, pinnedGpus, setPinnedGpus, lockGpus, setLockGpus, numDesigns, setNumDesigns,
        seqDesigner, setSeqDesigner, fampnnOverrides, setFampnnOverrides, fampnnError, fampnnConstraintMode, setFampnnConstraintMode,
        useAntiberty, setUseAntiberty, frustratometerIntegrationQuery, runFrustratometer, updateRunFrustratometer, frustratometerSettings, setFrustratometerSettings,
        runStructureValidation, setRunStructureValidation, runAnarciiPost, setRunAnarciiPost, anarciiIncludeChildren, setAnarciiIncludeChildren,
        interactiveWorkflow, setInteractiveWorkflow, interactiveGateStage, setInteractiveGateStage,
        interactiveWorkflowTouchedRef, interactiveGateStageTouchedRef, structureValidator, setStructureValidator,
        seqsPerDesign, setSeqsPerDesign, parallelMode, setParallelMode, designsPerJob, setDesignsPerJob,
        pdBsPerJob, setPdBsPerJob, seqsPerBoltzJob, setSeqsPerBoltzJob, showTemplateManager, setShowTemplateManager,
        designMode, setDesignMode, selectedCDRLoops, setSelectedCDRLoops, protectTetrad, setProtectTetrad,
        rfantibodyLoopLengthMode, setRfantibodyLoopLengthMode, rfantibodyLoopLengthRanges, setRfantibodyLoopLengthRanges,
        enableRfantibodyFilter, setEnableRfantibodyFilter, rfantibodyScreenReferenceScope, setRfantibodyScreenReferenceScope,
        rfantibodyMinEpitopeContacts, setRfantibodyMinEpitopeContacts, rfantibodyMaxEpitopeDistance, setRfantibodyMaxEpitopeDistance,
        rfantibodyMinTargetContacts, setRfantibodyMinTargetContacts, rfantibodyMaxTargetDistance, setRfantibodyMaxTargetDistance,
        rfantibodyMaxEpitopeCentroidDistance, setRfantibodyMaxEpitopeCentroidDistance,
        rfantibodyContactDistanceThreshold, setRfantibodyContactDistanceThreshold,
        rfantibodyTargetContactDistanceThreshold, setRfantibodyTargetContactDistanceThreshold, rfantibodyScopeLabel,
        manualCDRDefinitions, setManualCDRDefinitions, showCDREditor, setShowCDREditor,
        qualitySettings, setQualitySettings, targetDnaSeq, setTargetDnaSeq, showDnaInput, setShowDnaInput,
        showDebugSettings, setShowDebugSettings, skipRFantibody, setSkipRFantibody, rfantibodyInputPdbs, setRfantibodyInputPdbs,
        skipFampnn, setSkipFampnn, fampnnCollectedPdbs, setFampnnCollectedPdbs, customOutputDir, setCustomOutputDir,
        resolvedFampnnCheckpoint, resolvedPpiFlowCheckpoint, selectedLoopList, ppiflowStageMode,
        hasEnabledDeNovoDownstreamStages, showOnlyCoreGeneratorStep, boltzgenGeneratorSelected, ppiflowGeneratorSelected,
        deNovoDownstreamLocked, effectiveSeqDesigner, effectivePpiFlowStageMode, runPpiFlowBackboneRefine, runPpiFlowMaturation,
        anyPpiFlowStageEnabled, effectiveRunStructureValidation, effectiveUseAntiberty, effectiveRunFrustratometer,
        effectiveRunAnarciiPost, showExecutionModePanel, showStructureValidatorPanel, showQualitySettingsPanel,
        showSequenceDesignerPanel, showQcPanels, showRfQualitySettings, showStructureValidationQualitySettings,
        showFampnnQualitySettings, showCalibyQualitySettings, showOrchestratorPanel, showDebugPanel,
        ppiflowBackboneRegionMode, ppiflowMaturationRegionMode, effectivePpiFlowBackboneLoopScope, effectivePpiFlowMaturationLoopScope,
    };
};
