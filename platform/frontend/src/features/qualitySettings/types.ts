import type { ColabfoldMsaSettings } from '../../lib/msaPolicy';
import type {
    OpenDDEDistanceConstraint,
    OpenDDELayerNormType,
    OpenDDETfgConstraint,
} from '../opendde/chemistryModel/types';

export type PPIFlowStageMode = 'off' | 'post_rfantibody' | 'post_ppiflow' | 'post_fampnn' | 'both';
export type PPIFlowRegionMode = 'selected_cdrs' | 'all_cdrs' | 'framework_only' | 'all_antibody';
export type PPIFlowObjectiveMode = 'selected_interface' | 'loop_target' | 'loop_epitope' | 'balanced';
export type PPIFlowTuningProfile = 'stage_optimized' | 'manual';

export interface QualitySettings extends Partial<ColabfoldMsaSettings> {
    // Additional Caliby fields are supplied by its model-owned schema.
    [key: `caliby_${string}`]: UntypedApiValue;
    // Local MSA search quality (used by MSA-consuming validators)
    msa_preset: 'maximum' | 'balanced' | 'fast';

    // RFantibody settings (backbone diffusion)
    rfantibody_diffusion_steps: number;
    rfantibody_noise_scale_ca: number;
    rfantibody_noise_scale_frame: number;
    rfantibody_guide_scale: number;
    rfantibody_ckpt_override: string;
    rfantibody_debug_repo_overlay: boolean;

    // Boltz-2 settings (structure validation)
    boltz_sampling_steps: number;
    boltz_recycling_steps: number;
    boltz_num_samples: number;
    boltz_use_potentials: boolean;
    boltz_use_msa: boolean;
    boltz_step_scale: number | null;
    // Boltz-2 affinity prediction (quality feature)
    boltz_predict_affinity: boolean;
    boltz_diffusion_samples_affinity: number;
    boltz_anchor_target: boolean;
    boltz_anchor_strict: boolean;

    // Protenix settings (structure validation)
    protenix_model_weights: string;
    protenix_seeds: string;
    protenix_n_sample: number;
    protenix_n_step: number;
    protenix_n_cycle: number;
    protenix_use_msa: boolean;
    protenix_msa_backend: 'auto' | 'local' | 'colabfold_api' | 'neurosnap_api';
    msa_neurosnap_coverage_percent?: number;
    msa_neurosnap_identity_percent?: number;
    msa_neurosnap_max_sequences?: number;
    msa_neurosnap_force_uppercase?: boolean;
    msa_neurosnap_pad_sequences?: boolean;
    protenix_use_template: boolean;
    protenix_anchor_target: boolean;
    protenix_anchor_strict: boolean;
    protenix_enable_cache: boolean;
    protenix_enable_fusion: boolean;
    protenix_auto_oom_retry: boolean;
    protenix_oom_retry_attempts: number;

    // OpenDDE v2 settings (structure validation, v2-only)
    opendde_checkpoint: 'opendde_v2' | 'opendde_v2_co';
    opendde_seeds: string;
    opendde_n_sample: number;
    opendde_n_step: number;
    opendde_n_cycle: number;
    opendde_use_msa: boolean;
    opendde_msa_backend: 'auto' | 'neurosnap_api' | 'colabfold_api' | 'none';
    opendde_dtype: 'bf16' | 'fp32';
    opendde_kernel_mode: 'auto' | '1' | '0';
    opendde_low_memory: boolean;
    opendde_numeric_mode: 'default' | 'compat';
    opendde_triatt_kernel: 'auto' | 'cuequivariance' | 'torch';
    opendde_trimul_kernel: 'auto' | 'cuequivariance' | 'torch';
    opendde_enable_cache: boolean;
    opendde_enable_fusion: boolean;
    opendde_enable_tf32: boolean;
    opendde_deterministic: boolean;
    opendde_layernorm_type: OpenDDELayerNormType;
    opendde_enable_epitope_constraint: boolean;
    opendde_epitope_max_distance: number;
    opendde_use_tfg_guidance: boolean;
    opendde_tfg_rigid: string[];
    opendde_distance_constraint?: OpenDDEDistanceConstraint;
    opendde_tfg_constraint?: OpenDDETfgConstraint;
    opendde_need_atom_confidence: boolean;
    opendde_cp_size: number;
    colabfold_api_host: string;
    msa_use_gpu: boolean;
    msa_local_db: string;
    msa_cache_dir: string;
    msa_threads: number | null;
    msa_gpu_mode: string;
    msa_gpu_threshold: number;
    msa_preferred_gpus: string;
    msa_excluded_gpus: string;
    msa_gpu_server_mode: string;
    msa_gpu_server_wait_timeout: number;
    msa_gpu_server_db_load_mode: number;
    msa_gpu_server_startup_wait: number;

    // FAMPNN settings (sequence design)
    fampnn_checkpoint: string;
    fampnn_checkpoint_path: string;
    fampnn_temperature: number;
    fampnn_num_steps: number;
    fampnn_psce_threshold: number;
    lock_target_chains: boolean;
    lock_antibody_framework: boolean;

