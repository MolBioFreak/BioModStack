import { EXECUTION_TARGET_STORAGE_KEY } from '../../lib/api';
import { TemplateManagerModal } from '../../components/TemplateManagerModal';
import type { QualitySettings } from '../../components/QualitySettingsPanel';
import { PRESETS } from '../../components/qualitySettingsLogic';
import { ANTIBODY_DENOVO_PIPELINE_MODE, ANTIBODY_REFINEMENT_PIPELINE_MODE } from '../../lib/antibodyModes';
import { resolveExistingDeNovoGenerator } from '../../components/deNovoGeneratorSelection';
import { hydrateBinderRound } from '../../lib/binderRound';
import { hydrateFrustratometerSettings } from '../../lib/frustratometerApi';
import {
    getSavedResidueSelection,
    hasLegacySavedBinderRound,
    hydrateDeNovoStageSelection,
    hydrateInitialInvocationDraft,
    mergeQualitySettingsFromParams,
    normalizeRfScreeningScope,
    parseLoopLengthRanges,
} from './helpers';
import type { AntibodyDenovoController } from './useAntibodyDenovoController';

interface TemplateLibraryModalProps {
    controller: AntibodyDenovoController;
}

export const TemplateLibraryModal = ({ controller }: TemplateLibraryModalProps) => {
    const {
        onLoadTemplate, setRetainedDraft, setRoundDraft, setInitialInvocationDraft, setLegacyBinderRoundMode, setDeNovoGenerator, setDeNovoStageSelection,
        setJobName, setPinnedGpus, setLockGpus, setNumDesigns, setSeqDesigner,
        setFampnnOverrides, setUseAntiberty, updateRunFrustratometer, setFrustratometerSettings, setRunStructureValidation,
        setRunAnarciiPost, setAnarciiIncludeChildren, setInteractiveWorkflow, setInteractiveGateStage, interactiveWorkflowTouchedRef,
        interactiveGateStageTouchedRef, setStructureValidator, setSeqsPerDesign, setParallelMode, setDesignsPerJob,
        setPdBsPerJob, setSeqsPerBoltzJob, showTemplateManager, setShowTemplateManager, setDesignMode,
        setSelectedCDRLoops, setProtectTetrad, setRfantibodyLoopLengthMode, setRfantibodyLoopLengthRanges, setEnableRfantibodyFilter,
        setRfantibodyScreenReferenceScope, setRfantibodyMinEpitopeContacts, setRfantibodyMaxEpitopeDistance, setRfantibodyMinTargetContacts, setRfantibodyMaxTargetDistance,
        setRfantibodyMaxEpitopeCentroidDistance, setRfantibodyContactDistanceThreshold, setRfantibodyTargetContactDistanceThreshold, setManualCDRDefinitions, setShowCDREditor,
        authoringDraft, setQualitySettings, setTargetDnaSeq, setShowDnaInput, setCustomOutputDir,
    } = controller;
    const { isRefinementMode } = controller.refinement;
    const { queueRestoredSelection, restoreTargetFromSaved } = controller.target;
    const { setFrameworkType, setCustomFrameworkPath, setSabdabFramework, restoreFrameworkPreview } = controller.framework;
    const {
        setBoltzgenUseFrameworkTemplate, setBoltzgenScaffoldSource, setBoltzgenNanobodyFramework, setBoltzgenScaffoldLength, setBoltzgenBatchSize,
        setBoltzgenParallelMode, setBoltzgenDesignsPerJob, setBoltzgenReuseExisting, setBoltzgenCdrH1Length, setBoltzgenCdrH2Length,
        setBoltzgenCdrH3Length, setBoltzgenViewReferenceStructure, setBoltzgenCheckpointMode, setBoltzgenSkipInverseFolding, setBoltzgenInverseFoldAvoid,
        setBoltzgenInverseFoldNumSequences, setBoltzgenAvoidCysteine, setBoltzgenStepScale, setBoltzgenNoiseScale, setBoltzgenBudget,
        setBoltzgenAlpha, setBoltzgenMaxRmsd, setBoltzgenMinPlddt, setBoltzgenMinConfScore, setBoltzgenFilterBiased,
        setBoltzgenMetricsOverride, setBoltzgenAdditionalFilters, setBoltzgenSizeBuckets, setPpiflowSeedComplexPath, setPpiflowSeedInputDir,
        setPpiflowSeedAntibodyChains, setPpiflowSeedAntigenChains,
    } = controller.generators;
    const { setBc2Settings } = controller.bc2;
    return (
        <TemplateManagerModal
            isOpen={showTemplateManager}
            onClose={() => setShowTemplateManager(false)}
            onSelect={(template) => {
                if (onLoadTemplate) { onLoadTemplate(template); return; }
                console.log('[TEMPLATE_LOAD] ======= LOADING TEMPLATE =======');
                console.log('[TEMPLATE_LOAD] Template name:', template.name);
                console.log('[TEMPLATE_LOAD] Template id:', template.id);
                console.log('[TEMPLATE_LOAD] All params:', JSON.stringify(template.params, null, 2));
                try {
                    // Load template params into state
                    const p = template.params || {};
                    setRetainedDraft(p);
                    if (!isRefinementMode) {
                        setRoundDraft(hydrateBinderRound(p));
                        setInitialInvocationDraft(hydrateInitialInvocationDraft(p));
                        setLegacyBinderRoundMode(hasLegacySavedBinderRound(p));
                    }
                    setFampnnOverrides(p.fampnn_analysis_overrides);
                    const loaded: string[] = [];
                    const skipped: string[] = [];
                    interactiveWorkflowTouchedRef.current = false;
                    interactiveGateStageTouchedRef.current = false;

                    // Core settings (check both new and old field names for backward compatibility)
                    if (p.job_name) { setJobName(p.job_name); loaded.push('job_name'); } else { skipped.push('job_name'); }
                    if (!isRefinementMode) {
                        setDeNovoGenerator(resolveExistingDeNovoGenerator(p));
                        if (p.bindcraft2_settings && typeof p.bindcraft2_settings === 'object' && !Array.isArray(p.bindcraft2_settings)) {
                            setBc2Settings(p.bindcraft2_settings);
                        }
                        loaded.push('denovo_generator');
                        setDeNovoStageSelection(hydrateDeNovoStageSelection(p));
                        if (
                            p.initial_orchestration_sequence_design !== undefined ||
                            p.initial_orchestration_ppiflow !== undefined ||
                            p.initial_orchestration_validation !== undefined ||
                            p.initial_orchestration_qc !== undefined
                        ) {
                            loaded.push('initial_orchestration_*');
                        }
                    }
                    if (p.framework_type) { setFrameworkType(p.framework_type); loaded.push('framework_type'); } else { skipped.push('framework_type'); }
                    if (p.seq_designer) { setSeqDesigner(p.seq_designer); loaded.push('seq_designer'); }
                    else if (p.seq_design_caliby === true) { setSeqDesigner('caliby'); loaded.push('seq_design_caliby'); }
                    else if (p.seq_design_fampnn === false && p.seq_design_caliby === false && p.seq_design_antifold === false && p.seq_design_proteinmpnn === false) { setSeqDesigner('none'); loaded.push('seq_designer:none'); }
                    else { skipped.push('seq_designer'); }
                    if (p.rfantibody_num_designs) { setNumDesigns(p.rfantibody_num_designs); loaded.push('rfantibody_num_designs'); } else { skipped.push('rfantibody_num_designs'); }
                    if (p.seq_designer === 'caliby' && p.caliby_num_seqs_per_pdb !== undefined) { setSeqsPerDesign(p.caliby_num_seqs_per_pdb); loaded.push('caliby_num_seqs_per_pdb'); }
                    else if (p.seqs_per_design !== undefined) { setSeqsPerDesign(p.seqs_per_design); loaded.push('seqs_per_design'); } else { skipped.push('seqs_per_design'); }
                    if (typeof p.run_immunogenicity_scoring === 'boolean') { setUseAntiberty(p.run_immunogenicity_scoring); loaded.push('run_immunogenicity_scoring'); }
                    if (typeof p.run_frustratometer === 'boolean') { updateRunFrustratometer(p.run_frustratometer); loaded.push('run_frustratometer'); }
                    if (p.frustratometer_settings !== undefined) {
                        setFrustratometerSettings(hydrateFrustratometerSettings(p.frustratometer_settings));
                        loaded.push('frustratometer_settings');
                    }
                    if (typeof p.run_structure_validation === 'boolean') { setRunStructureValidation(p.run_structure_validation); loaded.push('run_structure_validation'); }
                    if (typeof p.run_anarcii_post === 'boolean') { setRunAnarciiPost(p.run_anarcii_post); loaded.push('run_anarcii_post'); }
                    if (typeof p.anarcii_include_children === 'boolean') { setAnarciiIncludeChildren(p.anarcii_include_children); loaded.push('anarcii_include_children'); }
                    if (typeof p.boltzgen_use_framework_template === 'boolean') {
                        setBoltzgenUseFrameworkTemplate(p.boltzgen_use_framework_template);
                        loaded.push('boltzgen_use_framework_template');
                    }
                    if (typeof p.boltzgen_batch_size === 'number') {
                        setBoltzgenBatchSize(p.boltzgen_batch_size);
                        loaded.push('boltzgen_batch_size');
                    } else if (typeof p.batch_size === 'number') {
                        setBoltzgenBatchSize(p.batch_size);
                        loaded.push('batch_size');
                    }
                    if (typeof p.boltzgen_parallel_mode === 'boolean') {
                        setBoltzgenParallelMode(p.boltzgen_parallel_mode);
                        loaded.push('boltzgen_parallel_mode');
                    }
                    if (typeof p.boltzgen_designs_per_job === 'number') {
                        setBoltzgenDesignsPerJob(p.boltzgen_designs_per_job);
                        loaded.push('boltzgen_designs_per_job');
                    }
                    if (typeof p.boltzgen_view_reference_structure === 'boolean') {
                        setBoltzgenViewReferenceStructure(p.boltzgen_view_reference_structure);
                        loaded.push('boltzgen_view_reference_structure');
                    }
                    if (typeof p.boltzgen_reuse === 'boolean') {
                        setBoltzgenReuseExisting(p.boltzgen_reuse);
                        loaded.push('boltzgen_reuse');
                    }
                    if (typeof p.boltzgen_nanobody_framework === 'string') {
                        setBoltzgenNanobodyFramework(p.boltzgen_nanobody_framework);
                        loaded.push('boltzgen_nanobody_framework');
                    }
                    if (p.boltzgen_scaffold_source === 'default_ensemble' || p.boltzgen_scaffold_source === 'selected_scaffold' || p.boltzgen_scaffold_source === 'sequence_template') {
                        setBoltzgenScaffoldSource(p.boltzgen_scaffold_source);
                        loaded.push('boltzgen_scaffold_source');
                    }
                    if (typeof p.boltzgen_scaffold_length === 'string') {
                        setBoltzgenScaffoldLength(p.boltzgen_scaffold_length);
                        loaded.push('boltzgen_scaffold_length');
                    }
                    if (typeof p.boltzgen_cdr_h1_length === 'string') { setBoltzgenCdrH1Length(p.boltzgen_cdr_h1_length); loaded.push('boltzgen_cdr_h1_length'); }
                    if (typeof p.boltzgen_cdr_h2_length === 'string') { setBoltzgenCdrH2Length(p.boltzgen_cdr_h2_length); loaded.push('boltzgen_cdr_h2_length'); }
                    if (typeof p.boltzgen_cdr_h3_length === 'string') { setBoltzgenCdrH3Length(p.boltzgen_cdr_h3_length); loaded.push('boltzgen_cdr_h3_length'); }
                    if (p.boltzgen_checkpoint_mode === 'both' || p.boltzgen_checkpoint_mode === 'diverse' || p.boltzgen_checkpoint_mode === 'adherence') {
                        setBoltzgenCheckpointMode(p.boltzgen_checkpoint_mode);
                        loaded.push('boltzgen_checkpoint_mode');
                    }
                    if (typeof p.boltzgen_skip_inverse_folding === 'boolean') { setBoltzgenSkipInverseFolding(p.boltzgen_skip_inverse_folding); loaded.push('boltzgen_skip_inverse_folding'); }
                    if (typeof p.boltzgen_inverse_fold_avoid === 'string') { setBoltzgenInverseFoldAvoid(p.boltzgen_inverse_fold_avoid); loaded.push('boltzgen_inverse_fold_avoid'); }
                    if (typeof p.boltzgen_inverse_fold_num_sequences === 'number') { setBoltzgenInverseFoldNumSequences(p.boltzgen_inverse_fold_num_sequences); loaded.push('boltzgen_inverse_fold_num_sequences'); }
                    if (typeof p.boltzgen_avoid_cysteine === 'boolean') { setBoltzgenAvoidCysteine(p.boltzgen_avoid_cysteine); loaded.push('boltzgen_avoid_cysteine'); }
                    if (typeof p.boltzgen_step_scale === 'number') { setBoltzgenStepScale(p.boltzgen_step_scale); loaded.push('boltzgen_step_scale'); }
                    if (typeof p.boltzgen_noise_scale === 'number') { setBoltzgenNoiseScale(p.boltzgen_noise_scale); loaded.push('boltzgen_noise_scale'); }
                    if (typeof p.boltzgen_budget === 'number') { setBoltzgenBudget(p.boltzgen_budget); loaded.push('boltzgen_budget'); }
                    if (typeof p.boltzgen_alpha === 'number') { setBoltzgenAlpha(p.boltzgen_alpha); loaded.push('boltzgen_alpha'); }
                    if (typeof p.boltzgen_max_rmsd === 'number') { setBoltzgenMaxRmsd(p.boltzgen_max_rmsd); loaded.push('boltzgen_max_rmsd'); }
                    if (typeof p.boltzgen_min_plddt === 'number' || p.boltzgen_min_plddt === null) { setBoltzgenMinPlddt(p.boltzgen_min_plddt ?? ''); loaded.push('boltzgen_min_plddt'); }
                    if (typeof p.boltzgen_min_conf_score === 'number') { setBoltzgenMinConfScore(p.boltzgen_min_conf_score); loaded.push('boltzgen_min_conf_score'); }
                    if (typeof p.boltzgen_filter_biased === 'boolean') { setBoltzgenFilterBiased(p.boltzgen_filter_biased); loaded.push('boltzgen_filter_biased'); }
                    if (typeof p.boltzgen_metrics_override === 'string') { setBoltzgenMetricsOverride(p.boltzgen_metrics_override); loaded.push('boltzgen_metrics_override'); }
                    if (typeof p.boltzgen_additional_filters === 'string') { setBoltzgenAdditionalFilters(p.boltzgen_additional_filters); loaded.push('boltzgen_additional_filters'); }
                    if (typeof p.boltzgen_size_buckets === 'string') { setBoltzgenSizeBuckets(p.boltzgen_size_buckets); loaded.push('boltzgen_size_buckets'); }
                    if (typeof p.ppiflow_seed_input_dir === 'string') { setPpiflowSeedInputDir(p.ppiflow_seed_input_dir); loaded.push('ppiflow_seed_input_dir'); }
                    else if (typeof p.selected_input_dir === 'string' && p.stage_family === 'ppiflow') { setPpiflowSeedInputDir(p.selected_input_dir); loaded.push('selected_input_dir'); }
                    if (typeof p.ppiflow_seed_complex_path === 'string') { setPpiflowSeedComplexPath(p.ppiflow_seed_complex_path); loaded.push('ppiflow_seed_complex_path'); }
                    if (typeof p.antibody_chains === 'string' && p.antibody_chains.trim()) { setPpiflowSeedAntibodyChains(p.antibody_chains); loaded.push('antibody_chains'); }
                    if (typeof p.antigen_chains === 'string' && p.antigen_chains.trim()) { setPpiflowSeedAntigenChains(p.antigen_chains); loaded.push('antigen_chains'); }
                    if (typeof p.interactive_swa === 'boolean') { setInteractiveWorkflow(p.interactive_swa); loaded.push('interactive_swa'); }
                    else if (typeof p.interactive_gating === 'boolean') { setInteractiveWorkflow(p.interactive_gating); loaded.push('interactive_gating'); }
                    if (
                        p.interactive_gate_stage === 'post_rfantibody' ||
                        p.interactive_gate_stage === 'post_boltzgen' ||
                        p.interactive_gate_stage === 'post_ppiflow_generator' ||
                        p.interactive_gate_stage === 'post_caliby' ||
                        p.interactive_gate_stage === 'post_structure_validation' ||
                        p.interactive_gate_stage === 'post_fampnn'
                    ) {
                        setInteractiveGateStage(p.interactive_gate_stage);
                        loaded.push('interactive_gate_stage');
                    }
                    if (p.structure_validator === 'protenix' || p.structure_validator === 'boltz2' || p.structure_validator === 'esmfold2' || p.structure_validator === 'opendde') { setStructureValidator(p.structure_validator); loaded.push('structure_validator'); } else if (p.structure_validator === 'opendde_v2') { setStructureValidator('opendde'); loaded.push('structure_validator'); }
                    if (p.parallel_mode) { setParallelMode(p.parallel_mode); loaded.push('parallel_mode'); } else { skipped.push('parallel_mode'); }
                    if (p.designs_per_job) { setDesignsPerJob(p.designs_per_job); loaded.push('designs_per_job'); }
                    if (p.pdbs_per_job) { setPdBsPerJob(p.pdbs_per_job); loaded.push('pdbs_per_job'); }
                    else if (p.seqs_per_job) { setPdBsPerJob(p.seqs_per_job); loaded.push('seqs_per_job'); }
                    if (p.seqs_per_validation_job) { setSeqsPerBoltzJob(p.seqs_per_validation_job); loaded.push('seqs_per_validation_job'); }
                    else if (p.seqs_per_boltz_job) { setSeqsPerBoltzJob(p.seqs_per_boltz_job); loaded.push('seqs_per_boltz_job'); }
                    if (Array.isArray(p.pinned_gpus)) { setPinnedGpus(p.pinned_gpus); loaded.push('pinned_gpus'); }
                    if (typeof p.lock_gpus === 'boolean') { setLockGpus(p.lock_gpus); loaded.push('lock_gpus'); }
                    if (typeof p.out_dir === 'string') { setCustomOutputDir(p.out_dir); loaded.push('out_dir'); }
                    // Design mode
                    if (p.design_mode) { setDesignMode(p.design_mode); loaded.push('design_mode'); } else { skipped.push('design_mode'); }
                    if (Array.isArray(p.selected_cdr_loops)) { setSelectedCDRLoops(new Set(p.selected_cdr_loops)); loaded.push('selected_cdr_loops'); }
                    if (p.rfantibody_loop_length_mode === 'custom_ranges' || p.rfantibody_loop_length_mode === 'defaults') {
                        setRfantibodyLoopLengthMode(p.rfantibody_loop_length_mode);
                        loaded.push('rfantibody_loop_length_mode');
                    }
                    if (p.rfantibody_loop_length_ranges_config || p.rfantibody_loop_length_ranges) {
                        setRfantibodyLoopLengthRanges(
                            parseLoopLengthRanges(p.rfantibody_loop_length_ranges_config || p.rfantibody_loop_length_ranges)
                        );
                        loaded.push('rfantibody_loop_length_ranges');
                    }
                    if (!isRefinementMode && typeof p.enable_rfantibody_filter === 'boolean') {
                        setEnableRfantibodyFilter(p.enable_rfantibody_filter);
                        loaded.push('enable_rfantibody_filter');
                    }
                    if (!isRefinementMode && p.rfantibody_screen_reference_scope !== undefined) {
                        setRfantibodyScreenReferenceScope(normalizeRfScreeningScope(p.rfantibody_screen_reference_scope));
                        loaded.push('rfantibody_screen_reference_scope');
                    }
                    if (!isRefinementMode && p.rfantibody_min_epitope_contacts !== undefined) {
                        setRfantibodyMinEpitopeContacts(Math.max(0, Number(p.rfantibody_min_epitope_contacts) || 0));
                        loaded.push('rfantibody_min_epitope_contacts');
                    }
                    if (!isRefinementMode && p.rfantibody_max_epitope_distance !== undefined) {
                        setRfantibodyMaxEpitopeDistance(Math.max(0, Number(p.rfantibody_max_epitope_distance) || 0));
                        loaded.push('rfantibody_max_epitope_distance');
                    }
                    if (!isRefinementMode && p.rfantibody_min_target_contacts !== undefined) {
                        setRfantibodyMinTargetContacts(Math.max(0, Number(p.rfantibody_min_target_contacts) || 0));
                        loaded.push('rfantibody_min_target_contacts');
                    }
                    if (!isRefinementMode && (p as UntypedApiValue).rfantibody_max_target_distance !== undefined) {
                        setRfantibodyMaxTargetDistance(Math.max(0, Number((p as UntypedApiValue).rfantibody_max_target_distance) || 0));
                        loaded.push('rfantibody_max_target_distance');
                    }
                    if (!isRefinementMode && p.rfantibody_max_epitope_centroid_distance !== undefined) {
                        setRfantibodyMaxEpitopeCentroidDistance(Math.max(0, Number(p.rfantibody_max_epitope_centroid_distance) || 0));
                        loaded.push('rfantibody_max_epitope_centroid_distance');
                    }
                    if (!isRefinementMode && p.rfantibody_contact_distance_threshold !== undefined) {
                        setRfantibodyContactDistanceThreshold(Math.max(0, Number(p.rfantibody_contact_distance_threshold) || 0));
                        loaded.push('rfantibody_contact_distance_threshold');
                    }
                    if (!isRefinementMode && p.rfantibody_target_contact_distance_threshold !== undefined) {
                        setRfantibodyTargetContactDistanceThreshold(Math.max(0, Number(p.rfantibody_target_contact_distance_threshold) || 0));
                        loaded.push('rfantibody_target_contact_distance_threshold');
                    }
                    if (typeof p.protect_tetrad === 'boolean') { setProtectTetrad(p.protect_tetrad); loaded.push('protect_tetrad'); }
                    else if (typeof p.protect_vhh_tetrad === 'boolean') { setProtectTetrad(p.protect_vhh_tetrad); loaded.push('protect_vhh_tetrad'); }
                    if (p.uploaded_path) { loaded.push('uploaded_path'); } else { skipped.push('uploaded_path'); }
                    if (p.target_source) {
                        loaded.push('target_source');
                    }
                    queueRestoredSelection(p);
                    restoreTargetFromSaved(p).catch((err) => console.error('[TEMPLATE_LOAD] Failed to restore target state:', err));
                    if (p.selected_chain || p.antigen_chains) { loaded.push('selected_chain'); } else { skipped.push('selected_chain'); }
                    if (getSavedResidueSelection(p).length > 0) { loaded.push('selected_residues'); } else { skipped.push('selected_residues'); }
                    if (p.target_dna_seq) { setTargetDnaSeq(p.target_dna_seq); setShowDnaInput(true); loaded.push('target_dna_seq'); }
                    // Quality settings - check both old and new field names
                    const hasQualityOverrides = Boolean(
                        p.quality_settings ||
                        p.qualitySettings ||
                        p.distance_constraint !== undefined ||
                        p.constraint !== undefined ||
                        (Object.keys(PRESETS.balanced) as Array<keyof QualitySettings>).some((key) => p[key] !== undefined)
                    );
                    if (hasQualityOverrides) {
                        setQualitySettings(mergeQualitySettingsFromParams(p));
                        loaded.push('quality_settings');
                    }
                    // Manual CDR definitions - deserialize from arrays
                    if (Array.isArray(p.manual_cdr_definitions)) {
                        const defs = p.manual_cdr_definitions.map((d: UntypedApiValue) => ({
                            ...d,
                            residues: new Set(d.residues || [])
                        }));
                        setManualCDRDefinitions(defs);
                        setShowCDREditor(defs.length > 0);
                        loaded.push('manual_cdr_definitions');
                    }
                    if (p.custom_framework_path && p.framework_type !== 'sabdab') {
                        setCustomFrameworkPath(p.custom_framework_path);
                        loaded.push('custom_framework_path');
                    }
                    if (p.sabdab_framework) {
                        setSabdabFramework(p.sabdab_framework);
                        loaded.push('sabdab_framework');
                    }
                    restoreFrameworkPreview(p).catch((err) => console.error('[TEMPLATE_LOAD] Failed to restore framework state:', err));

                    console.log('[TEMPLATE_LOAD] Loaded fields:', loaded.join(', '));
                    console.log('[TEMPLATE_LOAD] Skipped fields (not in template):', skipped.join(', '));
                    console.log('[TEMPLATE_LOAD] Successfully loaded template ✓');
                } catch (err) {
                    console.error('[TEMPLATE_LOAD] Error loading template:', err);
                }
            }}
            currentParams={{ ...authoringDraft, execution_target_id: sessionStorage.getItem(EXECUTION_TARGET_STORAGE_KEY) || null }}
            currentModelId="template_antibody_denovo"
            currentMode={isRefinementMode ? ANTIBODY_REFINEMENT_PIPELINE_MODE : ANTIBODY_DENOVO_PIPELINE_MODE}
            baseTemplateId="binder_design"
        />
    );
};
