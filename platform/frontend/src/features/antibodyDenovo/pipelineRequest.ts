import { hydrateColabfoldMsaSettings, hydrateNeurosnapMsaSettings } from '../../lib/msaPolicy';
import { fampnnOverridePayload } from '../../components/FampnnAnalysisControls';
import type { CDRDefinition } from '../../components/CDRRangeSelector';
import type {
    QualitySettings,
    PPIFlowStageMode,
    PPIFlowRegionMode,
} from '../../components/QualitySettingsPanel';
import type { RfScreeningScope } from '../../lib/api';
import {
    ANTIBODY_DENOVO_PIPELINE_MODE,
    ANTIBODY_REFINEMENT_PIPELINE_MODE,
} from '../../lib/antibodyModes';
import { buildFrustratometerLaunchParams } from '../../components/frustratometer/frustratometerLaunchParams';
import type { FrustratometerSettings } from '../../lib/frustratometerApi';
import type { hydrateBinderRound } from '../../lib/binderRound';
import { initialInvocationEnvelope, type InitialInvocationDraft } from '../../lib/binderInvocationPlan';
import {
    DEFAULT_RFA_LOOP_LENGTH_RANGES,
    buildManualCdrPositionsByLoop,
    normalizeOpenDDELayerNormType,
    normalizeOpenDDETfgRigid,
    sanitizeOpenDDEDistanceConstraint,
    sanitizeOpenDDETfgConstraint,
} from './helpers';
import type {
    DesignMode,
    FrameworkType,
    InteractiveGateStage,
    LoopLengthMode,
    LoopLengthRange,
    ParallelMode,
    SeqDesigner,
    StructureValidator,
} from './types';

export interface PipelineWorkflowRequestInput {
    jobName: string;
    isRefinementMode: boolean;
    binderRound: ReturnType<typeof hydrateBinderRound>['binder_round'];
    initialInvocationDraft: InitialInvocationDraft;
    legacyBinderRoundMode: boolean;
    pinnedGpus: number[];
    lockGpus: boolean;
    selectedTargetModel: number | null;
    selectedChain: string | null;
    frameworkType: FrameworkType;
    numDesigns: number;
    effectiveSeqDesigner: SeqDesigner;
    fampnnOverrides: unknown;
    fampnnConstraintMode: 'generic' | 'antibody';
    effectiveUseAntiberty: boolean;
    effectiveRunStructureValidation: boolean;
    structureValidator: StructureValidator;
    effectiveRunFrustratometer: boolean;
    frustratometerSettings: FrustratometerSettings;
    effectiveRunAnarciiPost: boolean;
    anarciiIncludeChildren: boolean;
    interactiveWorkflow: boolean;
    interactiveGateStage: InteractiveGateStage;
    seqsPerDesign: number;
    targetDnaSeq: string;
    designMode: DesignMode;
    selectedCDRLoops: Set<string>;
    manualCDRDefinitions: CDRDefinition[];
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
    qualitySettings: QualitySettings;
    resolvedFampnnCheckpoint: string;
    resolvedPpiFlowCheckpoint: string;
    runPpiFlowBackboneRefine: boolean;
    runPpiFlowMaturation: boolean;
    ppiflowStageMode: PPIFlowStageMode;
    ppiflowBackboneRegionMode: PPIFlowRegionMode;
    ppiflowMaturationRegionMode: PPIFlowRegionMode;
    effectivePpiFlowBackboneLoopScope: string | undefined;
    effectivePpiFlowMaturationLoopScope: string | undefined;
    parallelMode: ParallelMode;
    designsPerJob: number;
    pdBsPerJob: number;
    seqsPerBoltzJob: number;
    skipRFantibody: boolean;
    rfantibodyInputPdbs: string;
    fampnnCollectedPdbs: string;
    customOutputDir: string;
}

