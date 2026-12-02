import { useEffect, useState } from 'react';
import { useMutation } from '@tanstack/react-query';
import {
    analyzeLoopCandidates,
    continueProteinLocalReview,
    launchAntibodyIteration,
    launchManualMutagenesis,
    type AntibodyCdrIndelConfig,
    type AntibodyIterationAction,
    type ManualMutagenesisConfig,
} from '../../../lib/api';
import {
    cloneDefaultFrustratometerSettings,
    hydrateFrustratometerSettings,
    type FrustratometerSettings,
} from '../../../lib/frustratometerApi';
import { inferDesignOutputSource } from '../../../components/designOutputSource';
import {
    saveAntibodyRefinementLaunchState,
    type AntibodyRefinementLaunchState,
} from '../../../lib/refinementLaunchState';
import { getErrorMessage } from '../metricHelpers';
import type { SavedReviewFilterSet } from '../types';
import type { ResultsCoreState } from './useResultsCoreState';
import type { ResultsJobsState } from './useResultsJobs';
import type { ResultsDesignsState } from './useResultsDesigns';
import type { ResultsTableProjectionState } from './useResultsTableProjection';

export function useResultsRefinement(core: ResultsCoreState, jobsState: ResultsJobsState, designsState: ResultsDesignsState, tableProjection: ResultsTableProjectionState) {
    const { navigate, location, queryClient, selectedJobId, destinationLaunchContextId, selectedDesignIds, setIterationMessage, outputSourceFilter, sortField, sortDir } = core;
    const { activeJob, availableCdrLoopIds } = jobsState;
    const { reviewSelectionRequired, activeRfArtifactGroup, designs } = designsState;
    const { totalDesigns, tableDesigns, loadedSavedReviewFilterSet, activeLaunchReviewFilterSetId, canLaunchWorkingSet } = tableProjection;
    const [showCdrIndelModal, setShowCdrIndelModal] = useState(false);
    const [showManualMutagenesisModal, setShowManualMutagenesisModal] = useState(false);
    const [cdrIndelConfig, setCdrIndelConfig] = useState<AntibodyCdrIndelConfig>({
        loop_ids: [],
        variants_per_design: 10,
        allow_insertions: true,
        allow_deletions: true,
        indel_sizes: [1, 2],
        indel_probability: 0.1,
        allowed_aas: [], // Empty means all allowed
        predictor: 'protenix',
        msa_provider: 'colabfold_api',
    });
    const [manualMutagenesisConfig, setManualMutagenesisConfig] = useState<ManualMutagenesisConfig & { mutation_sets_text: string }>({
        chain_id: '',
        mutation_sets: [],
        mutation_sets_text: '',
        predictor: 'protenix',
        msa_provider: 'colabfold_api',
    });

    const [pipelineOverrides, setPipelineOverrides] = useState({
        run_structure_validation: false,
        structure_validator: 'boltz2',
        run_ppiflow: false,
        maturation_redesign_temp: 0.01,
        lock_target_chains: true,
        lock_antibody_framework: true,
        run_frustratometer: false,
        interactive_gating: true,
    });
    const [frustratometerSettings, setFrustratometerSettings] = useState<FrustratometerSettings>(() => (
        cloneDefaultFrustratometerSettings()
    ));
    const workflowOnlyRefinement = true;
    const [showParamOverrides, setShowParamOverrides] = useState(false);

    useEffect(() => {
        const params = activeJob?.params;
        if (!params) return;
        const persisted = params.frustratometer_settings;
        if (persisted !== undefined) {
            try {
                setFrustratometerSettings(hydrateFrustratometerSettings(persisted));
            } catch {
                setFrustratometerSettings(cloneDefaultFrustratometerSettings());
            }
        }
        if (typeof params.run_frustratometer === 'boolean') {
            setPipelineOverrides((current) => ({
                ...current,
                run_frustratometer: params.run_frustratometer as boolean,
            }));
        }
    }, [activeJob?.id]);
    useEffect(() => {
        const heavyLoops = availableCdrLoopIds.filter((loopId) => loopId.startsWith('H'));
        const preferredLoop = heavyLoops.includes('H3') ? ['H3'] : heavyLoops.slice(0, 1);
        const fallbackLoops = preferredLoop.length > 0 ? preferredLoop : availableCdrLoopIds.slice(0, 1);
        setCdrIndelConfig((current) => ({
            ...current,
            loop_ids: (() => {
                const kept = current.loop_ids.filter((loopId) => availableCdrLoopIds.includes(loopId));
                return kept.length > 0 ? kept : fallbackLoops;
            })(),
        }));
    }, [availableCdrLoopIds]);

    useEffect(() => {
        const antibodyChains = String(activeJob?.params?.antibody_chains || '')
            .split(',')
            .map((value) => value.trim().toUpperCase())
            .filter(Boolean);
        const preferredChain = antibodyChains[0] || '';
        if (!preferredChain) return;
        setManualMutagenesisConfig((current) => current.chain_id ? current : { ...current, chain_id: preferredChain });
    }, [activeJob?.params?.antibody_chains]);

    const openPipelineReorchestration = (savedFilterSet?: SavedReviewFilterSet | null) => {
        if (!activeJob) {
            setIterationMessage({ kind: 'error', text: 'Select a job before opening Antibody Refinement.' });
            return;
        }
        if (reviewSelectionRequired && !savedFilterSet) {
            setIterationMessage({ kind: 'error', text: 'Select a live RF review set or saved dataset before opening Antibody Refinement.' });
            return;
        }

        const launchDesignIds = savedFilterSet ? [] : selectedDesignIds;
        const resolvedSavedFilterSet = savedFilterSet ?? (launchDesignIds.length === 0 ? loadedSavedReviewFilterSet : null);
        if (launchDesignIds.length === 0 && !resolvedSavedFilterSet) {
            setIterationMessage({
                kind: 'error',
                text: 'Select at least one design or load a saved dataset before opening Antibody Refinement.',
            });
            return;
        }

        const savedFilterState = resolvedSavedFilterSet?.filter_state ?? {};
        const savedSourceArtifactGroup = savedFilterState.rf_review_set === 'raw'
            ? 'raw'
            : savedFilterState.rf_review_set === 'filtered'
                ? 'filtered'
                : null;
        const savedSourceOutputFilter = typeof savedFilterState.output_source_filter === 'string'
            ? savedFilterState.output_source_filter
            : null;
        const savedSourceSortField = typeof savedFilterState.sort_field === 'string'
            ? savedFilterState.sort_field
            : null;
        const savedSourceSortDir = savedFilterState.sort_dir === 'desc' ? 'desc' : 'asc';
        const savedDatasetCount = resolvedSavedFilterSet?.design_ids?.length
            ?? resolvedSavedFilterSet?.visible_count
            ?? null;
        const launchDesignIdSet = launchDesignIds.length > 0 ? new Set(launchDesignIds) : null;
        const selectedLaunchDesigns = launchDesignIdSet
            ? designs.filter((design) => launchDesignIdSet.has(design.id))
            : [];
        const selectedLaunchSourceFilters = Array.from(new Set(
            selectedLaunchDesigns.map((design) => inferDesignOutputSource(design as UntypedApiValue))
        ));
        const launchSourceOutputFilter = resolvedSavedFilterSet
            ? savedSourceOutputFilter
            : selectedLaunchSourceFilters.length === 1
                ? selectedLaunchSourceFilters[0]
                : outputSourceFilter;
        const refinementLaunchState: AntibodyRefinementLaunchState = {
            refinementMode: true,
            sourceJobId: activeJob.id,
            sourceArtifactGroup: resolvedSavedFilterSet ? savedSourceArtifactGroup : activeRfArtifactGroup,
            sourceOutputSourceFilter: launchSourceOutputFilter,
            sourceSortField: resolvedSavedFilterSet ? savedSourceSortField : sortField,
            sourceSortDir: resolvedSavedFilterSet ? savedSourceSortDir : sortDir,
            sourceVisibleCount: resolvedSavedFilterSet ? savedDatasetCount : tableDesigns.length,
            sourceTotalCount: resolvedSavedFilterSet ? savedDatasetCount : totalDesigns,
            selectedDesignIds: launchDesignIds.length > 0 ? launchDesignIds : undefined,
            sourceSavedFilterSetId: resolvedSavedFilterSet?.id,
            sourceSavedFilterSetName: resolvedSavedFilterSet?.name,
            sourceSavedFilterSetCreatedAt: resolvedSavedFilterSet?.created_at,
            sourceSavedFilterSetDesignCount: savedDatasetCount,
            reviewFilterSetId: resolvedSavedFilterSet?.id,
            reviewFilterSetName: resolvedSavedFilterSet?.name,
            reviewFilterSetCreatedAt: resolvedSavedFilterSet?.created_at,
            reviewFilterSetDesignCount: savedDatasetCount,
        };

        saveAntibodyRefinementLaunchState(refinementLaunchState);

        const refinementQuery = new URLSearchParams({ template: 'binder_design', refinement: '1', return_to: `${location.pathname}${location.search}${location.hash}` });
        for (const key of ['launch_context_id', 'project_id', 'setup_context_id']) {
            const value = new URLSearchParams(location.search).get(key);
            if (value) refinementQuery.set(key, value);
        }
        navigate(`/submit?${refinementQuery}`, {
            state: {
                refinementMode: true,
                sourceJobId: activeJob.id,
                sourceArtifactGroup: refinementLaunchState.sourceArtifactGroup,
                sourceOutputSourceFilter: refinementLaunchState.sourceOutputSourceFilter,
                sourceSortField: refinementLaunchState.sourceSortField,
                sourceSortDir: refinementLaunchState.sourceSortDir,
                sourceVisibleCount: refinementLaunchState.sourceVisibleCount,
                sourceTotalCount: refinementLaunchState.sourceTotalCount,
                sourceSavedFilterSetId: refinementLaunchState.sourceSavedFilterSetId,
                sourceSavedFilterSetName: refinementLaunchState.sourceSavedFilterSetName,
                sourceSavedFilterSetCreatedAt: refinementLaunchState.sourceSavedFilterSetCreatedAt,
                sourceSavedFilterSetDesignCount: refinementLaunchState.sourceSavedFilterSetDesignCount,
                reviewFilterSetId: refinementLaunchState.reviewFilterSetId,
                reviewFilterSetName: refinementLaunchState.reviewFilterSetName,
                reviewFilterSetCreatedAt: refinementLaunchState.reviewFilterSetCreatedAt,
                reviewFilterSetDesignCount: refinementLaunchState.reviewFilterSetDesignCount,
            }
        });
    };

    const launchIterationMutation = useMutation({
        mutationFn: async ({
            action,
            cdrIndelConfig,
            paramOverrides,
            frustratometerSettings: iterationFrustratometerSettings,
        }: {
            action: AntibodyIterationAction;
            cdrIndelConfig?: AntibodyCdrIndelConfig;
            paramOverrides?: Record<string, unknown>;
            frustratometerSettings?: FrustratometerSettings;
        }) => {
            if (!selectedJobId) {
                throw new Error('Select a job before launching a new round.');
            }
            if (!canLaunchWorkingSet) {
                throw new Error('Select at least one design or load a saved dataset before launching a new round.');
            }
            return launchAntibodyIteration({
                source_job_id: selectedJobId,
                design_ids: selectedDesignIds,
                review_filter_set_id: activeLaunchReviewFilterSetId,
                action,
                cdr_indel_config: cdrIndelConfig,
                param_overrides: paramOverrides,
                frustratometer_settings: iterationFrustratometerSettings,
            });
        },
        onSuccess: (response) => {
            const launchedJobs = response.data.launched_jobs.length > 0
                ? response.data.launched_jobs
                : [response.data.launched_job];
            const launchedSummary = launchedJobs
                .map((job) => `${job.name} (${job.id})`)
                .join(', ');
            setIterationMessage({
                kind: 'success',
                text: `${response.data.message} New jobs: ${launchedSummary}.`,
            });
            setShowCdrIndelModal(false);
            queryClient.invalidateQueries({ queryKey: ['jobs'] });
            queryClient.invalidateQueries({ queryKey: ['jobs', 'include_children'] });
        },
        onError: (error) => {
            setIterationMessage({
                kind: 'error',
                text: getErrorMessage(error),
            });
        },
    });

    const launchManualMutagenesisMutation = useMutation({
        mutationFn: async () => {
            if (!selectedJobId) {
                throw new Error('Select a job before launching a new round.');
            }
            if (!canLaunchWorkingSet) {
                throw new Error('Select at least one design or load a saved dataset before launching a new round.');
            }
            const mutationSets = manualMutagenesisConfig.mutation_sets_text
                .split('\n')
                .map((entry) => entry.trim())
                .filter(Boolean);
            if (mutationSets.length === 0) {
                throw new Error('Add at least one manual mutation set, one per line.');
            }
            return launchManualMutagenesis({
                source_job_id: selectedJobId,
                design_ids: selectedDesignIds,
                review_filter_set_id: activeLaunchReviewFilterSetId,
                config: {
                    chain_id: manualMutagenesisConfig.chain_id?.trim() || undefined,
                    mutation_sets: mutationSets,
                    predictor: manualMutagenesisConfig.predictor,
                    msa_provider: manualMutagenesisConfig.msa_provider,
                },
            });
        },
        onSuccess: (response) => {
            const launchedJob = response.data.launched_job;
            setIterationMessage({
                kind: 'success',
                text: `${response.data.message} New job: ${launchedJob.name} (${launchedJob.id}).`,
            });
            setShowManualMutagenesisModal(false);
            queryClient.invalidateQueries({ queryKey: ['jobs'] });
            queryClient.invalidateQueries({ queryKey: ['jobs', 'include_children'] });
        },
        onError: (error) => {
            setIterationMessage({
                kind: 'error',
                text: getErrorMessage(error),
            });
        },
    });

    const continueProteinLocalReviewMutation = useMutation({
        mutationFn: async () => {
            if (!selectedJobId) {
                throw new Error('Select a paused Protein Local Redesign job before continuing.');
            }
            const designIds = selectedDesignIds.length > 0
                ? selectedDesignIds
                : (loadedSavedReviewFilterSet?.design_ids ?? []);
            if (!designIds.length) {
                throw new Error('Select at least one design or load a saved dataset before continuing.');
            }
            return continueProteinLocalReview(selectedJobId, designIds);
        },
        onSuccess: (response) => {
            setIterationMessage({
                kind: 'success',
                text: `${response.data.message} New job: ${response.data.new_job_name} (${response.data.new_job_id}).`,
            });
            queryClient.invalidateQueries({ queryKey: ['jobs'] });
            queryClient.invalidateQueries({ queryKey: ['jobs', 'include_children'] });
        },
        onError: (error) => {
            setIterationMessage({
                kind: 'error',
                text: getErrorMessage(error),
            });
        },
    });

    const [frustraLoopTarget, setFrustraLoopTarget] = useState<string | null>(null);
    const frustraLoopMutation = useMutation({
        mutationFn: async () => {
            if (!selectedJobId) throw new Error('Select a resequence job first.');
            const chosen = new Set(selectedDesignIds);
            const validDesignIds = designs.filter(design => chosen.has(design.id) && design.pdb_path).map(design => design.id);
            const designIds = validDesignIds.length > 0 ? validDesignIds : selectedDesignIds;
            if (!designIds.length) throw new Error('Select at least one design to analyze.');
            return analyzeLoopCandidates(selectedJobId, designIds, {
                execution_target_id: frustraLoopTarget,
                launch_context_id: destinationLaunchContextId,
                settings: frustratometerSettings,
            });
        },
        onSuccess: (response) => {
            setIterationMessage({ kind: 'success', text: `PyTorch Frustratometer analysis queued for ${response.data.analyses.length} design(s).` });
            queryClient.invalidateQueries({ queryKey: ['jobs'] });
        },
        onError: (error) => setIterationMessage({ kind: 'error', text: getErrorMessage(error) }),
    });

    const launchBusy = launchIterationMutation.isPending || launchManualMutagenesisMutation.isPending || continueProteinLocalReviewMutation.isPending;
    const manualMutationSetCount = manualMutagenesisConfig.mutation_sets_text
        .split('\n')
        .map((entry) => entry.trim())
        .filter(Boolean).length;
    return { showCdrIndelModal, setShowCdrIndelModal, showManualMutagenesisModal, setShowManualMutagenesisModal, cdrIndelConfig, setCdrIndelConfig, manualMutagenesisConfig, setManualMutagenesisConfig, pipelineOverrides, setPipelineOverrides, frustratometerSettings, setFrustratometerSettings, workflowOnlyRefinement, showParamOverrides, setShowParamOverrides, openPipelineReorchestration, launchIterationMutation, launchManualMutagenesisMutation, continueProteinLocalReviewMutation, frustraLoopTarget, setFrustraLoopTarget, frustraLoopMutation, launchBusy, manualMutationSetCount };
}

export type ResultsRefinementState = ReturnType<typeof useResultsRefinement>;
