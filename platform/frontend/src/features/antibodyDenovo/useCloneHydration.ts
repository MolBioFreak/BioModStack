import { useEffect, useRef, type RefObject } from 'react';
import { hydrateFrustratometerSettings, type FrustratometerSettings } from '../../lib/frustratometerApi';
import { resolveExistingDeNovoGenerator } from '../../components/deNovoGeneratorSelection';
import type { QualitySettings } from '../../components/QualitySettingsPanel';
import type { CDRDefinition } from '../../components/CDRRangeSelector';
import { mergeQualitySettingsFromParams, parseLoopLengthRanges } from './helpers';
import type {
    BoltzgenCheckpointMode,
    BoltzgenScaffoldSource,
    DesignMode,
    FrameworkType,
    InteractiveGateStage,
    LoopLengthMode,
    LoopLengthRange,
    ParallelMode,
    SeqDesigner,
    StructureValidator,
} from './types';

export interface CloneHydrationTargets {
    interactiveWorkflowTouchedRef: RefObject<boolean>;
    interactiveGateStageTouchedRef: RefObject<boolean>;
    setQualitySettings: (v: QualitySettings) => void;
    setJobName: (v: string) => void;
    setNumDesigns: (v: number) => void;
    setSeqsPerDesign: (v: number) => void;
    setSeqsPerBoltzJob: (v: number) => void;
    setUseAntiberty: (v: boolean) => void;
    updateRunFrustratometer: (v: boolean) => void;
    setFrustratometerSettings: (v: FrustratometerSettings) => void;
    setRunStructureValidation: (v: boolean) => void;
    setRunAnarciiPost: (v: boolean) => void;
    setAnarciiIncludeChildren: (v: boolean) => void;
    setInteractiveWorkflow: (v: boolean) => void;
    setInteractiveGateStage: (v: InteractiveGateStage) => void;
    setPinnedGpus: (v: number[]) => void;
    setLockGpus: (v: boolean) => void;
    setParallelMode: (v: ParallelMode) => void;
    setDesignsPerJob: (v: number) => void;
    setPdBsPerJob: (v: number) => void;
    setBoltzgenUseFrameworkTemplate: (v: boolean) => void;
    setBoltzgenNanobodyFramework: (v: string) => void;
    setBoltzgenScaffoldLength: (v: string) => void;
    setBoltzgenCdrH1Length: (v: string) => void;
    setBoltzgenCdrH2Length: (v: string) => void;
    setBoltzgenCdrH3Length: (v: string) => void;
    setBoltzgenBatchSize: (v: number) => void;
    setBoltzgenParallelMode: (v: boolean) => void;
    setBoltzgenDesignsPerJob: (v: number) => void;
    setBoltzgenReuseExisting: (v: boolean) => void;
    setBoltzgenScaffoldSource: (v: BoltzgenScaffoldSource) => void;
    setBoltzgenCheckpointMode: (v: BoltzgenCheckpointMode) => void;
    setBoltzgenSkipInverseFolding: (v: boolean) => void;
    setBoltzgenInverseFoldAvoid: (v: string) => void;
    setBoltzgenInverseFoldNumSequences: (v: number) => void;
    setBoltzgenAvoidCysteine: (v: boolean) => void;
    setBoltzgenStepScale: (v: number | '') => void;
    setBoltzgenNoiseScale: (v: number | '') => void;
    setBoltzgenBudget: (v: number | '') => void;
    setBoltzgenViewReferenceStructure: (v: boolean) => void;
    setBoltzgenAlpha: (v: number) => void;
    setBoltzgenMaxRmsd: (v: number | '') => void;
    setBoltzgenMinPlddt: (v: number | '') => void;
    setBoltzgenMinConfScore: (v: number | '') => void;
    setBoltzgenFilterBiased: (v: boolean) => void;
    setBoltzgenMetricsOverride: (v: string) => void;
    setBoltzgenAdditionalFilters: (v: string) => void;
    setBoltzgenSizeBuckets: (v: string) => void;
    setPpiflowSeedInputDir: (v: string) => void;
    setPpiflowSeedComplexPath: (v: string | null) => void;
    setPpiflowSeedAntibodyChains: (v: string) => void;
    setPpiflowSeedAntigenChains: (v: string) => void;
    setCustomOutputDir: (v: string) => void;
    setTargetDnaSeq: (v: string) => void;
    setShowDnaInput: (v: boolean) => void;
    setStructureValidator: (v: StructureValidator) => void;
    setSeqDesigner: (v: SeqDesigner) => void;
    setFampnnConstraintMode: (v: 'generic' | 'antibody') => void;
    setFrameworkType: (v: FrameworkType) => void;
    setDesignMode: (v: DesignMode) => void;
    setSelectedCDRLoops: (v: Set<string>) => void;
    setRfantibodyLoopLengthMode: (v: LoopLengthMode) => void;
    setRfantibodyLoopLengthRanges: (v: Record<string, LoopLengthRange>) => void;
    setEnableRfantibodyFilter: (v: boolean) => void;
    setRfantibodyMinEpitopeContacts: (v: number) => void;
    setRfantibodyMaxEpitopeDistance: (v: number) => void;
    setRfantibodyMinTargetContacts: (v: number) => void;
    setRfantibodyMaxTargetDistance: (v: number) => void;
    setRfantibodyMaxEpitopeCentroidDistance: (v: number) => void;
    setRfantibodyContactDistanceThreshold: (v: number) => void;
    setRfantibodyTargetContactDistanceThreshold: (v: number) => void;
    setProtectTetrad: (v: boolean) => void;
    setManualCDRDefinitions: (v: CDRDefinition[]) => void;
    setShowCDREditor: (v: boolean) => void;
    queueRestoredSelection: (saved: Record<string, UntypedApiValue>) => void;
    restoreTargetFromSaved: (saved: Record<string, UntypedApiValue>) => Promise<void>;
    restoreFrameworkPreview: (saved: Record<string, UntypedApiValue>) => Promise<void>;
}

