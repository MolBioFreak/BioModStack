import { hydrateColabfoldMsaSettings, hydrateNeurosnapMsaSettings } from '../../lib/msaPolicy';
import { ANTIBODY_DENOVO_PIPELINE_MODE } from '../../lib/antibodyModes';
import { portableNativeSource } from '../../lib/nativeBinderAuthoring';
import { buildFrustratometerLaunchParams } from '../../components/frustratometer/frustratometerLaunchParams';
import type { FrustratometerSettings } from '../../lib/frustratometerApi';
import type { BC2Request } from '../../components/BindCraft2Settings';
import type { SelectedTarget } from '../../components/TargetAntigenSelector';
import type { SelectedFramework } from '../../components/FrameworkBrowser';
import type { FrameworkEditorState } from '../../components/FrameworkEditor';
import type { CDRDefinition } from '../../components/CDRRangeSelector';
import type { QualitySettings, PPIFlowStageMode, PPIFlowRegionMode } from '../../components/QualitySettingsPanel';
import type { RfScreeningScope } from '../../lib/api';
import type { hydrateBinderRound } from '../../lib/binderRound';
import { initialInvocationEnvelope, type InitialInvocationDraft } from '../../lib/binderInvocationPlan';
import {
    DEFAULT_RFA_LOOP_LENGTH_RANGES,
    normalizeOpenDDELayerNormType,
    normalizeProtenixMsaBackend,
    normalizeOpenDDETfgRigid,
    sanitizeOpenDDEDistanceConstraint,
    sanitizeOpenDDETfgConstraint,
    serializeSabdabFramework,
} from './helpers';
import type {
    BoltzgenCheckpointMode,
    BoltzgenScaffoldSource,
    DeNovoGenerator,
    DeNovoOrchestrationStage,
    DesignMode,
    FrameworkType,
    InteractiveGateStage,
    LaunchReason,
    LoopLengthMode,
    LoopLengthRange,
    ParallelMode,
    SeqDesigner,
    StructureValidator,
} from './types';

export interface AuthoringDraftInput {
    retainedDraft: Record<string, UntypedApiValue>;
    isRefinementMode: boolean;
    roundDraft: ReturnType<typeof hydrateBinderRound>;
    initialInvocationDraft: InitialInvocationDraft;
    legacyBinderRoundMode: boolean;
    requestedBc2Settings: BC2Request;
    deNovoGenerator: DeNovoGenerator | null;
    fampnnOverrides: unknown;
    jobName: string;
    deNovoStageSelection: Record<DeNovoOrchestrationStage, boolean>;
    frameworkType: FrameworkType;
    sabdabFramework: SelectedFramework | null;
    customFrameworkPath: string | null;
    customFrameworkSource: SelectedTarget | undefined;
    seqDesigner: SeqDesigner;
    numDesigns: number;
    seqsPerDesign: number;
    useAntiberty: boolean;
    runStructureValidation: boolean;
    structureValidator: StructureValidator;
    qualitySettings: QualitySettings;
    resolvedFampnnCheckpoint: string;
    runPpiFlowBackboneRefine: boolean;
    runPpiFlowMaturation: boolean;
    ppiflowStageMode: PPIFlowStageMode;
    ppiflowBackboneRegionMode: PPIFlowRegionMode;
    ppiflowMaturationRegionMode: PPIFlowRegionMode;
    effectivePpiFlowBackboneLoopScope: string | undefined;
    effectivePpiFlowMaturationLoopScope: string | undefined;
    runFrustratometer: boolean;
    frustratometerSettings: FrustratometerSettings;
    runAnarciiPost: boolean;
    anarciiIncludeChildren: boolean;
    interactiveWorkflow: boolean;
    interactiveGateStage: InteractiveGateStage;
    parallelMode: ParallelMode;
    designsPerJob: number;
    pdBsPerJob: number;
    seqsPerBoltzJob: number;
    designMode: DesignMode;
    selectedCDRLoops: Set<string>;
    rfantibodyLoopLengthMode: LoopLengthMode;
    rfantibodyLoopLengthRanges: Record<string, LoopLengthRange>;
    enableRfantibodyFilter: boolean;
    rfantibodyScreenReferenceScope: RfScreeningScope;
    rfantibodyMinEpitopeContacts: number;
    rfantibodyMaxEpitopeDistance: number;
    rfantibodyMinTargetContacts: number;
    rfantibodyMaxTargetDistance: number;
    rfantibodyMaxEpitopeCentroidDistance: number;
    rfantibodyContactDistanceThreshold: number;
    rfantibodyTargetContactDistanceThreshold: number;
    protectTetrad: boolean;
    boltzgenUseFrameworkTemplate: boolean;
    boltzgenScaffoldSource: BoltzgenScaffoldSource;
    boltzgenViewReferenceStructure: boolean;
    boltzgenBatchSize: number;
    boltzgenParallelMode: boolean;
    boltzgenDesignsPerJob: number;
    boltzgenReuseExisting: boolean;
    boltzgenScaffoldLength: string;
    boltzgenNanobodyFramework: string;
    boltzgenCdrH1Length: string;
    boltzgenCdrH2Length: string;
    boltzgenCdrH3Length: string;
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
    ppiflowSeedInputDir: string;
    ppiflowSeedComplexPath: string | null;
    ppiflowSeedAntigenChains: string;
    ppiflowSeedAntibodyChains: string;
    frameworkProtection: FrameworkEditorState;
    uploadedPath: string | null;
    targetSource: Omit<SelectedTarget, 'file'> | null;
    selectedTargetModel: number | null;
    selectedChain: string | null;
    selectedResidues: Set<string>;
    targetDnaSeq: string;
    pinnedGpus: number[];
    lockGpus: boolean;
    customOutputDir: string;
    manualCDRDefinitions: CDRDefinition[];
}