export const buildPipelineWorkflowRequest = (
    input: PipelineWorkflowRequestInput,
    pdbPath: string | undefined,
    epitopeString: string,
    frameworkPath: string | null | undefined,
    effectiveFrameworkType: string,
    effectiveAntibodyType: string,
) => {
    const runSequenceDesign = input.effectiveSeqDesigner !== 'none';
    const pipelineSteps = [input.isRefinementMode ? 'selected_inputs' : 'rfantibody'];
    if (runSequenceDesign) pipelineSteps.push(input.effectiveSeqDesigner);
    if (input.runPpiFlowBackboneRefine) pipelineSteps.push('ppiflow_backbone_refine');
    if (input.runPpiFlowMaturation) pipelineSteps.push('ppiflow_maturation');
    if (input.effectiveUseAntiberty) pipelineSteps.push('antiberty');
    if (input.effectiveRunStructureValidation) pipelineSteps.push(input.structureValidator);
    if (input.effectiveRunFrustratometer) pipelineSteps.push('pytorch_frustratometer');

    const selectedLoops = Array.from(input.selectedCDRLoops).sort();
    const applicableLoops = selectedLoops.filter((loopId) => {
        if (input.frameworkType === 'nanobody') return loopId.startsWith('H');
        return true;
    });
    const manualCdrPositionsByLoop = buildManualCdrPositionsByLoop(input.manualCDRDefinitions);
    const rfantibodyLoopLengthSpec = input.rfantibodyLoopLengthMode === 'custom_ranges' && applicableLoops.length > 0
        ? `[${applicableLoops.map((loopId) => {
            const range = input.rfantibodyLoopLengthRanges[loopId] || DEFAULT_RFA_LOOP_LENGTH_RANGES[loopId];
            const min = Math.max(1, Number(range?.min) || DEFAULT_RFA_LOOP_LENGTH_RANGES[loopId]?.min || 1);
            const max = Math.max(min, Number(range?.max) || DEFAULT_RFA_LOOP_LENGTH_RANGES[loopId]?.max || min);
            return `${loopId}:${min}${max !== min ? `-${max}` : ''}`;
        }).join(',')}]`
        : undefined;

    let customRfalLoopsSpec: string | undefined = undefined;
    if (input.manualCDRDefinitions && input.manualCDRDefinitions.length > 0) {
        const parts: string[] = [];
        input.manualCDRDefinitions.forEach((def) => {
            if (def.residues.size > 0) {
                const resArray = Array.from(def.residues).sort((a, b) => parseInt(a.slice(1)) - parseInt(b.slice(1)));
                const start = resArray[0];
                const end = resArray[resArray.length - 1];
                parts.push(`${start.charAt(0)}${start.substring(1)}-${end.substring(1)}`);
            }
        });
        if (parts.length > 0) {
            customRfalLoopsSpec = `[${parts.join(',')}]`;
        }
    }

    const antibodyPipelineMode = input.isRefinementMode
        ? ANTIBODY_REFINEMENT_PIPELINE_MODE
        : ANTIBODY_DENOVO_PIPELINE_MODE;
    const openddeDistanceConstraint = sanitizeOpenDDEDistanceConstraint(input.qualitySettings.opendde_distance_constraint);
    const openddeTfgConstraint = sanitizeOpenDDETfgConstraint(input.qualitySettings.opendde_tfg_constraint);
    const openddeTfgRigid = normalizeOpenDDETfgRigid(input.qualitySettings.opendde_tfg_rigid);

    return {
        name: input.jobName,
        model_id: 'template_antibody_denovo',
        mode: antibodyPipelineMode,
        ...(!input.isRefinementMode
            ? (input.legacyBinderRoundMode
                ? { binder_round: input.binderRound }
                : { sequence_design: initialInvocationEnvelope(input.initialInvocationDraft) })
            : {}),
        pinned_gpu: input.pinnedGpus.length === 1 ? input.pinnedGpus[0] : null,
        params: {
            ...(input.effectiveSeqDesigner === 'fampnn' ? fampnnOverridePayload(input.fampnnOverrides, false) : {}),
            target_pdb: input.isRefinementMode ? undefined : pdbPath,
            target_model_number: input.isRefinementMode ? undefined : input.selectedTargetModel || undefined,
            pdb_source: input.isRefinementMode ? undefined : 'upload',
            epitope_residues: input.isRefinementMode ? undefined : epitopeString,
            antigen_chains: input.isRefinementMode ? undefined : input.selectedChain || undefined,
            pinned_gpus: input.pinnedGpus.length > 0 ? input.pinnedGpus : undefined,
            lock_gpus: input.lockGpus && input.pinnedGpus.length > 0,
            framework_type: effectiveFrameworkType,
            framework_pdb: frameworkPath || undefined,
            rfd_mode: antibodyPipelineMode,
            antibody_pipeline_steps: pipelineSteps,
            rfantibody_num_designs: input.numDesigns,
            seq_design_fampnn: input.effectiveSeqDesigner === 'fampnn',
            seq_design_caliby: input.effectiveSeqDesigner === 'caliby',
            seq_design_antifold: input.effectiveSeqDesigner === 'antifold',
            seq_design_proteinmpnn: input.effectiveSeqDesigner === 'proteinmpnn',
            seq_designer: input.effectiveSeqDesigner,
            run_immunogenicity_scoring: input.effectiveUseAntiberty,
            run_structure_validation: input.effectiveRunStructureValidation,
            structure_validator: input.structureValidator,
            ...buildFrustratometerLaunchParams(input.effectiveRunFrustratometer, input.frustratometerSettings),
            run_anarcii_post: input.effectiveRunAnarciiPost,
            anarcii_include_children: input.anarciiIncludeChildren,
            interactive_swa: input.interactiveWorkflow,
            interactive_gating: input.interactiveWorkflow,
            interactive_gate_stage: input.interactiveGateStage,
            exploration_mode: true,
            seqs_per_design: input.seqsPerDesign,
            target_dna_seq: input.targetDnaSeq.trim() || undefined,
            antibody_design_mode: input.designMode,
            antibody_design_loops: selectedLoops.join(','),
            rfantibody_design_loops_custom: customRfalLoopsSpec,
            rfantibody_loop_length_mode: input.rfantibodyLoopLengthMode,
            rfantibody_loop_length_ranges: rfantibodyLoopLengthSpec,
            enable_rfantibody_filter: input.enableRfantibodyFilter,
            rfantibody_screen_reference_scope: input.rfantibodyScreenReferenceScope,
            rfantibody_min_epitope_contacts: input.enableRfantibodyFilter ? input.rfantibodyMinEpitopeContacts : undefined,
            rfantibody_max_epitope_distance: input.enableRfantibodyFilter ? input.rfantibodyMaxEpitopeDistance : undefined,
            rfantibody_min_target_contacts: input.enableRfantibodyFilter ? input.rfantibodyMinTargetContacts : undefined,
            rfantibody_max_target_distance: input.enableRfantibodyFilter && input.rfantibodyMaxTargetDistance > 0 ? input.rfantibodyMaxTargetDistance : undefined,
            rfantibody_max_epitope_centroid_distance: input.enableRfantibodyFilter ? input.rfantibodyMaxEpitopeCentroidDistance : undefined,
            rfantibody_contact_distance_threshold: input.enableRfantibodyFilter ? input.rfantibodyContactDistanceThreshold : undefined,
            rfantibody_target_contact_distance_threshold: input.enableRfantibodyFilter ? input.rfantibodyTargetContactDistanceThreshold : undefined,
            protect_vhh_tetrad: input.protectTetrad,
            antibody_chains: effectiveAntibodyType === 'vhh' ? 'H' : 'H,L',
            rfantibody_diffusion_steps: input.qualitySettings.rfantibody_diffusion_steps,
            rfantibody_noise_scale_ca: input.qualitySettings.rfantibody_noise_scale_ca,
            rfantibody_noise_scale_frame: input.qualitySettings.rfantibody_noise_scale_frame,
            rfantibody_guide_scale: input.qualitySettings.rfantibody_guide_scale,
            rfantibody_ckpt_override: input.qualitySettings.rfantibody_ckpt_override.trim() || undefined,
            rfantibody_debug_repo_overlay: input.qualitySettings.rfantibody_debug_repo_overlay,
            msa_preset: input.qualitySettings.msa_preset,
            boltz_sampling_steps: input.qualitySettings.boltz_sampling_steps,
            boltz_recycling_steps: input.qualitySettings.boltz_recycling_steps,
            boltz_num_samples: input.qualitySettings.boltz_num_samples,
            boltz_use_potentials: input.qualitySettings.boltz_use_potentials,
            boltz_use_msa: input.qualitySettings.boltz_use_msa,
            boltz_anchor_target: input.qualitySettings.boltz_anchor_target,
            boltz_anchor_strict: input.qualitySettings.boltz_anchor_strict,
            boltz_predict_affinity: input.qualitySettings.boltz_predict_affinity,
            boltz_diffusion_samples_affinity: input.qualitySettings.boltz_diffusion_samples_affinity,
            protenix_model_weights: input.qualitySettings.protenix_model_weights,
            protenix_seeds: input.qualitySettings.protenix_seeds,
            protenix_n_sample: input.qualitySettings.protenix_n_sample,
            protenix_n_step: input.qualitySettings.protenix_n_step,
            protenix_n_cycle: input.qualitySettings.protenix_n_cycle,
            protenix_use_msa: input.qualitySettings.protenix_use_msa,
            protenix_msa_backend: input.qualitySettings.protenix_msa_backend,
            ...hydrateNeurosnapMsaSettings(input.qualitySettings),
            ...hydrateColabfoldMsaSettings(input.qualitySettings),
            protenix_use_template: input.qualitySettings.protenix_use_template,
            protenix_anchor_target: input.qualitySettings.protenix_anchor_target,
            protenix_anchor_strict: input.qualitySettings.protenix_anchor_strict,
            protenix_enable_cache: input.qualitySettings.protenix_enable_cache,
            protenix_enable_fusion: input.qualitySettings.protenix_enable_fusion,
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
            msa_use_gpu: input.qualitySettings.msa_use_gpu,
            msa_local_db: input.qualitySettings.msa_local_db.trim() || undefined,
            msa_cache_dir: input.qualitySettings.msa_cache_dir.trim() || undefined,
            msa_threads: input.qualitySettings.msa_threads ?? undefined,
            msa_gpu_mode: input.qualitySettings.msa_gpu_mode,
            msa_gpu_threshold: input.qualitySettings.msa_gpu_threshold,
            msa_preferred_gpus: input.qualitySettings.msa_preferred_gpus.trim() || undefined,
            msa_excluded_gpus: input.qualitySettings.msa_excluded_gpus.trim() || undefined,
            msa_gpu_server_mode: input.qualitySettings.msa_gpu_server_mode,
            msa_gpu_server_wait_timeout: input.qualitySettings.msa_gpu_server_wait_timeout,
            msa_gpu_server_db_load_mode: input.qualitySettings.msa_gpu_server_db_load_mode,
            msa_gpu_server_startup_wait: input.qualitySettings.msa_gpu_server_startup_wait,
            fampnn_checkpoint: input.resolvedFampnnCheckpoint || undefined,
            fampnn_checkpoint_path: input.qualitySettings.fampnn_checkpoint_path.trim() || undefined,
            fampnn_temperature: input.qualitySettings.fampnn_temperature,
            fampnn_num_steps: input.qualitySettings.fampnn_num_steps,
            fampnn_psce_threshold: input.qualitySettings.fampnn_psce_threshold,
            lock_target_chains: input.qualitySettings.lock_target_chains,
            lock_antibody_framework: input.qualitySettings.lock_antibody_framework,
            fampnn_constraint_mode: input.effectiveSeqDesigner === 'fampnn' ? input.fampnnConstraintMode : undefined,
            ...Object.fromEntries(Object.entries(input.qualitySettings).filter(([key, value]) => key.startsWith('caliby_') && (key !== 'caliby_sampling_overrides_json' || Boolean(value)))),
            ...(input.effectiveSeqDesigner === 'caliby' ? { caliby_num_seqs_per_pdb: input.seqsPerDesign } : {}),
            enable_caliby_filter: input.qualitySettings.enable_caliby_filter,
            run_ppiflow_backbone_refine: input.runPpiFlowBackboneRefine,
            run_ppiflow_maturation: input.runPpiFlowMaturation,
            run_maturation: input.runPpiFlowMaturation,
            ppiflow_stage_mode: input.ppiflowStageMode,
            ppiflow_tuning_profile: input.qualitySettings.ppiflow_tuning_profile,
            ppiflow_backbone_region_mode: input.ppiflowBackboneRegionMode,
            ppiflow_maturation_region_mode: input.ppiflowMaturationRegionMode,
            ppiflow_backbone_loop_scope: input.effectivePpiFlowBackboneLoopScope || undefined,
            ppiflow_maturation_loop_scope: input.effectivePpiFlowMaturationLoopScope || undefined,
            ppiflow_selected_loops: input.runPpiFlowBackboneRefine
                ? (input.effectivePpiFlowBackboneLoopScope || undefined)
                : input.runPpiFlowMaturation
                    ? (input.effectivePpiFlowMaturationLoopScope || undefined)
                    : undefined,
            cdr_positions_by_loop: manualCdrPositionsByLoop,
            run_post_validation_maturation: false,
            run_post_boltz_maturation: false,
            ppiflow_start_t: input.qualitySettings.ppiflow_start_t,
            ppiflow_samples_per_target: input.qualitySettings.ppiflow_samples_per_target,
            ppiflow_retry_limit: input.qualitySettings.ppiflow_retry_limit,
            ppiflow_config: input.qualitySettings.ppiflow_config,
            ppiflow_weights_dir: input.qualitySettings.ppiflow_weights_dir,
            ppiflow_checkpoint_path: input.qualitySettings.ppiflow_checkpoint_path,
            ppiflow_rotamer_enrichment_enabled: input.qualitySettings.ppiflow_rotamer_enrichment_enabled,
            ppiflow_require_anchors: input.qualitySettings.ppiflow_require_anchors,
            ppiflow_rotamer_shell_cutoff: input.qualitySettings.ppiflow_rotamer_shell_cutoff,
            ppiflow_objective_mode: input.qualitySettings.ppiflow_objective_mode,
            ppiflow_objective_threshold: input.qualitySettings.ppiflow_objective_threshold,
            maturation_anchor_threshold: input.qualitySettings.maturation_anchor_threshold,
            maturation_anchor_distance_cutoff: input.qualitySettings.maturation_anchor_distance_cutoff,
            maturation_min_improvement: input.qualitySettings.maturation_min_improvement,
            maturation_redesign_temp: input.qualitySettings.maturation_redesign_temp,
            maturation_redesign_steps: input.qualitySettings.maturation_redesign_steps,
            maturation_design_mode: input.qualitySettings.maturation_design_mode,
            maturation_designs_per_job: input.qualitySettings.maturation_designs_per_job,
            maturation_filter_percentile: input.qualitySettings.maturation_filter_percentile,
            maturation_redesign_enabled: input.qualitySettings.maturation_redesign_enabled,
            maturation_redesign_top_n: input.qualitySettings.maturation_redesign_top_n,
            ppiflow_checkpoint: input.resolvedPpiFlowCheckpoint,
            ppiflow_antigen_chain: input.qualitySettings.ppiflow_antigen_chain,
            ppiflow_heavy_chain: input.qualitySettings.ppiflow_heavy_chain,
            ppiflow_light_chain: input.qualitySettings.ppiflow_light_chain,
            fampnn_max_psce: input.qualitySettings.fampnn_max_psce,
            fampnn_max_residue_psce: input.qualitySettings.fampnn_max_residue_psce,
            boltz_max_binder_rmsd: input.qualitySettings.boltz_max_binder_rmsd,
            boltz_min_ptm_interface: input.qualitySettings.boltz_min_ptm_interface,
            parallel_mode: input.parallelMode,
            designs_per_job: input.designsPerJob,
            pdbs_per_job: input.pdBsPerJob,
            seqs_per_job: input.pdBsPerJob,
            seqs_per_boltz_job: input.seqsPerBoltzJob,
            seqs_per_validation_job: input.seqsPerBoltzJob,
            skip_rfantibody: input.skipRFantibody || undefined,
            rfantibody_input_pdbs: input.rfantibodyInputPdbs.trim() || undefined,
            fampnn_collected_pdbs: input.fampnnCollectedPdbs.trim() || undefined,
            out_dir: input.customOutputDir.trim() || undefined,
        },
    };
};


