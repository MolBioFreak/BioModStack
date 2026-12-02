import { useCallback, useState } from 'react';
import { useMutation, useQueryClient } from '@tanstack/react-query';
import type { NavigateFunction } from 'react-router-dom';
import {
    completeCurrentLaunchContext,
    launchAntibodyIteration,
    launchManualMutagenesis,
    submitJob,
    uploadFile,
} from '../../lib/api';
import { clearAntibodyRefinementLaunchState } from '../../lib/refinementLaunchState';
import type { BC2Request } from '../../components/BindCraft2Settings';
import type { SelectedFramework } from '../../components/FrameworkBrowser';
import type { Chain } from '../../utils/pdbUtils';
import type { hydrateBinderRound } from '../../lib/binderRound';
import type { InitialInvocationDraft } from '../../lib/binderInvocationPlan';
import { REFINEMENT_RF_OVERRIDE_KEYS } from './helpers';
import {
    buildBc2CampaignRequest,
    buildBoltzgenWorkflowRequest,
    buildPpiFlowWorkflowRequest,
    buildStandaloneBoltzgenParams,
    type BoltzgenParamsInput,
    type PpiFlowGeneratorParamsInput,
} from './generatorPayloads';
import {
    buildPipelineWorkflowRequest,
    type PipelineWorkflowRequestInput,
} from './pipelineRequest';
import {
    buildWorkflowRequestPreview,
    validateWorkflowDraft,
    type ValidateWorkflowDraftInput,
} from './workflowValidation';
import type {
    AntibodyDenovoTemplateProps,
    CdrIndelConfig,
    ManualMutagenesisConfig,
    MutagenesisLaunchMode,
    MutagenesisMethod,
} from './types';

export interface SubmissionHookParams {
    navigate: NavigateFunction;
    onSubmitRequest?: AntibodyDenovoTemplateProps['onSubmitRequest'];
    authoringDraft: Record<string, UntypedApiValue>;
    requestedBc2Settings: BC2Request;
    roundDraft: ReturnType<typeof hydrateBinderRound>;
    initialInvocationDraft: InitialInvocationDraft;
    legacyBinderRoundMode: boolean;
    validateInput: ValidateWorkflowDraftInput;
    pipelineInput: PipelineWorkflowRequestInput;
    boltzgenInput: BoltzgenParamsInput;
    ppiflowInput: PpiFlowGeneratorParamsInput;
    parsedChains: Chain[];
    customFrameworkFile: File | null;
    customFrameworkPath: string | null;
    setCustomFrameworkPath: (v: string | null) => void;
    sabdabFramework: SelectedFramework | null;
    setSabdabFramework: (updater: (prev: SelectedFramework | null) => SelectedFramework | null) => void;
    ppiflowSeedInputDir: string;
    ppiflowSeedComplexPath: string | null;
    resolveTargetPdbPathForLaunch: (allowSkipFallback?: boolean, skipFallbackPath?: string) => Promise<string>;
    resolvePpiFlowSeedPathForLaunch: () => Promise<{ seedComplexPath?: string; seedInputDir?: string }>;
    loadSabdabFrameworkFile: (pdbCode: string, fallbackName: string) => Promise<{ file: File; url: string; filePath?: string }>;
    handleFileUpload: (file: File) => Promise<string>;
    triggerBoltzgenPreview: (payload: { params: Record<string, UntypedApiValue>; validate?: boolean }) => Promise<unknown>;
    refinementParentJobId: string | undefined;
    refinementDesignIds: string[] | undefined;
    refinementReviewFilterSetId: string | undefined;
    mutagenesisMethod: MutagenesisMethod;
    mutagenesisLaunchMode: MutagenesisLaunchMode;
    manualMutagenesisConfig: ManualMutagenesisConfig;
    cdrIndelConfig: CdrIndelConfig;
}