export const buildAuthoringDraft = (input: AuthoringDraftInput): Record<string, UntypedApiValue> => {
    const openddeDistanceConstraint = sanitizeOpenDDEDistanceConstraint(input.qualitySettings.opendde_distance_constraint);
    const openddeTfgConstraint = sanitizeOpenDDETfgConstraint(input.qualitySettings.opendde_tfg_constraint);
    const openddeTfgRigid = normalizeOpenDDETfgRigid(input.qualitySettings.opendde_tfg_rigid);
    const retainedWithoutLegacyRound: Record<string, UntypedApiValue> = { ...input.retainedDraft };
    delete retainedWithoutLegacyRound.binder_round;
    delete retainedWithoutLegacyRound.binder_round_drafts;
    return ({
    ...(!input.isRefinementMode && !input.legacyBinderRoundMode ? retainedWithoutLegacyRound : input.retainedDraft),
    ...(!input.isRefinementMode
        ? (input.legacyBinderRoundMode
            ? input.roundDraft
            : {
                invocation_draft: input.initialInvocationDraft,
                sequence_design: initialInvocationEnvelope(input.initialInvocationDraft),
            })
        : {}),
    bindcraft2_settings: input.requestedBc2Settings,
    model_id: input.deNovoGenerator === null
        ? input.retainedDraft.model_id
        : input.deNovoGenerator === 'bindcraft2'
            ? 'bindcraft2'
            : input.deNovoGenerator === 'boltzgen'
                ? 'boltzgen'
                : 'antibody_denovo',
    mode: input.deNovoGenerator === null
        ? input.retainedDraft.mode
        : input.deNovoGenerator === 'bindcraft2'
            ? 'campaign'
            : input.deNovoGenerator === 'boltzgen'
                ? 'nanobody_binder'
                : input.deNovoGenerator === 'ppiflow'
                    ? 'generator_backbone_refine'
                    : ANTIBODY_DENOVO_PIPELINE_MODE,
    fampnn_analysis_overrides: input.fampnnOverrides,
    job_name: input.jobName,
    denovo_generator: input.deNovoGenerator ?? input.retainedDraft.denovo_generator,
    generator: input.deNovoGenerator ?? input.retainedDraft.generator,
    stage_family: input.deNovoGenerator === null
        ? input.retainedDraft.stage_family
        : input.deNovoGenerator === 'bindcraft2'
            ? 'bindcraft2'
            : input.deNovoGenerator === 'ppiflow'
                ? 'ppiflow'
                : input.deNovoGenerator === 'boltzgen'
                    ? 'boltzgen'
                    : input.retainedDraft.stage_family,
    stage_mode: input.deNovoGenerator === null
        ? input.retainedDraft.stage_mode
        : input.deNovoGenerator === 'bindcraft2'
            ? 'campaign'
            : input.deNovoGenerator === 'ppiflow'
                ? 'generator_backbone_refine'
                : input.deNovoGenerator === 'boltzgen'
                    ? 'nanobody_binder'
                    : input.retainedDraft.stage_mode,
    initial_orchestration_sequence_design: input.deNovoStageSelection.sequence_design,
    initial_orchestration_ppiflow: input.deNovoStageSelection.ppiflow,
    initial_orchestration_validation: input.deNovoStageSelection.validation,
    initial_orchestration_qc: input.deNovoStageSelection.qc,
    framework_type: input.frameworkType,
    framework_pdb: input.frameworkType === 'sabdab'
        ? (input.sabdabFramework?.filePath || input.customFrameworkPath || undefined)
        : (input.customFrameworkPath || undefined),
    seq_designer: input.seqDesigner,
    rfantibody_num_designs: input.numDesigns,
    seqs_per_design: input.seqsPerDesign,
    run_immunogenicity_scoring: input.useAntiberty,
    run_structure_validation: input.runStructureValidation,
    msa_preset: input.qualitySettings.msa_preset,
    structure_validator: input.structureValidator,
    protenix_model_weights: input.qualitySettings.protenix_model_weights,
    protenix_seeds: input.qualitySettings.protenix_seeds,
    protenix_n_sample: input.qualitySettings.protenix_n_sample,
    protenix_n_step: input.qualitySettings.protenix_n_step,
    protenix_n_cycle: input.qualitySettings.protenix_n_cycle,
    protenix_use_msa: input.qualitySettings.protenix_use_msa,
    protenix_msa_backend: normalizeProtenixMsaBackend(input.qualitySettings.protenix_msa_backend),
    ...hydrateNeurosnapMsaSettings(input.qualitySettings),
    ...hydrateColabfoldMsaSettings(input.qualitySettings),
    protenix_anchor_target: input.qualitySettings.protenix_anchor_target,
    protenix_anchor_strict: input.qualitySettings.protenix_anchor_strict,
    protenix_enable_cache: input.qualitySettings.protenix_enable_cache,
    protenix_enable_fusion: input.qualitySettings.protenix_enable_fusion,
    boltz_anchor_target: input.qualitySettings.boltz_anchor_target,
    boltz_anchor_strict: input.qualitySettings.boltz_anchor_strict,
    boltz_gpu_count: input.qualitySettings.boltz_gpu_count ?? 1,
    protenix_gpu_count: input.qualitySettings.protenix_gpu_count ?? 1,
    protenix_auto_oom_retry: input.qualitySettings.protenix_auto_oom_retry,
    protenix_oom_retry_attempts: input.qualitySettings.protenix_oom_retry_attempts,
    // OpenDDE v2 structure validation settings (v2-only)
    opendde_checkpoint: input.qualitySettings.opendde_checkpoint,
    opendde_seeds: input.qualitySettings.opendde_seeds,
    opendde_n_sample: input.qualitySettings.opendde_n_sample,
    opendde_n_step: input.qualitySettings.opendde_n_step,
    opendde_n_cycle: input.qualitySettings.opendde_n_cycle,
    opendde_use_msa: input.qualitySettings.opendde_use_msa,
    opendde_msa_backend: input.qualitySettings.opendde_msa_backend,
    opendde_dtype: input.qualitySettings.opendde_dtype,
    opendde_kernel_mode: input.qualitySettings.opendde_kernel_mode,
    opendde_low_memory: input.qualitySettings.opendde_low_memory,
    opendde_numeric_mode: input.qualitySettings.opendde_numeric_mode,
    opendde_triatt_kernel: input.qualitySettings.opendde_triatt_kernel,
    opendde_trimul_kernel: input.qualitySettings.opendde_trimul_kernel,
    opendde_enable_cache: input.qualitySettings.opendde_enable_cache,
    opendde_enable_fusion: input.qualitySettings.opendde_enable_fusion,
    opendde_enable_tf32: input.qualitySettings.opendde_enable_tf32,
    opendde_deterministic: input.qualitySettings.opendde_deterministic,
    opendde_layernorm_type: normalizeOpenDDELayerNormType(input.qualitySettings.opendde_layernorm_type),
    opendde_enable_epitope_constraint: Boolean(input.qualitySettings.opendde_enable_epitope_constraint),
    opendde_epitope_max_distance: input.qualitySettings.opendde_epitope_max_distance,
    opendde_use_tfg_guidance: input.qualitySettings.opendde_use_tfg_guidance,
    opendde_tfg_rigid: openddeTfgRigid.length > 0 ? openddeTfgRigid : undefined,
    ...(openddeDistanceConstraint ? {
        opendde_distance_constraint: openddeDistanceConstraint,
        distance_constraint: openddeDistanceConstraint,
    } : {}),
    ...(openddeTfgConstraint ? {
        opendde_tfg_constraint: openddeTfgConstraint,
        constraint: openddeTfgConstraint,
    } : {}),
    opendde_need_atom_confidence: input.qualitySettings.opendde_need_atom_confidence,
    opendde_cp_size: input.qualitySettings.opendde_cp_size,
    colabfold_api_host: input.qualitySettings.colabfold_api_host.trim() || undefined,
    fampnn_checkpoint: input.resolvedFampnnCheckpoint,
    fampnn_checkpoint_path: input.qualitySettings.fampnn_checkpoint_path,
    lock_target_chains: input.qualitySettings.lock_target_chains,
    lock_antibody_framework: input.qualitySettings.lock_antibody_framework,
    run_ppiflow_backbone_refine: input.runPpiFlowBackboneRefine,
    run_ppiflow_maturation: input.runPpiFlowMaturation,
    run_maturation: input.runPpiFlowMaturation,
    ppiflow_stage_mode: input.ppiflowStageMode,
    ppiflow_tuning_profile: input.qualitySettings.ppiflow_tuning_profile,
    ppiflow_backbone_region_mode: input.ppiflowBackboneRegionMode,
    ppiflow_maturation_region_mode: input.ppiflowMaturationRegionMode,
    ppiflow_backbone_loop_scope: input.effectivePpiFlowBackboneLoopScope || undefined,
    ppiflow_maturation_loop_scope: input.effectivePpiFlowMaturationLoopScope || undefined,
    ppiflow_objective_mode: input.qualitySettings.ppiflow_objective_mode,
    ppiflow_objective_threshold: input.qualitySettings.ppiflow_objective_threshold,
    run_post_validation_maturation: false,
    run_post_boltz_maturation: false,
    ...buildFrustratometerLaunchParams(input.runFrustratometer, input.frustratometerSettings),
    run_anarcii_post: input.runAnarciiPost,
    anarcii_include_children: input.anarciiIncludeChildren,
    interactive_swa: input.interactiveWorkflow,
    interactive_gating: input.interactiveWorkflow,
    interactive_gate_stage: input.interactiveGateStage,
    parallel_mode: input.parallelMode,
    designs_per_job: input.designsPerJob,
    pdbs_per_job: input.pdBsPerJob,
    seqs_per_boltz_job: input.seqsPerBoltzJob,
    seqs_per_validation_job: input.seqsPerBoltzJob,
    design_mode: input.designMode,
    antibody_design_mode: input.designMode,
    selected_cdr_loops: Array.from(input.selectedCDRLoops),
    antibody_design_loops: Array.from(input.selectedCDRLoops).join(','),
    rfantibody_loop_length_mode: input.rfantibodyLoopLengthMode,
    rfantibody_loop_length_ranges_config: input.rfantibodyLoopLengthRanges,
    rfantibody_loop_length_ranges: input.rfantibodyLoopLengthMode === 'custom_ranges'
        ? `[${Array.from(input.selectedCDRLoops)
            .sort()
            .filter((loopId) => input.frameworkType !== 'nanobody' || loopId.startsWith('H'))
            .map((loopId) => {
                const range = input.rfantibodyLoopLengthRanges[loopId] || DEFAULT_RFA_LOOP_LENGTH_RANGES[loopId];
                const min = Math.max(1, Number(range?.min) || 1);
                const max = Math.max(min, Number(range?.max) || min);
                return `${loopId}:${min}${max !== min ? `-${max}` : ''}`;
            })
            .join(',')}]`
        : undefined,
    enable_rfantibody_filter: input.enableRfantibodyFilter,
    rfantibody_screen_reference_scope: input.rfantibodyScreenReferenceScope,
    rfantibody_min_epitope_contacts: input.rfantibodyMinEpitopeContacts,
    rfantibody_max_epitope_distance: input.rfantibodyMaxEpitopeDistance,
    rfantibody_min_target_contacts: input.rfantibodyMinTargetContacts,
    rfantibody_max_target_distance: input.rfantibodyMaxTargetDistance > 0 ? input.rfantibodyMaxTargetDistance : undefined,
    rfantibody_max_epitope_centroid_distance: input.rfantibodyMaxEpitopeCentroidDistance,
    rfantibody_contact_distance_threshold: input.rfantibodyContactDistanceThreshold,
    rfantibody_target_contact_distance_threshold: input.rfantibodyTargetContactDistanceThreshold,
    protect_tetrad: input.protectTetrad,
    protect_vhh_tetrad: input.protectTetrad,
    boltzgen_mode: input.deNovoGenerator === 'boltzgen' ? 'nanobody_binder' : input.retainedDraft.boltzgen_mode,
    boltzgen_use_framework_template: input.boltzgenUseFrameworkTemplate,
    boltzgen_scaffold_source: input.boltzgenScaffoldSource,
    boltzgen_view_reference_structure: input.boltzgenViewReferenceStructure,
    boltzgen_batch_size: input.boltzgenBatchSize,
    boltzgen_parallel_mode: input.boltzgenParallelMode,
    boltzgen_designs_per_job: input.boltzgenDesignsPerJob,
    boltzgen_reuse: input.boltzgenReuseExisting,
    boltzgen_scaffold_length: input.boltzgenScaffoldLength,
    boltzgen_nanobody_framework: input.boltzgenNanobodyFramework,
    boltzgen_cdr_h1_length: input.boltzgenCdrH1Length,
    boltzgen_cdr_h2_length: input.boltzgenCdrH2Length,
    boltzgen_cdr_h3_length: input.boltzgenCdrH3Length,
    boltzgen_checkpoint_mode: input.boltzgenCheckpointMode,
    boltzgen_skip_inverse_folding: input.boltzgenSkipInverseFolding,
    boltzgen_inverse_fold_avoid: input.boltzgenInverseFoldAvoid,
    boltzgen_inverse_fold_num_sequences: input.boltzgenInverseFoldNumSequences,
    boltzgen_avoid_cysteine: input.boltzgenAvoidCysteine,
    boltzgen_step_scale: input.boltzgenStepScale,
    boltzgen_noise_scale: input.boltzgenNoiseScale,
    boltzgen_budget: input.boltzgenBudget,
    boltzgen_alpha: input.boltzgenAlpha,
    boltzgen_max_rmsd: input.boltzgenMaxRmsd,
    boltzgen_min_plddt: input.boltzgenMinPlddt,
    boltzgen_min_conf_score: input.boltzgenMinConfScore,
    boltzgen_filter_biased: input.boltzgenFilterBiased,
    boltzgen_metrics_override: input.boltzgenMetricsOverride.trim() || undefined,
    boltzgen_additional_filters: input.boltzgenAdditionalFilters.trim() || undefined,
    boltzgen_size_buckets: input.boltzgenSizeBuckets.trim() || undefined,
    ppiflow_seed_input_dir: input.ppiflowSeedInputDir.trim() || undefined,
    ppiflow_seed_complex_path: input.ppiflowSeedComplexPath || undefined,
    protected_positions: input.frameworkProtection.protectedPositions.join(','),
    protect_disulfides: input.frameworkProtection.protectDisulfides,
    protect_fr_contacts: input.frameworkProtection.protectFrContacts,
    target_pdb: input.uploadedPath || input.targetSource?.path || undefined,
    target_model_number: input.selectedTargetModel || undefined,
    target_source: input.targetSource,
    uploaded_path: input.uploadedPath,
    selected_chain: input.selectedChain,
    antigen_chains: input.deNovoGenerator === 'ppiflow'
        ? (input.ppiflowSeedAntigenChains.trim() || input.selectedChain || undefined)
        : input.selectedChain,
    antibody_chains: input.deNovoGenerator === 'ppiflow'
        ? (input.ppiflowSeedAntibodyChains.trim() || 'H')
        : undefined,
    selected_residues: Array.from(input.selectedResidues),
    epitope_residues: Array.from(input.selectedResidues).sort().join(','),
    target_dna_seq: input.targetDnaSeq.trim() || undefined,
    pinned_gpus: input.pinnedGpus,
    lock_gpus: input.lockGpus,
    out_dir: input.customOutputDir.trim() || undefined,
    ...Object.fromEntries(Object.entries(input.qualitySettings).filter(([key]) => key.startsWith('caliby_') || key.startsWith('rfantibody_'))),
    ...(input.seqDesigner === 'caliby' ? { caliby_num_seqs_per_pdb: input.seqsPerDesign } : {}),
    quality_settings: input.qualitySettings,
    sabdab_framework: serializeSabdabFramework(input.sabdabFramework),
    custom_framework_source: input.customFrameworkSource ? portableNativeSource(input.customFrameworkSource) : undefined,
    custom_framework_path: input.frameworkType === 'sabdab'
        ? (input.sabdabFramework?.filePath || input.customFrameworkPath || undefined)
        : input.customFrameworkPath,
    manual_cdr_definitions: input.manualCDRDefinitions.map((d) => ({
        ...d,
        residues: Array.from(d.residues),
    })),
    });
};