    // Caliby settings (experimental sequence design)
    caliby_model_name: string;
    caliby_temperature: number;
    caliby_batch_size: number;
    caliby_num_workers: number;
    caliby_clean_num_workers: number;
    caliby_omit_aas: string;
    caliby_run_self_consistency_eval: boolean;
    caliby_self_consistency_num_models: number;
    caliby_self_consistency_num_recycles: number;
    caliby_self_consistency_use_multimer: boolean;
    enable_caliby_filter: boolean;
    caliby_max_potts_energy: number | null;
    caliby_min_sc_plddt: number | null;
    caliby_max_sc_rmsd: number | null;
    caliby_fixed_pos_override_seq: string;
    caliby_pos_restrict_aatype: string;
    caliby_symmetry_pos: string;
    caliby_sampling_overrides_json: string;

    // PPIFlow stage control (backbone refinement and/or post-sequence maturation)
    run_maturation: boolean;
    ppiflow_stage_mode: PPIFlowStageMode;
    ppiflow_tuning_profile: PPIFlowTuningProfile;
    ppiflow_start_t: number;
    ppiflow_samples_per_target: number;
    ppiflow_retry_limit: number;
    ppiflow_config: string;
    ppiflow_weights_dir: string;
    ppiflow_checkpoint_path: string;
    ppiflow_rotamer_enrichment_enabled: boolean;
    ppiflow_require_anchors: boolean;
    ppiflow_rotamer_shell_cutoff: number;
    ppiflow_objective_mode: PPIFlowObjectiveMode;
    ppiflow_objective_threshold: number;
    maturation_anchor_threshold: number;
    maturation_anchor_distance_cutoff: number;
    maturation_min_improvement: number;
    maturation_redesign_temp: number;
    maturation_redesign_steps: number;
    maturation_design_mode: string;
    maturation_designs_per_job: number;
    maturation_filter_percentile: number;
    maturation_redesign_enabled: boolean;
    maturation_redesign_top_n: number;
    ppiflow_checkpoint: string;
    ppiflow_antigen_chain: string;
    ppiflow_heavy_chain: string;
    ppiflow_light_chain: string;
    ppiflow_backbone_region_mode: PPIFlowRegionMode;
    ppiflow_maturation_region_mode: PPIFlowRegionMode;
    ppiflow_backbone_loop_scope: string;
    ppiflow_maturation_loop_scope: string;

    // Pre-Boltz filtering (saves compute by rejecting low-quality designs before expensive validation)
    fampnn_max_psce: number | null;
    fampnn_max_residue_psce: number | null;

    // Post-Boltz validation filtering (applied after Boltz-2 structure prediction)
    boltz_max_binder_rmsd: number | null;
    boltz_min_ptm_interface: number | null;
}

export interface QualitySettingsPanelProps {
    settings: QualitySettings;
    onSettingsChange: (settings: QualitySettings) => void;
    structureValidator?: 'boltz2' | 'protenix' | 'esmfold2' | 'opendde';
    allowPostPpiFlowRetry?: boolean;
    showRfantibodySettings?: boolean;
    showStructureValidationSettings?: boolean;
    showFampnnSettings?: boolean;
    showCalibySettings?: boolean;
    showPreValidationFiltering?: boolean;
    showPostValidationFiltering?: boolean;
    selectedHotspots?: string[];
}

export interface PPIFlowSettingsFieldsProps {
    settings: QualitySettings;
    onSettingsChange: (settings: QualitySettings) => void;
    allowPostPpiFlowRetry?: boolean;
}

export type UpdateQualitySetting = <K extends keyof QualitySettings>(key: K, value: QualitySettings[K]) => void;

export const normalizeProtenixModel = () => 'protenix-v2';

export const FAMPNN_CHECKPOINT_OPTIONS = [
    {
        value: 'fampnn_0_0.pt',
        label: 'FAMPNN (0.0A)',
        description: 'Full PDB dataset, 0.0A noise. Use when you want the strict no-noise checkpoint.',
    },
    {
        value: 'fampnn_0_3.pt',
        label: 'FAMPNN (0.3A)',
        description: 'Full PDB dataset, 0.3A noise. Recommended upstream for sequence design.',
    },
    {
        value: 'fampnn_0_3_cath.pt',
        label: 'FAMPNN (0.3A, CATH)',
        description: 'CATH 0.3A checkpoint; best for mutation scoring.',
    },
] as const;

export const FAMPNN_TEMPERATURE_PRESETS = [
    { label: 'Deterministic', value: 0.03 },
    { label: 'Balanced', value: 0.1 },
    { label: 'Creative', value: 0.3 },
] as const;

export const MSA_PRESET_INFO: Record<QualitySettings['msa_preset'], { label: string; description: string }> = {
    maximum: { label: 'Maximum', description: 'Full ColabFold-style search with expansion. Highest coverage, slowest.' },
    balanced: { label: 'Balanced', description: 'Environmental search without expansion. Good default tradeoff.' },
    fast: { label: 'Fast', description: 'UniRef30-only style search. Best for quick screening.' },
};
