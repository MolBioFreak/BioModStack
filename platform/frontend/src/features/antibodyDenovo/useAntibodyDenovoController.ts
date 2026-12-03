import { useEffect, useMemo, useRef, useState } from 'react';
import { useLocation, useNavigate } from 'react-router-dom';
import { applyPpiFlowStageMode } from '../../components/qualitySettingsLogic';
import { useLiveGpuCatalog } from '../../components/useLiveGpuCatalog';
import { resolveExistingDeNovoGenerator } from '../../components/deNovoGeneratorSelection';
import type { BC2Request } from '../../components/BindCraft2Settings';
import { hydrateBinderRound } from '../../lib/binderRound';
import type { InitialInvocationDraft } from '../../lib/binderInvocationPlan';
import type { BinderNativeRoute } from '../../components/BinderGeneratorChooser';
import { binderEngineSearch } from '../../lib/binderShell';
import {
    hasLegacySavedBinderRound,
    hydrateDeNovoStageSelection,
    hydrateInitialInvocationDraft,
    isHistoricalAntibodyBoltzgenValues,
} from './helpers';
import { buildAuthoringDraft, buildLaunchReasons, buildWorkspaceSections } from './authoringDraft';
import { useRefinementState } from './useRefinementState';
import { useTargetStructure } from './useTargetStructure';
import { useFrameworkSelection } from './useFrameworkSelection';
import { useBoltzgenAndPpiFlowState } from './useBoltzgenAndPpiFlowState';
import { useBindCraft2State } from './useBindCraft2State';
import { useDesignAndPipelineSettings } from './useDesignAndPipelineSettings';
import { useCloneHydration } from './useCloneHydration';
import { useAntibodyDenovoSubmission } from './useAntibodyDenovoSubmission';
import type {
    AntibodyDenovoTemplateProps,
    DeNovoGenerator,
    DeNovoOrchestrationStage,
    MutagenesisPredictor,
    RefinementPreset,
} from './types';