export const useAntibodyDenovoSubmission = (params: SubmissionHookParams) => {
    const queryClient = useQueryClient();
    const { navigate, onSubmitRequest, authoringDraft } = params;
    const [validationError, setValidationError] = useState<string | null>(null);
    const clearValidationError = useCallback(() => setValidationError(null), []);

    const submitMutation = useMutation({
        mutationFn: async (data: UntypedApiValue) => (
            onSubmitRequest ? onSubmitRequest(data, authoringDraft) : submitJob(data)
        ),
        onSuccess: async (response) => {
            clearAntibodyRefinementLaunchState();
            queryClient.invalidateQueries({ queryKey: ['jobs'] });
            navigate(await completeCurrentLaunchContext(response.data) ?? '/');
        },
    });

    const launchMutagenesisMutation = useMutation({
        mutationFn: async (data: UntypedApiValue) => launchManualMutagenesis(data),
        onSuccess: async (response) => {
            clearAntibodyRefinementLaunchState();
            queryClient.invalidateQueries({ queryKey: ['jobs'] });
            navigate(await completeCurrentLaunchContext(response.data) ?? '/');
        },
    });

    const initialRoundAttachment = params.legacyBinderRoundMode
        ? { legacyBinderRoundMode: true as const, binderRound: params.roundDraft.binder_round }
        : { legacyBinderRoundMode: false as const, initialInvocationDraft: params.initialInvocationDraft };

    const bc2CampaignRequest = buildBc2CampaignRequest(
        params.pipelineInput.jobName,
        params.requestedBc2Settings,
        initialRoundAttachment,
    );

    const handleBoltzgenPreview = async () => {
        setValidationError(null);
        const { targetPdb, targetSource, uploadedPath, selectedResidues } = params.validateInput;
        const { boltzgenUseFrameworkTemplate, boltzgenScaffoldSource } = params.boltzgenInput;
        if (!targetPdb && !targetSource?.path && !uploadedPath) {
            setValidationError('Choose a target structure before previewing the BoltzGen design spec.');
            return;
        }
        if (
            boltzgenUseFrameworkTemplate &&
            boltzgenScaffoldSource === 'selected_scaffold' &&
            !params.sabdabFramework?.pdbCode &&
            !params.customFrameworkPath
        ) {
            setValidationError('Select a SAbDab framework or switch the scaffold source before previewing the BoltzGen design spec.');
            return;
        }

        try {
            const pdbPath = await params.resolveTargetPdbPathForLaunch(false);
            const epitopeString = Array.from(selectedResidues).sort().join(',');
            const previewParams = buildStandaloneBoltzgenParams(params.boltzgenInput, pdbPath, epitopeString);
            await params.triggerBoltzgenPreview({ params: previewParams, validate: true });
        } catch (error: UntypedApiValue) {
            const detail = error?.response?.data?.detail;
            const message = typeof detail === 'object' ? JSON.stringify(detail) : (detail || error?.message || String(error));
            setValidationError(`BoltzGen preview failed: ${message}`);
        }
    };

    const handleSubmit = async () => {
        const {
            effectiveSeqDesigner,
            fampnnError,
            selectedResidues,
            isRefinementMode,
            deNovoGenerator,
            useManualMutagenesis,
        } = params.validateInput;

        setValidationError(null);
        if (effectiveSeqDesigner === 'fampnn' && fampnnError) {
            setValidationError(fampnnError);
            return;
        }
        let draft;
        try {
            draft = validateWorkflowDraft(params.validateInput);
        } catch (error) {
            setValidationError(error instanceof Error ? error.message : 'Invalid antibody draft');
            return;
        }
        const { hasResolvedTarget } = draft;

        try {
            const epitopeString = Array.from(selectedResidues).sort().join(',');
            const pdbPath = hasResolvedTarget || isRefinementMode
                ? await params.resolveTargetPdbPathForLaunch(isRefinementMode, isRefinementMode ? 'refinement_mode' : undefined)
                : undefined;

            if (!isRefinementMode && deNovoGenerator === 'boltzgen') {
                if (
                    params.boltzgenInput.boltzgenUseFrameworkTemplate &&
                    params.boltzgenInput.boltzgenScaffoldSource === 'selected_scaffold' &&
                    !params.sabdabFramework?.pdbCode &&
                    !params.customFrameworkPath
                ) {
                    setValidationError('Select a SAbDab framework or switch the scaffold source before launching BoltzGen.');
                    return;
                }
                if (!pdbPath) {
                    throw new Error('Failed to determine target PDB path for BoltzGen launch.');
                }
                await submitMutation.mutateAsync(buildBoltzgenWorkflowRequest(
                    params.pipelineInput.jobName,
                    params.pipelineInput.pinnedGpus,
                    initialRoundAttachment,
                    params.boltzgenInput,
                    pdbPath,
                    epitopeString,
                ));
                return;
            }

            if (!isRefinementMode && deNovoGenerator === 'ppiflow') {
                const seedLaunch = await params.resolvePpiFlowSeedPathForLaunch();
                await submitMutation.mutateAsync(buildPpiFlowWorkflowRequest(
                    params.pipelineInput.jobName,
                    params.pipelineInput.pinnedGpus,
                    initialRoundAttachment,
                    params.ppiflowInput,
                    pdbPath,
                    epitopeString,
                    seedLaunch,
                ));
                return;
            }

            const { frameworkType } = params.pipelineInput;
            let frameworkPath = frameworkType === 'sabdab'
                ? (params.sabdabFramework?.filePath || params.customFrameworkPath)
                : params.customFrameworkPath;
            let effectiveFrameworkType: string = frameworkType;
            let effectiveAntibodyType = frameworkType === 'nanobody' ? 'vhh' : 'scfv';

            if (frameworkType === 'custom' && params.customFrameworkFile && !frameworkPath) {
                const response = await uploadFile('inputs/antibody', params.customFrameworkFile);
                frameworkPath = response.data?.path || `inputs/antibody/${params.customFrameworkFile.name}`;
                params.setCustomFrameworkPath(frameworkPath);
                console.log('[ANTIBODY_DENOVO] Custom framework uploaded:', frameworkPath, response);
                effectiveAntibodyType = 'custom';
            } else if (frameworkType === 'sabdab' && params.sabdabFramework?.pdbCode) {
                try {
                    effectiveFrameworkType = 'custom';
                    effectiveAntibodyType = !params.sabdabFramework.lChain ? 'vhh' : 'fab';
                    frameworkPath = frameworkPath || params.sabdabFramework.filePath || null;

                    if (!frameworkPath) {
                        const hydrated = await params.loadSabdabFrameworkFile(
                            params.sabdabFramework.pdbCode,
                            `${params.sabdabFramework.pdbCode}_framework.pdb`
                        );
                        frameworkPath = hydrated.filePath || await params.handleFileUpload(hydrated.file);
                        params.setCustomFrameworkPath(frameworkPath);
                        params.setSabdabFramework((prev) => prev ? { ...prev, filePath: frameworkPath || prev.filePath } : prev);
                    }
                } catch (err) {
                    console.error('[ANTIBODY_DENOVO] Failed to process SAbDab framework:', err);
                    setValidationError(`Failed to prepare SAbDab framework ${params.sabdabFramework.pdbCode}. Please try a different one or use the Nanobody preset.`);
                    return;
                }
            }

            const jobData = buildPipelineWorkflowRequest(
                params.pipelineInput,
                pdbPath,
                epitopeString,
                frameworkPath,
                effectiveFrameworkType,
                effectiveAntibodyType,
            );

            if (isRefinementMode && params.refinementParentJobId && (params.refinementDesignIds?.length || params.refinementReviewFilterSetId)) {
                const refinementOverrides = { ...jobData.params } as Record<string, UntypedApiValue>;
                for (const key of REFINEMENT_RF_OVERRIDE_KEYS) {
                    delete refinementOverrides[key];
                }
                refinementOverrides.rfantibody_screen_reference_scope = params.pipelineInput.rfantibodyScreenReferenceScope;
                if (params.pipelineInput.enableRfantibodyFilter) {
                    refinementOverrides.enable_rfantibody_filter = true;
                    refinementOverrides.rfantibody_min_epitope_contacts = params.pipelineInput.rfantibodyMinEpitopeContacts;
                    refinementOverrides.rfantibody_max_epitope_distance = params.pipelineInput.rfantibodyMaxEpitopeDistance;
                    refinementOverrides.rfantibody_min_target_contacts = params.pipelineInput.rfantibodyMinTargetContacts;
                    if (params.pipelineInput.rfantibodyMaxTargetDistance > 0) {
                        refinementOverrides.rfantibody_max_target_distance = params.pipelineInput.rfantibodyMaxTargetDistance;
                    }
                    refinementOverrides.rfantibody_max_epitope_centroid_distance = params.pipelineInput.rfantibodyMaxEpitopeCentroidDistance;
                    refinementOverrides.rfantibody_contact_distance_threshold = params.pipelineInput.rfantibodyContactDistanceThreshold;
                    refinementOverrides.rfantibody_target_contact_distance_threshold = params.pipelineInput.rfantibodyTargetContactDistanceThreshold;
                }

                if (useManualMutagenesis) {
                    if (params.mutagenesisMethod === 'cdr_indels') {
                        if (params.cdrIndelConfig.loop_ids.length === 0) {
                            setValidationError('Select at least one CDR loop before launching a CDR indel round.');
                            return;
                        }
                        if (!params.cdrIndelConfig.allow_insertions && !params.cdrIndelConfig.allow_deletions) {
                            setValidationError('Enable insertions, deletions, or both before launching a CDR indel round.');
                            return;
                        }

                        const response = await launchAntibodyIteration({
                            source_job_id: params.refinementParentJobId,
                            action: params.mutagenesisLaunchMode === 'seeded_refinement' ? 'mutation_seeded_refinement' : 'cdr_indel_round',
                            design_ids: params.refinementDesignIds ?? [],
                            review_filter_set_id: params.refinementReviewFilterSetId,
                            cdr_indel_config: params.cdrIndelConfig as unknown as Parameters<typeof launchAntibodyIteration>[0]['cdr_indel_config'],
                            param_overrides: refinementOverrides,
                        });
                        clearAntibodyRefinementLaunchState();
                        queryClient.invalidateQueries({ queryKey: ['jobs'] });
                        navigate(await completeCurrentLaunchContext(response.data) ?? '/');
                        return;
                    }

                    const mutationSets = params.manualMutagenesisConfig.mutation_sets_text
                        .split('\n')
                        .map((entry) => entry.trim())
                        .filter(Boolean);
                    if (mutationSets.length === 0) {
                        setValidationError('Add at least one manual mutation set, one per line, before launching.');
                        return;
                    }

                    if (params.mutagenesisLaunchMode === 'seeded_refinement') {
                        const response = await launchAntibodyIteration({
                            source_job_id: params.refinementParentJobId,
                            action: 'mutation_seeded_refinement',
                            design_ids: params.refinementDesignIds ?? [],
                            review_filter_set_id: params.refinementReviewFilterSetId,
                            manual_mutagenesis_config: {
                                chain_id: params.manualMutagenesisConfig.chain_id.trim() || undefined,
                                mutation_sets: mutationSets,
                                predictor: params.manualMutagenesisConfig.predictor as unknown as 'boltz2' | 'protenix',
                                msa_provider: params.manualMutagenesisConfig.msa_provider,
                            },
                            param_overrides: refinementOverrides,
                        });
                        clearAntibodyRefinementLaunchState();
                        queryClient.invalidateQueries({ queryKey: ['jobs'] });
                        navigate(await completeCurrentLaunchContext(response.data) ?? '/');
                        return;
                    }

                    await launchMutagenesisMutation.mutateAsync({
                        source_job_id: params.refinementParentJobId,
                        design_ids: params.refinementDesignIds ?? [],
                        review_filter_set_id: params.refinementReviewFilterSetId,
                        config: {
                            chain_id: params.manualMutagenesisConfig.chain_id.trim() || undefined,
                            mutation_sets: mutationSets,
                            predictor: params.manualMutagenesisConfig.predictor,
                            msa_provider: params.manualMutagenesisConfig.msa_provider,
                        },
                        param_overrides: refinementOverrides,
                    });
                    return;
                }

                const response = await launchAntibodyIteration({
                    source_job_id: params.refinementParentJobId,
                    action: 'ui_refinement',
                    design_ids: params.refinementDesignIds ?? [],
                    review_filter_set_id: params.refinementReviewFilterSetId,
                    param_overrides: refinementOverrides,
                });
                clearAntibodyRefinementLaunchState();
                queryClient.invalidateQueries({ queryKey: ['jobs'] });
                navigate(await completeCurrentLaunchContext(response.data) ?? '/');
                return;
            }

            await submitMutation.mutateAsync(jobData);
        } catch (error) {
            console.error('[ANTIBODY_DENOVO] Submission failed', error);
            const failed = error as { response?: { data?: { detail?: unknown } }; message?: string };
            const detail = failed?.response?.data?.detail;
            const message = typeof detail === 'string'
                ? detail
                : detail
                    ? JSON.stringify(detail)
                    : (failed?.message || 'Submission failed');
            setValidationError(message);
        }
    };

    const workflowRequest = buildWorkflowRequestPreview({
        validateInput: params.validateInput,
        pipelineInput: params.pipelineInput,
        boltzgenInput: params.boltzgenInput,
        ppiflowInput: params.ppiflowInput,
        parsedChains: params.parsedChains,
        customFrameworkFile: params.customFrameworkFile,
        customFrameworkPath: params.customFrameworkPath,
        sabdabFramework: params.sabdabFramework,
        ppiflowSeedInputDir: params.ppiflowSeedInputDir,
        ppiflowSeedComplexPath: params.ppiflowSeedComplexPath,
    });

    return {
        submitMutation,
        launchMutagenesisMutation,
        bc2CampaignRequest,
        handleBoltzgenPreview,
        handleSubmit,
        workflowRequest,
        validationError,
        setValidationError,
        clearValidationError,
    };
};
