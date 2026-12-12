import { useEffect, useMemo, useRef, useState } from 'react';
import { useQuery } from '@tanstack/react-query';
import type { BoltzConstraint, BoltzProperty } from '../../components/BoltzChemistryControls';
import { hydrateEsmfold2Settings } from '../../components/esmfold2Settings';
import {
    hydrateOpenDDESettings,
    type OpenDDEDistanceConstraint,
    type OpenDDESettings,
    type OpenDDETfgConstraint,
} from '../../components/openddeChemistry';
import { hydrateColabfoldMsaSettings, hydrateMsaProvider, hydrateNeurosnapMsaSettings, type SavedMsaProvider } from '../../lib/msaPolicy';
import { clampColabfoldBatchSize, DEFAULT_COLABFOLD_API_HOST, DEFAULT_COLABFOLD_BATCH_SIZE } from '../../lib/msaPrefetchApi';
import { api, fetchModelById, isExecutionTargetPool } from '../../lib/api';
import { normalizeMsaHubProviders } from '../../components/msaHubTypes';
import {
    DEFAULT_STRUCTURE_MSA_PROVIDER,
    deriveBoltzCpGpuLaunchSettings,
    getBoltzQualityPresetValues,
    getBoltzQualitySliderState,
    resolveStructureLaunchConfig,
    type StructurePredictorSelection,
} from '../../components/structurePredictionUiState.js';
import { useLiveGpuCatalog } from '../../components/useLiveGpuCatalog';
import { resolveInitialGpuPinningState } from '../../components/gpuToggleState.js';
import { useModelIntegrationConfig } from '../../components/ModelIntegrationControl';
import { hydrateFrustratometerSettings } from '../../lib/frustratometerApi';
import {
    applyModelIntegrationChoice,
    applyModelIntegrationDefault,
    createModelIntegrationSelection,
} from '../../components/modelIntegrationControlState';
import type { TargetGeometryMode } from './types';

const normalizeProtenixModel = () => 'protenix-v2';
const clampShardedGpuCount = (raw: unknown): number => {
    const parsed = Number.parseInt(String(raw ?? 1), 10);
    return Number.isFinite(parsed) ? Math.max(1, Math.min(16, parsed)) : 1;
};

