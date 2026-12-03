import type { SelectedFramework } from '../../components/FrameworkBrowser';
import type { QualitySettings, PPIFlowRegionMode } from '../../components/QualitySettingsPanel';
import type { BC2Request } from '../../components/BindCraft2Settings';
import type { hydrateBinderRound } from '../../lib/binderRound';
import { initialInvocationEnvelope, type InitialInvocationDraft } from '../../lib/binderInvocationPlan';
import { serializeSabdabFramework } from './helpers';
import type { BoltzgenCheckpointMode, BoltzgenScaffoldSource, StructureValidator } from './types';

export interface BoltzgenParamsInput {
    numDesigns: number;
    boltzgenBatchSize: number;
    boltzgenScaffoldLength: string;
    boltzgenCdrH1Length: string;
    boltzgenCdrH2Length: string;
    boltzgenCdrH3Length: string;
    boltzgenUseFrameworkTemplate: boolean;
    boltzgenScaffoldSource: BoltzgenScaffoldSource;
    boltzgenNanobodyFramework: string;
    boltzgenParallelMode: boolean;
    boltzgenDesignsPerJob: number;
    boltzgenReuseExisting: boolean;
    boltzgenCheckpointMode: BoltzgenCheckpointMode;
    boltzgenSkipInverseFolding: boolean;
    boltzgenInverseFoldAvoid: string;
    boltzgenInverseFoldNumSequences: number;
    boltzgenAvoidCysteine: boolean;
    boltzgenStepScale: number | '';
    boltzgenNoiseScale: number | '';
    boltzgenBudget: number | '';
    boltzgenAlpha: number;
    boltzgenMaxRmsd: number | '';
    boltzgenMinPlddt: number | '';
    boltzgenMinConfScore: number | '';
    boltzgenFilterBiased: boolean;
    boltzgenMetricsOverride: string;
    boltzgenAdditionalFilters: string;
    boltzgenSizeBuckets: string;
    selectedChain: string | null;
    pinnedGpus: number[];
    lockGpus: boolean;
    interactiveWorkflow: boolean;
    customOutputDir: string;
    sabdabFramework: SelectedFramework | null;
    customFrameworkPath: string | null;
}

export const buildBoltzgenInverseFoldAvoid = (
    boltzgenAvoidCysteine: boolean,
    boltzgenInverseFoldAvoid: string,
): string | undefined => {
    if (boltzgenAvoidCysteine) {
        const avoidSet = new Set(
            boltzgenInverseFoldAvoid
                .split('')
                .map((value) => value.trim().toUpperCase())
                .filter((value) => value.match(/[A-Z]/))
        );
        avoidSet.add('C');
        return Array.from(avoidSet).join('');
    }
    return boltzgenInverseFoldAvoid.trim() || undefined;
};