const applyCloneInitialValues = (
    initialValues: Record<string, UntypedApiValue>,
    isRefinementMode: boolean,
    t: CloneHydrationTargets,
) => {
    console.log('[ANTIBODY_DENOVO] Initializing from values:', initialValues);
    t.setQualitySettings(mergeQualitySettingsFromParams(initialValues));

    if (initialValues.job_name) t.setJobName(initialValues.job_name);
    else if (initialValues.name) t.setJobName(initialValues.name);
    if (initialValues.boltzgen_num_designs !== undefined && resolveExistingDeNovoGenerator(initialValues) === 'boltzgen') {
        t.setNumDesigns(initialValues.boltzgen_num_designs);
    } else if (initialValues.rfantibody_num_designs !== undefined) {
        t.setNumDesigns(initialValues.rfantibody_num_designs);
    }
    if (initialValues.seq_designer === 'caliby' && initialValues.caliby_num_seqs_per_pdb !== undefined) {
        t.setSeqsPerDesign(initialValues.caliby_num_seqs_per_pdb);
    } else if (initialValues.seqs_per_design !== undefined) {
        t.setSeqsPerDesign(initialValues.seqs_per_design);
    }
    if (initialValues.seqs_per_validation_job) t.setSeqsPerBoltzJob(initialValues.seqs_per_validation_job);
    else if (initialValues.seqs_per_boltz_job) t.setSeqsPerBoltzJob(initialValues.seqs_per_boltz_job);

    if (initialValues.run_immunogenicity_scoring !== undefined) t.setUseAntiberty(initialValues.run_immunogenicity_scoring);
    if (typeof initialValues.run_frustratometer === 'boolean') t.updateRunFrustratometer(initialValues.run_frustratometer);
    if (initialValues.frustratometer_settings !== undefined) {
        t.setFrustratometerSettings(hydrateFrustratometerSettings(initialValues.frustratometer_settings));
    }
    if (initialValues.run_structure_validation !== undefined) t.setRunStructureValidation(initialValues.run_structure_validation !== false);
    if (initialValues.run_anarcii_post !== undefined) t.setRunAnarciiPost(initialValues.run_anarcii_post);
    if (initialValues.anarcii_include_children !== undefined) t.setAnarciiIncludeChildren(initialValues.anarcii_include_children);
    if (!t.interactiveWorkflowTouchedRef.current) {
        if (initialValues.interactive_swa !== undefined) t.setInteractiveWorkflow(initialValues.interactive_swa);
        else if (initialValues.interactive_gating !== undefined) t.setInteractiveWorkflow(initialValues.interactive_gating);
    }
    if (
        !t.interactiveGateStageTouchedRef.current &&
        (
            initialValues.interactive_gate_stage === 'post_rfantibody' ||
            initialValues.interactive_gate_stage === 'post_boltzgen' ||
            initialValues.interactive_gate_stage === 'post_ppiflow_generator' ||
            initialValues.interactive_gate_stage === 'post_caliby' ||
            initialValues.interactive_gate_stage === 'post_structure_validation' ||
            initialValues.interactive_gate_stage === 'post_fampnn'
        )
    ) {
        t.setInteractiveGateStage(initialValues.interactive_gate_stage);
    }
    if (initialValues.use_antiberty !== undefined) t.setUseAntiberty(initialValues.use_antiberty);
    if (Array.isArray(initialValues.pinned_gpus)) t.setPinnedGpus(initialValues.pinned_gpus);
    if (typeof initialValues.lock_gpus === 'boolean') t.setLockGpus(initialValues.lock_gpus);
    if (initialValues.parallel_mode) t.setParallelMode(initialValues.parallel_mode);
    if (initialValues.designs_per_job) t.setDesignsPerJob(initialValues.designs_per_job);
    if (initialValues.pdbs_per_job) t.setPdBsPerJob(initialValues.pdbs_per_job);
    else if (initialValues.seqs_per_job) t.setPdBsPerJob(initialValues.seqs_per_job);
    if (typeof initialValues.boltzgen_use_framework_template === 'boolean') t.setBoltzgenUseFrameworkTemplate(initialValues.boltzgen_use_framework_template);
    if (typeof initialValues.boltzgen_nanobody_framework === 'string') t.setBoltzgenNanobodyFramework(initialValues.boltzgen_nanobody_framework);
    if (typeof initialValues.boltzgen_scaffold_length === 'string') t.setBoltzgenScaffoldLength(initialValues.boltzgen_scaffold_length);
    if (typeof initialValues.boltzgen_cdr_h1_length === 'string') t.setBoltzgenCdrH1Length(initialValues.boltzgen_cdr_h1_length);
    if (typeof initialValues.boltzgen_cdr_h2_length === 'string') t.setBoltzgenCdrH2Length(initialValues.boltzgen_cdr_h2_length);
    if (typeof initialValues.boltzgen_cdr_h3_length === 'string') t.setBoltzgenCdrH3Length(initialValues.boltzgen_cdr_h3_length);
    if (initialValues.boltzgen_batch_size !== undefined) t.setBoltzgenBatchSize(initialValues.boltzgen_batch_size);
    else if (initialValues.batch_size !== undefined) t.setBoltzgenBatchSize(initialValues.batch_size);
    if (typeof initialValues.boltzgen_parallel_mode === 'boolean') t.setBoltzgenParallelMode(initialValues.boltzgen_parallel_mode);
    if (initialValues.boltzgen_designs_per_job) t.setBoltzgenDesignsPerJob(initialValues.boltzgen_designs_per_job);
    if (typeof initialValues.boltzgen_reuse === 'boolean') t.setBoltzgenReuseExisting(initialValues.boltzgen_reuse);
    if (initialValues.boltzgen_scaffold_source === 'default_ensemble' || initialValues.boltzgen_scaffold_source === 'selected_scaffold' || initialValues.boltzgen_scaffold_source === 'sequence_template') {
        t.setBoltzgenScaffoldSource(initialValues.boltzgen_scaffold_source);
    }
    if (initialValues.boltzgen_checkpoint_mode === 'both' || initialValues.boltzgen_checkpoint_mode === 'diverse' || initialValues.boltzgen_checkpoint_mode === 'adherence') {
        t.setBoltzgenCheckpointMode(initialValues.boltzgen_checkpoint_mode);
    }
    if (typeof initialValues.boltzgen_skip_inverse_folding === 'boolean') t.setBoltzgenSkipInverseFolding(initialValues.boltzgen_skip_inverse_folding);
    if (typeof initialValues.boltzgen_inverse_fold_avoid === 'string') t.setBoltzgenInverseFoldAvoid(initialValues.boltzgen_inverse_fold_avoid);
    if (typeof initialValues.boltzgen_inverse_fold_num_sequences === 'number') t.setBoltzgenInverseFoldNumSequences(initialValues.boltzgen_inverse_fold_num_sequences);
    if (typeof initialValues.boltzgen_avoid_cysteine === 'boolean') t.setBoltzgenAvoidCysteine(initialValues.boltzgen_avoid_cysteine);
    if (typeof initialValues.boltzgen_step_scale === 'number') t.setBoltzgenStepScale(initialValues.boltzgen_step_scale);
    if (typeof initialValues.boltzgen_noise_scale === 'number') t.setBoltzgenNoiseScale(initialValues.boltzgen_noise_scale);
    if (typeof initialValues.boltzgen_budget === 'number') t.setBoltzgenBudget(initialValues.boltzgen_budget);
    if (typeof initialValues.boltzgen_view_reference_structure === 'boolean') {
        t.setBoltzgenViewReferenceStructure(initialValues.boltzgen_view_reference_structure);
    }
    if (typeof initialValues.boltzgen_alpha === 'number') t.setBoltzgenAlpha(initialValues.boltzgen_alpha);
    if (typeof initialValues.boltzgen_max_rmsd === 'number') t.setBoltzgenMaxRmsd(initialValues.boltzgen_max_rmsd);
    if (typeof initialValues.boltzgen_min_plddt === 'number' || initialValues.boltzgen_min_plddt === null) t.setBoltzgenMinPlddt(initialValues.boltzgen_min_plddt ?? '');
    if (typeof initialValues.boltzgen_min_conf_score === 'number') t.setBoltzgenMinConfScore(initialValues.boltzgen_min_conf_score);
    if (typeof initialValues.boltzgen_filter_biased === 'boolean') t.setBoltzgenFilterBiased(initialValues.boltzgen_filter_biased);
    if (typeof initialValues.boltzgen_metrics_override === 'string') t.setBoltzgenMetricsOverride(initialValues.boltzgen_metrics_override);
    if (typeof initialValues.boltzgen_additional_filters === 'string') t.setBoltzgenAdditionalFilters(initialValues.boltzgen_additional_filters);
    if (typeof initialValues.boltzgen_size_buckets === 'string') t.setBoltzgenSizeBuckets(initialValues.boltzgen_size_buckets);
    if (typeof initialValues.ppiflow_seed_input_dir === 'string') t.setPpiflowSeedInputDir(initialValues.ppiflow_seed_input_dir);
    else if (typeof initialValues.selected_input_dir === 'string' && String(initialValues.stage_family || '').trim().toLowerCase() === 'ppiflow') {
        t.setPpiflowSeedInputDir(initialValues.selected_input_dir);
    }
    if (typeof initialValues.ppiflow_seed_complex_path === 'string') t.setPpiflowSeedComplexPath(initialValues.ppiflow_seed_complex_path);
    if (typeof initialValues.antibody_chains === 'string' && initialValues.antibody_chains.trim()) {
        t.setPpiflowSeedAntibodyChains(initialValues.antibody_chains);
    }
    if (typeof initialValues.antigen_chains === 'string' && initialValues.antigen_chains.trim()) {
        t.setPpiflowSeedAntigenChains(initialValues.antigen_chains);
    }
    if (typeof initialValues.out_dir === 'string') t.setCustomOutputDir(initialValues.out_dir);
    if (initialValues.target_dna_seq) {
        t.setTargetDnaSeq(initialValues.target_dna_seq);
        t.setShowDnaInput(true);
    }
    if (['protenix', 'boltz2', 'esmfold2', 'opendde'].includes(initialValues.structure_validator)) {
        t.setStructureValidator(initialValues.structure_validator);
    } else if (initialValues.structure_validator === 'opendde_v2') {
        t.setStructureValidator('opendde');
    }
    if (initialValues.seq_design_fampnn) t.setSeqDesigner('fampnn');
    else if (initialValues.seq_design_caliby) t.setSeqDesigner('caliby');
    else if (initialValues.seq_design_antifold) t.setSeqDesigner('antifold');
    else if (initialValues.seq_design_proteinmpnn) t.setSeqDesigner('proteinmpnn');
    else if (
        initialValues.seq_design_fampnn === false &&
        initialValues.seq_design_caliby === false &&
        initialValues.seq_design_antifold === false &&
        initialValues.seq_design_proteinmpnn === false
    ) t.setSeqDesigner('none');
    else if (initialValues.seq_designer) t.setSeqDesigner(initialValues.seq_designer);
    if (initialValues.fampnn_constraint_mode) {
        t.setFampnnConstraintMode(initialValues.fampnn_constraint_mode);
    }
    if (initialValues.framework_type) t.setFrameworkType(initialValues.framework_type);
    if (initialValues.design_mode || initialValues.antibody_design_mode) {
        t.setDesignMode(initialValues.design_mode || initialValues.antibody_design_mode);
    }
    if (Array.isArray(initialValues.selected_cdr_loops)) {
        t.setSelectedCDRLoops(new Set(initialValues.selected_cdr_loops));
    } else if (initialValues.antibody_design_loops) {
        t.setSelectedCDRLoops(new Set(String(initialValues.antibody_design_loops).split(',').map((v: string) => v.trim()).filter(Boolean)));
    }
    if (initialValues.rfantibody_loop_length_mode === 'custom_ranges' || initialValues.rfantibody_loop_length_mode === 'defaults') {
        t.setRfantibodyLoopLengthMode(initialValues.rfantibody_loop_length_mode);
    }
    if (initialValues.rfantibody_loop_length_ranges_config || initialValues.rfantibody_loop_length_ranges) {
        t.setRfantibodyLoopLengthRanges(
            parseLoopLengthRanges(initialValues.rfantibody_loop_length_ranges_config || initialValues.rfantibody_loop_length_ranges)
        );
    }
    if (!isRefinementMode && typeof initialValues.enable_rfantibody_filter === 'boolean') {
        t.setEnableRfantibodyFilter(initialValues.enable_rfantibody_filter);
    }
    if (!isRefinementMode && initialValues.rfantibody_min_epitope_contacts !== undefined) {
        t.setRfantibodyMinEpitopeContacts(Math.max(0, Number(initialValues.rfantibody_min_epitope_contacts) || 0));
    }
    if (!isRefinementMode && initialValues.rfantibody_max_epitope_distance !== undefined) {
        t.setRfantibodyMaxEpitopeDistance(Math.max(0, Number(initialValues.rfantibody_max_epitope_distance) || 0));
    }
    if (!isRefinementMode && initialValues.rfantibody_min_target_contacts !== undefined) {
        t.setRfantibodyMinTargetContacts(Math.max(0, Number(initialValues.rfantibody_min_target_contacts) || 0));
    }
    if (!isRefinementMode && (initialValues as UntypedApiValue).rfantibody_max_target_distance !== undefined) {
        t.setRfantibodyMaxTargetDistance(Math.max(0, Number((initialValues as UntypedApiValue).rfantibody_max_target_distance) || 0));
    }
    if (!isRefinementMode && initialValues.rfantibody_max_epitope_centroid_distance !== undefined) {
        t.setRfantibodyMaxEpitopeCentroidDistance(Math.max(0, Number(initialValues.rfantibody_max_epitope_centroid_distance) || 0));
    }
    if (!isRefinementMode && initialValues.rfantibody_contact_distance_threshold !== undefined) {
        t.setRfantibodyContactDistanceThreshold(Math.max(0, Number(initialValues.rfantibody_contact_distance_threshold) || 0));
    }
    if (!isRefinementMode && initialValues.rfantibody_target_contact_distance_threshold !== undefined) {
        t.setRfantibodyTargetContactDistanceThreshold(Math.max(0, Number(initialValues.rfantibody_target_contact_distance_threshold) || 0));
    }
    if (typeof initialValues.protect_tetrad === 'boolean') t.setProtectTetrad(initialValues.protect_tetrad);
    else if (typeof initialValues.protect_vhh_tetrad === 'boolean') t.setProtectTetrad(initialValues.protect_vhh_tetrad);
    if (Array.isArray(initialValues.manual_cdr_definitions)) {
        const defs = initialValues.manual_cdr_definitions.map((d: UntypedApiValue) => ({
            ...d,
            residues: new Set(d.residues || []),
        }));
        t.setManualCDRDefinitions(defs);
        t.setShowCDREditor(defs.length > 0);
    }

    t.queueRestoredSelection(initialValues);
    t.restoreTargetFromSaved(initialValues)
        .catch((e) => console.error('[ANTIBODY_DENOVO] Failed to restore saved target state', e));
    t.restoreFrameworkPreview(initialValues)
        .catch((e) => console.error('[ANTIBODY_DENOVO] Failed to restore saved framework state', e));
};

export const useCloneHydration = (
    initialValues: Record<string, UntypedApiValue> | undefined,
    isRefinementMode: boolean,
    targets: CloneHydrationTargets,
) => {
    const latestTargetsRef = useRef(targets);
    useEffect(() => {
        latestTargetsRef.current = targets;
    });

    useEffect(() => {
        if (!initialValues) return;
        applyCloneInitialValues(initialValues, isRefinementMode, latestTargetsRef.current);
    }, [initialValues, isRefinementMode]);
};