export function useStructurePredictionModelState(initialValues?: Record<string, UntypedApiValue>) {
    const boltzModelQuery = useQuery({ queryKey: ['model', 'boltz2'], queryFn: () => fetchModelById('boltz2') });
    const conditioningMethods: string[] = boltzModelQuery.data?.data?.params?.find(
        (field: { name: string }) => field.name === 'boltz_method',
    )?.enum ?? [];
    const frustratometerIntegrationQuery = useModelIntegrationConfig('pytorch_frustratometer');
    const launchConfig = resolveStructureLaunchConfig(initialValues);
    const [predictor, setPredictor] = useState<StructurePredictorSelection>(
        (launchConfig.forcedPredictor || initialValues?.pred_method as StructurePredictorSelection | undefined) || 'boltz',
    );
    const { gpuOptions, executionTargetId, telemetryRefusal, refreshGpuTelemetry } = useLiveGpuCatalog({
        followExecutionTarget: true, requireFresh: true, enabled: predictor !== 'boltz_api',
    });
    const initialBoltzCpSizeCp = Number.parseInt(String(initialValues?.size_cp ?? initialValues?.bcp_size_cp ?? 4), 10);
    const initialBoltzCpSeed = initialValues?.esmfold2_editor_settings ? initialValues?.bcp_seed : initialValues?.seed ?? initialValues?.bcp_seed;
    const isPoolTarget = isExecutionTargetPool(executionTargetId);
    const initialPlacementMatches = !isPoolTarget && (initialValues?.execution_target_id ?? null) === (executionTargetId ?? null);
    const initialGpuPinningState = resolveInitialGpuPinningState(initialPlacementMatches ? initialValues : undefined);

    const [jobName, setJobName] = useState(initialValues?.name || initialValues?.job_name || 'structure_prediction');
    const isDeNovoContinuation = Boolean(initialValues?._continuation_chains);
    const initialFrustratometerSelection = createModelIntegrationSelection(isDeNovoContinuation ? false : initialValues?.run_frustratometer, !isDeNovoContinuation);
    const frustratometerSelectionRef = useRef(initialFrustratometerSelection);
    const [selectedFrustratometer, setRunFrustratometer] = useState(initialFrustratometerSelection.value);
    const runFrustratometer = !isDeNovoContinuation && selectedFrustratometer;
    const [frustratometerSettings, setFrustratometerSettings] = useState(() => hydrateFrustratometerSettings(initialValues?.frustratometer_settings));
    const configuredFrustratometerDefault = frustratometerIntegrationQuery.data?.workflows?.structure_prediction?.default_enabled;
    useEffect(() => {
        if (isDeNovoContinuation) return;
        const previous = frustratometerSelectionRef.current;
        const next = applyModelIntegrationDefault(previous, configuredFrustratometerDefault);
        frustratometerSelectionRef.current = next;
        if (next !== previous) setRunFrustratometer(next.value);
    }, [configuredFrustratometerDefault, isDeNovoContinuation]);
    const updateRunFrustratometer = (checked: boolean) => {
        const next = applyModelIntegrationChoice(frustratometerSelectionRef.current, checked);
        frustratometerSelectionRef.current = next;
        setRunFrustratometer(next.value);
    };

    const [pinnedGpus, setPinnedGpus] = useState(initialGpuPinningState.pinnedGpus);
    const [lockGpus, setLockGpus] = useState(initialGpuPinningState.lockGpus);
    const placementOwner = useRef(executionTargetId);
    const [useSavedGpuIds, setUseSavedGpuIds] = useState(initialPlacementMatches);
    useEffect(() => {
        if (placementOwner.current === executionTargetId) return;
        placementOwner.current = executionTargetId;
        setPinnedGpus([]);
        setLockGpus(false);
        setUseSavedGpuIds(false);
    }, [executionTargetId]);
    const isPlacementStale = () => placementOwner.current !== executionTargetId;
    const clearGpuPinning = () => { setPinnedGpus([]); setLockGpus(false); };

    const initialBoltzUseMsa = launchConfig.showMsaControls ? (initialValues?.boltz_use_msa ?? true) : false;
    const [boltzUseMsa, setBoltzUseMsa] = useState(initialBoltzUseMsa);
    const [boltzRecyclingSteps, setBoltzRecyclingSteps] = useState(initialValues?.boltz_recycling_steps ?? 3);
    const [boltzSamplingSteps, setBoltzSamplingSteps] = useState(initialValues?.boltz_sampling_steps ?? getBoltzQualityPresetValues('max').samplingSteps);
    const [boltzNumSamples, setBoltzNumSamples] = useState(initialValues?.boltz_num_samples ?? 1);
    const [boltzUsePotentials, setBoltzUsePotentials] = useState(initialValues?.boltz_use_potentials ?? false);
    const [boltzMethod, setBoltzMethod] = useState(initialValues?.boltz_method || '');
    const [boltzMaxParallelSamples, setBoltzMaxParallelSamples] = useState(initialValues?.boltz_max_parallel_samples ?? 1);
    const [boltzGpuCount, setBoltzGpuCount] = useState(() => clampShardedGpuCount(initialValues?.boltz_gpu_count));
    const [boltzTargetGeometryMode, setBoltzTargetGeometryMode] = useState<TargetGeometryMode>(
        initialValues?.boltz_target_geometry_mode || (initialValues?.boltz_anchor_target ? 'conditioned' : 'flexible'),
    );
    const [boltzSeed, setBoltzSeed] = useState(String(initialValues?.boltz_seed ?? ''));
    const [boltzConstraints, setBoltzConstraints] = useState<BoltzConstraint[] | undefined>(() => structuredClone(initialValues?.constraints));
    const [boltzProperties, setBoltzProperties] = useState<BoltzProperty[] | undefined>(() => structuredClone(initialValues?.properties));

    const [protenixModelWeights, setProtenixModelWeights] = useState(normalizeProtenixModel());
    const [protenixSeeds, setProtenixSeeds] = useState(initialValues?.protenix_seeds || '42');
    const [protenixNSample, setProtenixNSample] = useState(initialValues?.protenix_n_sample ?? 5);
    const [protenixNStep, setProtenixNStep] = useState(initialValues?.protenix_n_step ?? 200);
    const [protenixNCycle, setProtenixNCycle] = useState(initialValues?.protenix_n_cycle ?? 10);
    const [protenixGpuCount, setProtenixGpuCount] = useState(() => clampShardedGpuCount(initialValues?.protenix_gpu_count));
    const savedProtenixUseTemplate: boolean | undefined = initialValues?.protenix_use_template;
    const [protenixUseMsa, setProtenixUseMsa] = useState(initialValues?.protenix_use_msa ?? true);
    const [protenixTargetGeometryMode, setProtenixTargetGeometryMode] = useState<TargetGeometryMode>(
        initialValues?.protenix_target_geometry_mode || (initialValues?.protenix_anchor_target ? 'conditioned' : 'flexible'),
    );
    const [numParallelJobs, setNumParallelJobs] = useState(initialValues?.num_parallel_jobs ?? 1);
    const [bcpCpTopology, setBcpCpTopology] = useState<'2d' | '1d' | undefined>(initialValues?.cp_topology ?? initialValues?.bcp_cp_topology);
    const [bcpRequestedSizeCp, setBcpRequestedSizeCp] = useState(Number.isFinite(initialBoltzCpSizeCp) && initialBoltzCpSizeCp > 0 ? initialBoltzCpSizeCp : 4);
    const [bcpOutputFormat, setBcpOutputFormat] = useState<'mmcif' | 'pdb'>(String(initialValues?.output_format ?? initialValues?.bcp_output_format ?? 'mmcif').toLowerCase() === 'pdb' ? 'pdb' : 'mmcif');
    const [bcpWriteFullPae, setBcpWriteFullPae] = useState(Boolean(initialValues?.write_full_pae ?? initialValues?.bcp_write_full_pae ?? false));
    const [bcpSeed, setBcpSeed] = useState(initialBoltzCpSeed != null ? String(initialBoltzCpSeed) : '');
    const [esmfold2Settings, setEsmfold2Settings] = useState(() => hydrateEsmfold2Settings(initialValues?.esmfold2_editor_settings ?? initialValues));
    const initialIsOpendde = String(initialValues?.pred_method ?? initialValues?.model_id ?? '').trim().toLowerCase() === 'opendde';
    const [openddeSettings, setOpenddeSettings] = useState<OpenDDESettings>(() => hydrateOpenDDESettings(initialValues?.opendde_editor_settings ?? initialValues));
    const [openddeDistanceConstraint, setOpenddeDistanceConstraint] = useState<OpenDDEDistanceConstraint | undefined>(() => structuredClone(initialValues?.opendde_distance_constraint ?? initialValues?.distance_constraint));
    const [openddeTfgConstraint, setOpenddeTfgConstraint] = useState<OpenDDETfgConstraint | undefined>(() => structuredClone(initialValues?.opendde_tfg_constraint ?? (initialIsOpendde ? initialValues?.constraint : undefined)));
    const [allowRetries, setAllowRetries] = useState(initialValues?.allow_retries ?? false);

    const [showMsaOptions, setShowMsaOptions] = useState(false);
    const [msaPreset] = useState<'maximum' | 'balanced' | 'fast'>(initialValues?.msa_preset || 'fast');
    const [msaForceRefresh, setMsaForceRefresh] = useState(false);
    const [msaCacheOnly, setMsaCacheOnly] = useState(initialValues?.msa_cache_only ?? false);
    const [msaAllowEmptyFallback, setMsaAllowEmptyFallback] = useState(initialValues?.msa_allow_empty_fallback ?? false);
    const [msaProvider, setMsaProvider] = useState<SavedMsaProvider>(
        hydrateMsaProvider(initialValues?.msa_provider ?? (['none', 'esm'].includes(initialValues?.protenix_msa_backend) ? undefined : initialValues?.protenix_msa_backend) ?? (initialValues?.opendde_msa_backend === 'none' ? undefined : initialValues?.opendde_msa_backend) ?? DEFAULT_STRUCTURE_MSA_PROVIDER),
    );
    const [msaBackend, setMsaBackend] = useState<string>(initialValues?.protenix_msa_backend ?? msaProvider);
    const [colabfoldMsa, setColabfoldMsa] = useState(() => hydrateColabfoldMsaSettings(initialValues ?? {}));
    const [neurosnapMsa, setNeurosnapMsa] = useState(() => hydrateNeurosnapMsaSettings(initialValues ?? {}));
    const [colabfoldApiHost, setColabfoldApiHost] = useState<string>(initialValues?.colabfold_api_host || DEFAULT_COLABFOLD_API_HOST);
    const [colabfoldBatchSize, setColabfoldBatchSize] = useState<number>(() =>
        clampColabfoldBatchSize(initialValues?.colabfold_batch_size, DEFAULT_COLABFOLD_BATCH_SIZE),
    );
    const [msaPrefetchFirst, setMsaPrefetchFirst] = useState<boolean>(Boolean(initialValues?.msa_prefetch_first ?? false));
    const [colabfoldApiMinInterval, setColabfoldApiMinInterval] = useState<number>(initialValues?.colabfold_api_min_interval ?? 6);
    const [colabfoldApiPollInterval, setColabfoldApiPollInterval] = useState<number>(initialValues?.colabfold_api_poll_interval ?? 6);
    const msaHubProvidersQuery = useQuery({
        queryKey: ['msa-hub-providers'],
        queryFn: ({ signal }) => api.get<unknown>('/api/msa/providers', { signal }).then(({ data }) => normalizeMsaHubProviders(data)),
        enabled: showMsaOptions && (msaProvider === 'colabfold_api' || msaProvider === 'auto'),
        retry: false,
    });
    const colabfoldEndpointConfigurable = msaHubProvidersQuery.data?.find((item) => item.id === 'colabfold_api')?.endpoint_configurable === true;

    const boltzCpFallbackGpuIds = useMemo(() => {
        const explicitGpuIdsText = String(initialValues?.gpu_ids ?? initialValues?.bcp_gpu_ids ?? '').trim();
        return (useSavedGpuIds ? explicitGpuIdsText : '') || gpuOptions.map((gpu) => gpu.index).join(',');
    }, [gpuOptions, useSavedGpuIds, initialValues?.gpu_ids, initialValues?.bcp_gpu_ids]);
    const boltzCpGpuSettings = deriveBoltzCpGpuLaunchSettings({
        pinnedGpus, requestedSizeCp: bcpRequestedSizeCp, cpTopology: bcpCpTopology, fallbackGpuIds: boltzCpFallbackGpuIds,
    });
    const boltzQualityState = getBoltzQualitySliderState({ samplingSteps: boltzSamplingSteps, recyclingSteps: boltzRecyclingSteps });

    return {
        conditioningMethods, frustratometerIntegration: frustratometerIntegrationQuery.data,
        launchConfig, predictor, setPredictor, gpuOptions, executionTargetId, isPoolTarget, telemetryRefusal, refreshGpuTelemetry,
        jobName, setJobName, runFrustratometer, updateRunFrustratometer, frustratometerSettings, setFrustratometerSettings,
        pinnedGpus, setPinnedGpus, lockGpus, setLockGpus, clearGpuPinning, isPlacementStale,
        boltzUseMsa, setBoltzUseMsa, boltzRecyclingSteps, setBoltzRecyclingSteps, boltzSamplingSteps, setBoltzSamplingSteps,
        boltzNumSamples, setBoltzNumSamples, boltzUsePotentials, setBoltzUsePotentials, boltzMethod, setBoltzMethod,
        boltzMaxParallelSamples, setBoltzMaxParallelSamples, boltzGpuCount, setBoltzGpuCount, boltzTargetGeometryMode, setBoltzTargetGeometryMode,
        boltzSeed, setBoltzSeed, boltzConstraints, setBoltzConstraints, boltzProperties, setBoltzProperties,
        protenixModelWeights, setProtenixModelWeights, protenixSeeds, setProtenixSeeds, protenixNSample, setProtenixNSample,
        protenixNStep, setProtenixNStep, protenixNCycle, setProtenixNCycle, protenixGpuCount, setProtenixGpuCount, savedProtenixUseTemplate,
        protenixUseMsa, setProtenixUseMsa, protenixTargetGeometryMode, setProtenixTargetGeometryMode,
        numParallelJobs, setNumParallelJobs, bcpCpTopology, setBcpCpTopology, bcpRequestedSizeCp, setBcpRequestedSizeCp,
        bcpOutputFormat, setBcpOutputFormat, bcpWriteFullPae, setBcpWriteFullPae, bcpSeed, setBcpSeed,
        esmfold2Settings, setEsmfold2Settings, allowRetries, setAllowRetries,
        initialIsOpendde, openddeSettings, setOpenddeSettings,
        openddeDistanceConstraint, setOpenddeDistanceConstraint,
        openddeTfgConstraint, setOpenddeTfgConstraint,
        showMsaOptions, setShowMsaOptions, msaPreset, msaForceRefresh, setMsaForceRefresh,
        msaCacheOnly, setMsaCacheOnly, msaAllowEmptyFallback, setMsaAllowEmptyFallback,
        msaProvider, setMsaProvider, msaBackend, setMsaBackend, colabfoldMsa, setColabfoldMsa, neurosnapMsa, setNeurosnapMsa,
        colabfoldApiHost, setColabfoldApiHost, colabfoldBatchSize, setColabfoldBatchSize,
        msaPrefetchFirst, setMsaPrefetchFirst,
        colabfoldApiMinInterval, setColabfoldApiMinInterval,
        colabfoldApiPollInterval, setColabfoldApiPollInterval, colabfoldEndpointConfigurable,
        boltzCpGpuSettings, boltzQualityState,
    };
}