export const buildStandaloneBoltzgenParams = (
    input: BoltzgenParamsInput,
    pdbPath: string,
    epitopeString: string,
): Record<string, UntypedApiValue> => {
    const boltzgenParams: Record<string, UntypedApiValue> = {
        diffusion_method: 'boltzgen',
        run_boltzgen_only: true,
        boltzgen_mode: 'nanobody_binder',
        boltzgen_protocol: 'nanobody-anything',
        boltzgen_num_designs: input.numDesigns,
        boltzgen_batch_size: Math.max(1, Number(input.boltzgenBatchSize) || 1),
        boltzgen_scaffold_length: input.boltzgenScaffoldLength,
        boltzgen_target_pdb_path: pdbPath,
        boltzgen_cdr_h1_length: input.boltzgenCdrH1Length,
        boltzgen_cdr_h2_length: input.boltzgenCdrH2Length,
        boltzgen_cdr_h3_length: input.boltzgenCdrH3Length,
        boltzgen_use_framework_template: input.boltzgenUseFrameworkTemplate,
        boltzgen_scaffold_source: input.boltzgenUseFrameworkTemplate ? input.boltzgenScaffoldSource : undefined,
        framework_type: 'nanobody',
        antibody_format: 'vhh',
        antibody_chains: 'H',
        binder_chains: 'H',
        antigen_chains: input.selectedChain || undefined,
        target_chains: input.selectedChain || undefined,
        boltzgen_binding_site_residues: epitopeString || undefined,
        epitope_residues: epitopeString || undefined,
        selected_residues: epitopeString || undefined,
        pinned_gpus: input.pinnedGpus.length > 0 ? input.pinnedGpus : undefined,
        lock_gpus: input.lockGpus && input.pinnedGpus.length > 0,
        interactive_swa: input.interactiveWorkflow,
        interactive_gating: input.interactiveWorkflow,
        interactive_gate_stage: input.interactiveWorkflow ? 'post_boltzgen' : undefined,
        stage_family: 'boltzgen',
        stage_mode: 'nanobody_binder',
        out_dir: input.customOutputDir.trim() || undefined,
        sabdab_framework: serializeSabdabFramework(input.sabdabFramework),
        custom_framework_path: input.customFrameworkPath || undefined,
        boltzgen_checkpoint_mode: input.boltzgenCheckpointMode,
        boltzgen_skip_inverse_folding: input.boltzgenSkipInverseFolding,
        boltzgen_inverse_fold_num_sequences: input.boltzgenInverseFoldNumSequences,
        boltzgen_inverse_fold_avoid: buildBoltzgenInverseFoldAvoid(
            input.boltzgenAvoidCysteine,
            input.boltzgenInverseFoldAvoid,
        ),
        boltzgen_avoid_cysteine: input.boltzgenAvoidCysteine,
        boltzgen_step_scale: input.boltzgenStepScale === '' ? null : input.boltzgenStepScale,
        boltzgen_noise_scale: input.boltzgenNoiseScale === '' ? null : input.boltzgenNoiseScale,
        boltzgen_budget: input.boltzgenBudget === '' ? null : input.boltzgenBudget,
        boltzgen_alpha: input.boltzgenAlpha,
        boltzgen_max_rmsd: input.boltzgenMaxRmsd === '' ? null : input.boltzgenMaxRmsd,
        boltzgen_min_plddt: input.boltzgenMinPlddt === '' ? null : input.boltzgenMinPlddt,
        boltzgen_min_conf_score: input.boltzgenMinConfScore === '' ? null : input.boltzgenMinConfScore,
        boltzgen_filter_biased: input.boltzgenFilterBiased,
        boltzgen_metrics_override: input.boltzgenMetricsOverride.trim() || undefined,
        boltzgen_additional_filters: input.boltzgenAdditionalFilters.trim() || undefined,
        boltzgen_size_buckets: input.boltzgenSizeBuckets.trim() || undefined,
    };

    if (
        input.boltzgenUseFrameworkTemplate &&
        input.boltzgenScaffoldSource === 'sequence_template' &&
        input.boltzgenNanobodyFramework.trim()
    ) {
        boltzgenParams.boltzgen_nanobody_framework = input.boltzgenNanobodyFramework.trim();
    }
    if (input.boltzgenParallelMode) {
        boltzgenParams.boltzgen_parallel_mode = true;
        boltzgenParams.boltzgen_designs_per_job = Math.max(1, Number(input.boltzgenDesignsPerJob) || 1);
    } else {
        boltzgenParams.boltzgen_parallel_mode = false;
    }
    if (input.boltzgenReuseExisting) {
        boltzgenParams.boltzgen_reuse = true;
    } else {
        boltzgenParams.boltzgen_reuse = false;
    }

    return boltzgenParams;
};

export interface PpiFlowGeneratorParamsInput {
    ppiflowSeedAntibodyChains: string;
    ppiflowSeedAntigenChains: string;
    selectedChain: string | null;
    selectedTargetModel: number | null;
    effectivePpiFlowBackboneLoopScope: string | undefined;
    selectedLoopList: string[];
    qualitySettings: QualitySettings;
    resolvedPpiFlowCheckpoint: string;
    ppiflowBackboneRegionMode: PPIFlowRegionMode;
    pinnedGpus: number[];
    lockGpus: boolean;
    interactiveWorkflow: boolean;
    structureValidator: StructureValidator;
    sabdabFramework: SelectedFramework | null;
    customFrameworkPath: string | null;
    customOutputDir: string;
}