export const buildWorkspaceSections = (deNovoGenerator: DeNovoGenerator | null) => (
    deNovoGenerator === 'boltzgen'
        ? [
            { id: 'sources', label: 'Sources' },
            { id: 'design', label: 'Binder & protocol' },
            { id: 'generation', label: 'Generation' },
            { id: 'operations', label: 'Native selection' },
            { id: 'expert', label: 'Expert' },
        ]
        : deNovoGenerator === 'ppiflow'
            ? [
                { id: 'sources', label: 'Targets & templates' },
                { id: 'design', label: 'Design' },
                { id: 'generation', label: 'Generation' },
                { id: 'expert', label: 'Expert' },
            ]
            : [
                { id: 'sources', label: 'Target' },
                { id: 'design', label: 'Framework & regions' },
                { id: 'generation', label: 'Generation' },
                { id: 'operations', label: 'Optional operations' },
                { id: 'expert', label: 'Expert' },
            ]
);

export interface LaunchReasonsInput {
    effectiveSeqDesigner: SeqDesigner;
    fampnnError: string;
    isSubmitting: boolean;
    isUploading: boolean;
    isRefinementMode: boolean;
    refinementHasLaunchSource: boolean;
    deNovoGenerator: DeNovoGenerator | null;
    hasTarget: boolean;
    selectedResiduesCount: number;
    hasPpiFlowSeedLaunchInput: boolean;
    useManualMutagenesis: boolean;
    anyPpiFlowStageEnabled: boolean;
    effectiveRunStructureValidation: boolean;
    effectiveRunFrustratometer: boolean;
}