export const useAntibodyDenovoController = (props: AntibodyDenovoTemplateProps) => {
    const {
        onBack,
        initialValues: savedValues,
        initialDraft,
        onDraftChange,
        onOpenNativeRoute,
        onLoadTemplate,
        onSubmitRequest,
        initialEngineChooserOpen = false,
    } = props;

    const initialValues = useMemo(
        () => (initialDraft ? { ...savedValues, ...initialDraft } : savedValues),
        [savedValues, initialDraft]
    );
    const [retainedDraft, setRetainedDraft] = useState(initialValues ?? {});
    const [roundDraft, setRoundDraft] = useState(() => hydrateBinderRound(initialValues));
    const [initialInvocationDraft, setInitialInvocationDraft] = useState<InitialInvocationDraft>(() =>
        hydrateInitialInvocationDraft(initialValues)
    );
    const [legacyBinderRoundMode, setLegacyBinderRoundMode] = useState<boolean>(() =>
        hasLegacySavedBinderRound(initialValues)
    );
    useEffect(() => {
        setRoundDraft(hydrateBinderRound(initialValues));
        setInitialInvocationDraft(hydrateInitialInvocationDraft(initialValues));
        setLegacyBinderRoundMode(hasLegacySavedBinderRound(initialValues));
    }, [initialValues]);
    const [workspaceSection, setWorkspaceSection] = useState('sources');
    useEffect(() => { setRetainedDraft(initialValues ?? {}); }, [initialValues]);

    const location = useLocation();
    const navigate = useNavigate();
    const { gpuOptions } = useLiveGpuCatalog({ followExecutionTarget: true });

    const refinement = useRefinementState(location);
    const target = useTargetStructure(initialValues);
    const framework = useFrameworkSelection({
        initialValues,
        loadPdbFileFromUrl: target.loadPdbFileFromUrl,
    });
    const generators = useBoltzgenAndPpiFlowState({
        initialValues,
        selectedChain: target.selectedChain,
        setIsUploading: target.setIsUploading,
    });

    const [deNovoGenerator, setDeNovoGenerator] = useState<DeNovoGenerator | null>(() => {
        const engine = refinement.isRefinementMode ? null : new URLSearchParams(location.search).get('engine');
        return resolveExistingDeNovoGenerator(initialValues ?? (engine ? { denovo_generator: engine } : undefined));
    });
    const [deNovoStageSelection, setDeNovoStageSelection] = useState<Record<DeNovoOrchestrationStage, boolean>>(
        () => hydrateDeNovoStageSelection(initialValues)
    );
    const hasHistoricalValues = isHistoricalAntibodyBoltzgenValues(initialValues);
    const redirectedFreshBoltzgenRef = useRef(false);
    useEffect(() => {
        if (
            redirectedFreshBoltzgenRef.current
            || refinement.isRefinementMode
            || initialEngineChooserOpen
            || hasHistoricalValues
            || deNovoGenerator !== 'boltzgen'
            || !onOpenNativeRoute
        ) {
            return;
        }
        redirectedFreshBoltzgenRef.current = true;
        onOpenNativeRoute({ modelId: 'boltzgen', mode: 'nanobody_binder' });
    }, [
        refinement.isRefinementMode,
        initialEngineChooserOpen,
        hasHistoricalValues,
        deNovoGenerator,
        onOpenNativeRoute,
    ]);

    const selectDeNovoGenerator = (generator: DeNovoGenerator) => {
        if (generator === 'boltzgen' && onOpenNativeRoute) {
            openNativeRoute?.({ modelId: 'boltzgen', mode: 'nanobody_binder' });
            return;
        }
        setDeNovoGenerator(generator);
        navigate(
            { pathname: location.pathname, search: binderEngineSearch(location.search, generator), hash: location.hash },
            { replace: true, state: location.state }
        );
    };
    useEffect(() => {
        if (refinement.isRefinementMode || !deNovoGenerator || (!initialValues?.denovo_generator && initialValues?.model_id !== 'bindcraft2')) return;
        const search = binderEngineSearch(location.search, deNovoGenerator);
        if (search !== location.search) {
            navigate({ pathname: location.pathname, search, hash: location.hash }, { replace: true, state: location.state });
        }
    }, [deNovoGenerator, initialValues, refinement.isRefinementMode, location.search, location.pathname, location.hash, location.state, navigate]);

    const bc2 = useBindCraft2State({
        initialValues,
        deNovoGenerator,
        targetSource: target.targetSource,
        targetPdb: target.targetPdb,
        uploadedPath: target.uploadedPath,
        uploadedFile: target.uploadedFile,
        frameworkType: framework.frameworkType,
        sabdabFramework: framework.sabdabFramework,
        customFrameworkPath: framework.customFrameworkPath,
        customFrameworkFile: framework.customFrameworkFile,
        selectedChain: target.selectedChain,
        selectedResidues: target.selectedResidues,
        availableTargetModelsCount: target.availableTargetModels.length,
        activeTargetModel: target.activeTargetModel,
        frameworkPdbUrl: framework.frameworkPdbUrl,
        targetFormat: target.targetFormat,
    });

    const settings = useDesignAndPipelineSettings({
        initialValues,
        isRefinementMode: refinement.isRefinementMode,
        refinementSourceIsPpiFlow: refinement.refinementSourceIsPpiFlow,
        refinementBlocksImmediatePpiFlowBackbone: refinement.refinementBlocksImmediatePpiFlowBackbone,
        deNovoGenerator,
        deNovoStageSelection,
    });

    const { setBc2Settings } = bc2;
    const { setFampnnOverrides, setSelectedCDRLoops } = settings;
    useEffect(() => {
        setFampnnOverrides(initialValues?.fampnn_analysis_overrides);
        if (initialValues) {
            setDeNovoGenerator(resolveExistingDeNovoGenerator(initialValues));
            if (initialValues.bindcraft2_settings && typeof initialValues.bindcraft2_settings === 'object' && !Array.isArray(initialValues.bindcraft2_settings)) {
                setBc2Settings(initialValues.bindcraft2_settings as BC2Request);
            }
            setDeNovoStageSelection(hydrateDeNovoStageSelection(initialValues));
        }
    }, [initialValues, setBc2Settings, setFampnnOverrides]);

    const { setCdrIndelConfig } = refinement;
    const { availableDesignLoops, availableDesignLoopKey } = framework;
    useEffect(() => {
        const allowedLoops = new Set(availableDesignLoops);
        setSelectedCDRLoops((current) => {
            const filtered = Array.from(current).filter((loopId) => allowedLoops.has(loopId));
            if (filtered.length === 0) return new Set(availableDesignLoops);
            if (filtered.length === current.size && filtered.every((loopId) => current.has(loopId))) return current;
            return new Set(filtered);
        });
        setCdrIndelConfig((current) => {
            const filteredLoops = current.loop_ids.filter((loopId) => allowedLoops.has(loopId));
            const nextLoops = filteredLoops.length > 0 ? filteredLoops : availableDesignLoops;
            if (nextLoops.length === current.loop_ids.length && nextLoops.every((loopId, index) => current.loop_ids[index] === loopId)) return current;
            return { ...current, loop_ids: nextLoops };
        });
    }, [availableDesignLoopKey, availableDesignLoops, setCdrIndelConfig, setSelectedCDRLoops]);

    const applyRefinementPreset = (preset: RefinementPreset) => {
        refinement.setRefinementPreset(preset);
        refinement.setUseManualMutagenesis(preset === 'manual_mutagenesis');
        if (preset === 'manual_mutagenesis') {
            const nextPredictor: MutagenesisPredictor = settings.structureValidator === 'protenix'
                ? 'protenix'
                : settings.structureValidator === 'opendde'
                    ? 'opendde'
                    : settings.structureValidator === 'esmfold2'
                        ? 'esmfold2'
                        : 'boltz2';
            refinement.setManualMutagenesisConfig((current) => ({
                ...current,
                predictor: nextPredictor,
            }));
            refinement.setCdrIndelConfig((current) => ({
                ...current,
                predictor: nextPredictor,
            }));
            refinement.setMutagenesisLaunchMode('seeded_refinement');
            return;
        }
        if (preset === 'full_loop') {
            settings.setSeqDesigner((current) => (current === 'none' ? 'fampnn' : current));
            settings.setRunStructureValidation(true);
            return;
        }
        if (preset === 'fampnn_only') {
            settings.setSeqDesigner('fampnn');
            settings.setRunStructureValidation(false);
            settings.updateRunFrustratometer(false);
            settings.setQualitySettings((current) => applyPpiFlowStageMode(current, 'off'));
            settings.setInteractiveWorkflow(true);
            settings.setInteractiveGateStage('post_fampnn');
            return;
        }
        if (preset === 'validation_only') {
            settings.setSeqDesigner('none');
            settings.setRunStructureValidation(true);
            settings.updateRunFrustratometer(false);
            settings.setQualitySettings((current) => applyPpiFlowStageMode(current, 'off'));
            settings.setInteractiveWorkflow(true);
            settings.setInteractiveGateStage('post_structure_validation');
            return;
        }
        if (preset === 'ppiflow_only') {
            settings.setSeqDesigner('none');
            settings.setRunStructureValidation(false);
            settings.updateRunFrustratometer(false);
            settings.setQualitySettings((current) => applyPpiFlowStageMode(
                current,
                current.ppiflow_stage_mode !== 'off'
                    ? current.ppiflow_stage_mode
                    : (refinement.refinementSourceIsPpiFlow ? 'post_ppiflow' : 'post_rfantibody'),
            ));
            settings.setInteractiveWorkflow(false);
        }
    };

    useCloneHydration(initialValues, refinement.isRefinementMode, {
        ...settings,
        ...generators,
        setFrameworkType: framework.setFrameworkType,
        queueRestoredSelection: target.queueRestoredSelection,
        restoreTargetFromSaved: target.restoreTargetFromSaved,
        restoreFrameworkPreview: framework.restoreFrameworkPreview,
    });

    const authoringDraft = buildAuthoringDraft({
        ...settings,
        ...generators,
        retainedDraft,
        isRefinementMode: refinement.isRefinementMode,
        roundDraft,
        initialInvocationDraft,
        legacyBinderRoundMode,
        requestedBc2Settings: bc2.requestedBc2Settings,
        deNovoGenerator,
        deNovoStageSelection,
        frameworkType: framework.frameworkType,
        sabdabFramework: framework.sabdabFramework,
        customFrameworkPath: framework.customFrameworkPath,
        customFrameworkSource: framework.customFrameworkSource,
        frameworkProtection: framework.frameworkProtection,
        uploadedPath: target.uploadedPath,
        targetSource: target.targetSource,
        selectedTargetModel: target.selectedTargetModel,
        selectedChain: target.selectedChain,
        selectedResidues: target.selectedResidues,
    });

    const serializedDraft = JSON.stringify(authoringDraft);
    const lastReportedDraft = useRef<string | null>(null);
    useEffect(() => {
        const timer = setTimeout(() => {
            if (onDraftChange && lastReportedDraft.current !== serializedDraft) {
                lastReportedDraft.current = serializedDraft;
                onDraftChange(JSON.parse(serializedDraft));
            }
        }, 0);
        return () => clearTimeout(timer);
    }, [serializedDraft, onDraftChange]);

    const submission = useAntibodyDenovoSubmission({
        navigate,
        onSubmitRequest,
        authoringDraft,
        requestedBc2Settings: bc2.requestedBc2Settings,
        roundDraft,
        initialInvocationDraft,
        legacyBinderRoundMode,
        validateInput: {
            ...settings,
            isRefinementMode: refinement.isRefinementMode,
            deNovoGenerator,
            parsedTargetStructure: target.parsedTargetStructure,
            selectedTargetModel: target.selectedTargetModel,
            selectedChain: target.selectedChain,
            selectedResidues: target.selectedResidues,
            targetPdb: target.targetPdb,
            targetSource: target.targetSource,
            uploadedPath: target.uploadedPath,
            useManualMutagenesis: refinement.useManualMutagenesis,
        },
        pipelineInput: {
            ...settings,
            isRefinementMode: refinement.isRefinementMode,
            binderRound: roundDraft.binder_round,
            initialInvocationDraft,
            legacyBinderRoundMode,
            selectedTargetModel: target.selectedTargetModel,
            selectedChain: target.selectedChain,
            frameworkType: framework.frameworkType,
        },
        boltzgenInput: {
            ...settings,
            ...generators,
            selectedChain: target.selectedChain,
            sabdabFramework: framework.sabdabFramework,
            customFrameworkPath: framework.customFrameworkPath,
        },
        ppiflowInput: {
            ...settings,
            ...generators,
            selectedChain: target.selectedChain,
            selectedTargetModel: target.selectedTargetModel,
            sabdabFramework: framework.sabdabFramework,
            customFrameworkPath: framework.customFrameworkPath,
        },
        parsedChains: target.parsedChains,
        customFrameworkFile: framework.customFrameworkFile,
        customFrameworkPath: framework.customFrameworkPath,
        setCustomFrameworkPath: framework.setCustomFrameworkPath,
        sabdabFramework: framework.sabdabFramework,
        setSabdabFramework: framework.setSabdabFramework,
        ppiflowSeedInputDir: generators.ppiflowSeedInputDir,
        ppiflowSeedComplexPath: generators.ppiflowSeedComplexPath,
        resolveTargetPdbPathForLaunch: target.resolveTargetPdbPathForLaunch,
        resolvePpiFlowSeedPathForLaunch: generators.resolvePpiFlowSeedPathForLaunch,
        loadSabdabFrameworkFile: framework.loadSabdabFrameworkFile,
        handleFileUpload: target.handleFileUpload,
        triggerBoltzgenPreview: generators.boltzgenPreviewMutation.mutateAsync,
        refinementParentJobId: refinement.refinementParentJobId,
        refinementDesignIds: refinement.refinementDesignIds,
        refinementReviewFilterSetId: refinement.refinementReviewFilterSetId,
        mutagenesisMethod: refinement.mutagenesisMethod,
        mutagenesisLaunchMode: refinement.mutagenesisLaunchMode,
        manualMutagenesisConfig: refinement.manualMutagenesisConfig,
        cdrIndelConfig: refinement.cdrIndelConfig,
    });

    const openNativeRoute = onOpenNativeRoute ? (route: BinderNativeRoute) => {
        if (deNovoGenerator === 'bindcraft2') {
            if (route.sources) onOpenNativeRoute(route);
            else { bc2.setNativeScaffoldHandoff(false); bc2.setPendingNativeRoute(route); }
            return;
        }
        const path = target.targetSource?.path || target.uploadedPath;
        const frameworkPath = framework.sabdabFramework?.filePath || framework.customFrameworkPath;
        const targetReference = path
            ? {
                ...(target.targetSource ?? { type: 'upload' as const, name: path.split('/').pop() || path }),
                path,
                name: target.targetSource?.name || path.split('/').pop() || path,
            }
            : undefined;
        const handoffModelNumber = target.availableTargetModels.length === 1
            && target.availableTargetModels[0]?.modelNumber === target.selectedTargetModel
            ? undefined
            : target.selectedTargetModel;
        onOpenNativeRoute({
            ...route,
            sources: route.sources ?? {
                ...(path ? {
                    target: {
                        reference: targetReference,
                        path,
                        name: targetReference?.name,
                        source: target.targetSource?.type,
                        modelNumber: handoffModelNumber,
                        chain: target.selectedChain,
                        residues: Array.from(target.selectedResidues),
                    },
                } : {}),
                ...(frameworkPath ? { framework: { path: frameworkPath } } : {}),
            },
        });
    } : undefined;

    const workspaceSections = buildWorkspaceSections(deNovoGenerator);
    const sectionHidden = (section: string) =>
        !refinement.isRefinementMode && workspaceSection !== (deNovoGenerator === 'ppiflow' && section === 'operations' ? 'generation' : section);
    const launchReasons = buildLaunchReasons({
        ...settings,
        isSubmitting: submission.submitMutation.isPending || submission.launchMutagenesisMutation.isPending,
        isUploading: target.isUploading,
        isRefinementMode: refinement.isRefinementMode,
        refinementHasLaunchSource: refinement.refinementHasLaunchSource,
        deNovoGenerator,
        hasTarget: Boolean(target.targetPdb || target.targetSource?.path || target.uploadedPath),
        selectedResiduesCount: target.selectedResidues.size,
        hasPpiFlowSeedLaunchInput: generators.hasPpiFlowSeedLaunchInput,
        useManualMutagenesis: refinement.useManualMutagenesis,
    });

    return {
        ...settings,
        onBack, onOpenNativeRoute, onLoadTemplate, initialValues, initialEngineChooserOpen, location, gpuOptions,
        retainedDraft, setRetainedDraft, roundDraft, setRoundDraft,
        initialInvocationDraft, setInitialInvocationDraft, legacyBinderRoundMode, setLegacyBinderRoundMode, hasHistoricalValues,
        workspaceSection, setWorkspaceSection,
        deNovoGenerator, setDeNovoGenerator, selectDeNovoGenerator, deNovoStageSelection, setDeNovoStageSelection,
        applyRefinementPreset, authoringDraft, openNativeRoute, workspaceSections, sectionHidden, launchReasons,
        refinement, target, framework, generators, bc2, submission,
    };
};

export type AntibodyDenovoController = ReturnType<typeof useAntibodyDenovoController>;