export const buildStandalonePpiFlowGeneratorParams = (
    input: PpiFlowGeneratorParamsInput,
    pdbPath: string | undefined,
    epitopeString: string,
    seedLaunch: { seedComplexPath?: string; seedInputDir?: string },
): Record<string, UntypedApiValue> => {
    const antibodyChains = input.ppiflowSeedAntibodyChains.trim() || 'H';
    const antigenChains = input.ppiflowSeedAntigenChains.trim() || input.selectedChain || undefined;
    const antibodyChainList = antibodyChains
        .split(',')
        .map((value) => value.trim())
        .filter(Boolean);
    const heavyChain = antibodyChainList[0] || 'H';
    const lightChain = antibodyChainList[1] || undefined;
    const loopScope = input.effectivePpiFlowBackboneLoopScope || input.selectedLoopList.join(',');

    return {
        framework_type: 'nanobody',
        antibody_format: 'vhh',
        antibody_chains: antibodyChains,
        binder_chains: antibodyChains,
        antigen_chains: antigenChains,
        target_chains: antigenChains,
        target_pdb: pdbPath,
        target_model_number: input.selectedTargetModel || undefined,
        selected_residues: epitopeString || undefined,
        epitope_residues: epitopeString || undefined,
        stage_family: 'ppiflow',
        stage_mode: 'generator_backbone_refine',
        ppiflow_stage_mode: 'generator_backbone_refine',
        ppiflow_mode: 'backbone_refine',
        ppiflow_seed_complex_path: seedLaunch.seedComplexPath,
        ppiflow_seed_input_dir: seedLaunch.seedInputDir,
        selected_input_dir: seedLaunch.seedInputDir,
        ppiflow_samples_per_target: input.qualitySettings.ppiflow_samples_per_target,
        ppiflow_start_t: input.qualitySettings.ppiflow_start_t,
        ppiflow_retry_limit: input.qualitySettings.ppiflow_retry_limit,
        ppiflow_config: input.qualitySettings.ppiflow_config.trim() || undefined,
        ppiflow_weights_dir: input.qualitySettings.ppiflow_weights_dir.trim() || undefined,
        ppiflow_checkpoint_path: input.qualitySettings.ppiflow_checkpoint_path.trim() || undefined,
        ppiflow_checkpoint: input.resolvedPpiFlowCheckpoint || undefined,
        ppiflow_require_anchors: input.qualitySettings.ppiflow_require_anchors,
        ppiflow_rotamer_enrichment_enabled: input.qualitySettings.ppiflow_rotamer_enrichment_enabled,
        ppiflow_rotamer_shell_distance: input.qualitySettings.ppiflow_rotamer_shell_cutoff,
        ppiflow_rotamer_shell_cutoff: input.qualitySettings.ppiflow_rotamer_shell_cutoff,
        ppiflow_region_mode: input.ppiflowBackboneRegionMode,
        ppiflow_selected_loops: loopScope || undefined,
        ppiflow_objective_mode: input.qualitySettings.ppiflow_objective_mode,
        ppiflow_objective_threshold: input.qualitySettings.ppiflow_objective_threshold,
        ppiflow_backbone_region_mode: input.ppiflowBackboneRegionMode,
        ppiflow_backbone_loop_scope: loopScope || undefined,
        ppiflow_antigen_chain: antigenChains,
        ppiflow_heavy_chain: heavyChain,
        ppiflow_light_chain: lightChain,
        cdr_positions_by_loop: {},
        manual_cdr_definitions: [],
        maturation_redesign_enabled: false,
        pinned_gpus: input.pinnedGpus.length > 0 ? input.pinnedGpus : undefined,
        lock_gpus: input.lockGpus && input.pinnedGpus.length > 0,
        interactive_swa: input.interactiveWorkflow,
        interactive_gating: input.interactiveWorkflow,
        interactive_gate_stage: input.interactiveWorkflow ? 'post_ppiflow_generator' : undefined,
        structure_validator: input.structureValidator,
        sabdab_framework: serializeSabdabFramework(input.sabdabFramework),
        custom_framework_path: input.customFrameworkPath || undefined,
        out_dir: input.customOutputDir.trim() || undefined,
    };
};

export type InitialRoundAttachment =
    | { legacyBinderRoundMode: true; binderRound: ReturnType<typeof hydrateBinderRound>['binder_round'] }
    | { legacyBinderRoundMode: false; initialInvocationDraft: InitialInvocationDraft };

const initialRoundRequestFields = (round: InitialRoundAttachment) =>
    round.legacyBinderRoundMode
        ? { binder_round: round.binderRound }
        : { sequence_design: initialInvocationEnvelope(round.initialInvocationDraft) };

export const buildBoltzgenWorkflowRequest = (
    jobName: string,
    pinnedGpus: number[],
    round: InitialRoundAttachment,
    input: BoltzgenParamsInput,
    pdbPath: string,
    epitopeString: string,
) => ({
    name: jobName,
    model_id: 'antibody_denovo',
    mode: 'nanobody_binder',
    params: buildStandaloneBoltzgenParams(input, pdbPath, epitopeString),
    ...initialRoundRequestFields(round),
    pinned_gpu: pinnedGpus.length === 1 ? pinnedGpus[0] : null,
});

export const buildPpiFlowWorkflowRequest = (
    jobName: string,
    pinnedGpus: number[],
    round: InitialRoundAttachment,
    input: PpiFlowGeneratorParamsInput,
    pdbPath: string | undefined,
    epitopeString: string,
    seedLaunch: { seedComplexPath?: string; seedInputDir?: string },
) => ({
    name: jobName,
    model_id: 'antibody_denovo',
    mode: 'generator_backbone_refine',
    params: buildStandalonePpiFlowGeneratorParams(input, pdbPath, epitopeString, seedLaunch),
    ...initialRoundRequestFields(round),
    pinned_gpu: pinnedGpus.length === 1 ? pinnedGpus[0] : null,
});

export const buildBc2CampaignRequest = (
    jobName: string,
    requestedBc2Settings: BC2Request,
    round: InitialRoundAttachment,
) => ({
    name: jobName,
    model_id: 'bindcraft2',
    mode: 'campaign',
    params: { bindcraft2_settings: requestedBc2Settings },
    ...initialRoundRequestFields(round),
});
