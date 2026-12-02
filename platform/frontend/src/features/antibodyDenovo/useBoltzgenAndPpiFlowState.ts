import { useEffect, useState } from 'react';
import { useMutation } from '@tanstack/react-query';
import { previewBoltzGenDesignSpec, uploadFile, type BoltzGenPreviewResponse } from '../../lib/api';
import { resolveBoltzgenReferencePreviewEnabled } from '../../components/antibodyDenovoBoltzgenScaffold';
import { DEFAULT_BOLTZGEN_VHH_FRAMEWORK } from './helpers';
import type { BoltzgenCheckpointMode, BoltzgenScaffoldSource } from './types';

interface UseBoltzgenAndPpiFlowStateParams {
    initialValues?: Record<string, UntypedApiValue>;
    selectedChain: string | null;
    setIsUploading: (uploading: boolean) => void;
}

export const useBoltzgenAndPpiFlowState = ({
    initialValues,
    selectedChain,
    setIsUploading,
}: UseBoltzgenAndPpiFlowStateParams) => {
    const [boltzgenUseFrameworkTemplate, setBoltzgenUseFrameworkTemplate] = useState(
        initialValues?.boltzgen_use_framework_template !== false
    );
    const [boltzgenScaffoldSource, setBoltzgenScaffoldSource] = useState<BoltzgenScaffoldSource>(
        (initialValues?.boltzgen_scaffold_source as BoltzgenScaffoldSource) || 'default_ensemble'
    );
    const [boltzgenNanobodyFramework, setBoltzgenNanobodyFramework] = useState(
        initialValues?.boltzgen_nanobody_framework || DEFAULT_BOLTZGEN_VHH_FRAMEWORK
    );
    const [boltzgenScaffoldLength, setBoltzgenScaffoldLength] = useState(
        initialValues?.boltzgen_scaffold_length || '100-135'
    );
    const [boltzgenBatchSize, setBoltzgenBatchSize] = useState(
        initialValues?.boltzgen_batch_size ?? initialValues?.batch_size ?? 1
    );
    const [boltzgenParallelMode, setBoltzgenParallelMode] = useState(Boolean(initialValues?.boltzgen_parallel_mode));
    const [boltzgenDesignsPerJob, setBoltzgenDesignsPerJob] = useState(initialValues?.boltzgen_designs_per_job ?? 100);
    const [boltzgenReuseExisting, setBoltzgenReuseExisting] = useState(Boolean(initialValues?.boltzgen_reuse));
    const [boltzgenCdrH1Length, setBoltzgenCdrH1Length] = useState(initialValues?.boltzgen_cdr_h1_length || '5-8');
    const [boltzgenCdrH2Length, setBoltzgenCdrH2Length] = useState(initialValues?.boltzgen_cdr_h2_length || '6-10');
    const [boltzgenCdrH3Length, setBoltzgenCdrH3Length] = useState(initialValues?.boltzgen_cdr_h3_length || '12-18');
    const [showBoltzgenFrameworkBrowser, setShowBoltzgenFrameworkBrowser] = useState(false);
    const [boltzgenViewReferenceStructure, setBoltzgenViewReferenceStructure] = useState(
        () => resolveBoltzgenReferencePreviewEnabled(initialValues)
    );
    const [boltzgenCheckpointMode, setBoltzgenCheckpointMode] = useState<BoltzgenCheckpointMode>(
        (initialValues?.boltzgen_checkpoint_mode as BoltzgenCheckpointMode) || 'both'
    );
    const [boltzgenSkipInverseFolding, setBoltzgenSkipInverseFolding] = useState(
        Boolean(initialValues?.boltzgen_skip_inverse_folding)
    );
    const [boltzgenInverseFoldAvoid, setBoltzgenInverseFoldAvoid] = useState<string>(
        initialValues?.boltzgen_inverse_fold_avoid || ''
    );
    const [boltzgenInverseFoldNumSequences, setBoltzgenInverseFoldNumSequences] = useState(
        initialValues?.boltzgen_inverse_fold_num_sequences ?? 1
    );
    const [boltzgenAvoidCysteine, setBoltzgenAvoidCysteine] = useState(
        initialValues?.boltzgen_avoid_cysteine ?? true
    );
    const [boltzgenStepScale, setBoltzgenStepScale] = useState<number | ''>(initialValues?.boltzgen_step_scale ?? 1.8);
    const [boltzgenNoiseScale, setBoltzgenNoiseScale] = useState<number | ''>(initialValues?.boltzgen_noise_scale ?? 0.98);
    const [boltzgenBudget, setBoltzgenBudget] = useState<number | ''>(initialValues?.boltzgen_budget ?? 50);
    const [boltzgenAlpha, setBoltzgenAlpha] = useState(initialValues?.boltzgen_alpha ?? 0.01);
    const [boltzgenMaxRmsd, setBoltzgenMaxRmsd] = useState<number | ''>(initialValues?.boltzgen_max_rmsd ?? 2.0);
    const [boltzgenMinPlddt, setBoltzgenMinPlddt] = useState<number | ''>(initialValues?.boltzgen_min_plddt ?? '');
    const [boltzgenMinConfScore, setBoltzgenMinConfScore] = useState<number | ''>(initialValues?.boltzgen_min_conf_score ?? '');
    const [boltzgenFilterBiased, setBoltzgenFilterBiased] = useState(initialValues?.boltzgen_filter_biased !== false);
    const [boltzgenMetricsOverride, setBoltzgenMetricsOverride] = useState(initialValues?.boltzgen_metrics_override || '');
    const [boltzgenAdditionalFilters, setBoltzgenAdditionalFilters] = useState(initialValues?.boltzgen_additional_filters || '');
    const [boltzgenSizeBuckets, setBoltzgenSizeBuckets] = useState(initialValues?.boltzgen_size_buckets || '');
    const [showBoltzgenPreview, setShowBoltzgenPreview] = useState(false);
    const [boltzgenPreview, setBoltzgenPreview] = useState<BoltzGenPreviewResponse | null>(null);

    const [ppiflowSeedComplexFile, setPpiflowSeedComplexFile] = useState<File | null>(null);
    const [ppiflowSeedComplexPath, setPpiflowSeedComplexPath] = useState<string | null>(
        typeof initialValues?.ppiflow_seed_complex_path === 'string' ? initialValues.ppiflow_seed_complex_path : null
    );
    const [ppiflowSeedInputDir, setPpiflowSeedInputDir] = useState<string>(
        typeof initialValues?.ppiflow_seed_input_dir === 'string'
            ? initialValues.ppiflow_seed_input_dir
            : (typeof initialValues?.selected_input_dir === 'string' && String(initialValues?.stage_family || '').trim().toLowerCase() === 'ppiflow'
                ? initialValues.selected_input_dir
                : '')
    );
    const [ppiflowSeedAntibodyChains, setPpiflowSeedAntibodyChains] = useState<string>(
        typeof initialValues?.antibody_chains === 'string' && initialValues.antibody_chains.trim()
            ? initialValues.antibody_chains
            : 'H'
    );
    const [ppiflowSeedAntigenChains, setPpiflowSeedAntigenChains] = useState<string>(
        typeof initialValues?.antigen_chains === 'string' && initialValues.antigen_chains.trim()
            ? initialValues.antigen_chains
            : (typeof initialValues?.selected_chain === 'string' ? initialValues.selected_chain : '')
    );
    const hasPpiFlowSeedLaunchInput = Boolean(
        ppiflowSeedInputDir.trim() || ppiflowSeedComplexFile || ppiflowSeedComplexPath?.trim()
    );

    useEffect(() => {
        if (!selectedChain || ppiflowSeedAntigenChains.trim()) return;
        setPpiflowSeedAntigenChains(selectedChain);
    }, [selectedChain, ppiflowSeedAntigenChains]);

    const boltzgenPreviewMutation = useMutation({
        mutationFn: async (payload: { params: Record<string, UntypedApiValue>; validate?: boolean }) => previewBoltzGenDesignSpec(payload),
        onSuccess: (response) => {
            setBoltzgenPreview(response.data);
            setShowBoltzgenPreview(true);
        },
        onError: (error: UntypedApiValue) => {
            const detail = error.response?.data?.detail;
            const message = typeof detail === 'object' ? JSON.stringify(detail, null, 2) : (detail || error.message);
            window.alert('BoltzGen preview failed:\n' + message);
        },
    });

    const resolvePpiFlowSeedPathForLaunch = async (): Promise<{ seedComplexPath?: string; seedInputDir?: string }> => {
        const seedInputDir = ppiflowSeedInputDir.trim();
        if (seedInputDir) {
            return { seedInputDir };
        }

        let seedComplexPath = ppiflowSeedComplexPath?.trim() || '';
        if (!seedComplexPath && ppiflowSeedComplexFile) {
            setIsUploading(true);
            try {
                const response = await uploadFile('inputs/antibody', ppiflowSeedComplexFile);
                seedComplexPath = response.data?.path || `inputs/antibody/${ppiflowSeedComplexFile.name}`;
            } finally {
                setIsUploading(false);
            }
            setPpiflowSeedComplexPath(seedComplexPath);
        }

        if (!seedComplexPath) {
            throw new Error('Choose a seed complex PDB or provide a seed input directory before launching PPIFlow.');
        }

        return { seedComplexPath };
    };

    return {
        boltzgenUseFrameworkTemplate,
        setBoltzgenUseFrameworkTemplate,
        boltzgenScaffoldSource,
        setBoltzgenScaffoldSource,
        boltzgenNanobodyFramework,
        setBoltzgenNanobodyFramework,
        boltzgenScaffoldLength,
        setBoltzgenScaffoldLength,
        boltzgenBatchSize,
        setBoltzgenBatchSize,
        boltzgenParallelMode,
        setBoltzgenParallelMode,
        boltzgenDesignsPerJob,
        setBoltzgenDesignsPerJob,
        boltzgenReuseExisting,
        setBoltzgenReuseExisting,
        boltzgenCdrH1Length,
        setBoltzgenCdrH1Length,
        boltzgenCdrH2Length,
        setBoltzgenCdrH2Length,
        boltzgenCdrH3Length,
        setBoltzgenCdrH3Length,
        showBoltzgenFrameworkBrowser,
        setShowBoltzgenFrameworkBrowser,
        boltzgenViewReferenceStructure,
        setBoltzgenViewReferenceStructure,
        boltzgenCheckpointMode,
        setBoltzgenCheckpointMode,
        boltzgenSkipInverseFolding,
        setBoltzgenSkipInverseFolding,
        boltzgenInverseFoldAvoid,
        setBoltzgenInverseFoldAvoid,
        boltzgenInverseFoldNumSequences,
        setBoltzgenInverseFoldNumSequences,
        boltzgenAvoidCysteine,
        setBoltzgenAvoidCysteine,
        boltzgenStepScale,
        setBoltzgenStepScale,
        boltzgenNoiseScale,
        setBoltzgenNoiseScale,
        boltzgenBudget,
        setBoltzgenBudget,
        boltzgenAlpha,
        setBoltzgenAlpha,
        boltzgenMaxRmsd,
        setBoltzgenMaxRmsd,
        boltzgenMinPlddt,
        setBoltzgenMinPlddt,
        boltzgenMinConfScore,
        setBoltzgenMinConfScore,
        boltzgenFilterBiased,
        setBoltzgenFilterBiased,
        boltzgenMetricsOverride,
        setBoltzgenMetricsOverride,
        boltzgenAdditionalFilters,
        setBoltzgenAdditionalFilters,
        boltzgenSizeBuckets,
        setBoltzgenSizeBuckets,
        showBoltzgenPreview,
        setShowBoltzgenPreview,
        boltzgenPreview,
        setBoltzgenPreview,
        boltzgenPreviewMutation,
        ppiflowSeedComplexFile,
        setPpiflowSeedComplexFile,
        ppiflowSeedComplexPath,
        setPpiflowSeedComplexPath,
        ppiflowSeedInputDir,
        setPpiflowSeedInputDir,
        ppiflowSeedAntibodyChains,
        setPpiflowSeedAntibodyChains,
        ppiflowSeedAntigenChains,
        setPpiflowSeedAntigenChains,
        hasPpiFlowSeedLaunchInput,
        resolvePpiFlowSeedPathForLaunch,
    };
};