export const buildLaunchReasons = (input: LaunchReasonsInput): LaunchReason[] => [
    { missing: input.effectiveSeqDesigner === 'fampnn' && Boolean(input.fampnnError), label: 'Correct the FA-MPNN settings error', section: 'operations' },
    { missing: input.isSubmitting, label: 'Submission is in progress', section: 'generation' },
    { missing: input.isUploading, label: 'Wait for the structure upload', section: 'sources' },
    { missing: input.isRefinementMode && !input.refinementHasLaunchSource, label: 'Choose refinement source outputs', section: 'sources' },
    { missing: !(input.isRefinementMode || input.deNovoGenerator === 'ppiflow') && !input.hasTarget, label: 'Choose a target structure', section: 'sources' },
    { missing: !(input.isRefinementMode || input.deNovoGenerator === 'ppiflow') && input.selectedResiduesCount === 0, label: 'Select target hotspots', section: 'sources' },
    { missing: !input.isRefinementMode && input.deNovoGenerator === 'ppiflow' && !input.hasPpiFlowSeedLaunchInput, label: 'Choose a PPIFlow seed', section: 'design' },
    {
        missing: input.isRefinementMode && !input.useManualMutagenesis && input.effectiveSeqDesigner === 'none' && !input.anyPpiFlowStageEnabled && !input.effectiveRunStructureValidation && !input.effectiveRunFrustratometer,
        label: 'Enable a refinement operation',
        section: 'operations',
    },
];
