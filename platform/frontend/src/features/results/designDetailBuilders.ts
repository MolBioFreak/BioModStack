import type { Design, Job } from '../../lib/api';
import { formatBmsBlobRefSummary, isBmsBlobRef } from '../../lib/blobRefs';
import type { OutputSourceFilter } from '../../components/designOutputSource';
import { hasExplicitBinderTargetRoles } from './metricHelpers';
import {
    asRecord,
    filterStageSequenceToBinderChains,
    formatLineagePathSummary,
    formatStageDescriptor,
    getPpiflowLoopEntries,
    getPpiflowSourceName,
} from './modelRecordHelpers';
import { normalizeLoopScopeLabel } from './reviewSortFilterHelpers';
import type { SelectedDesignPpiflowLoopRow } from './types';

export function buildSelectedDesignSequenceSource(
    activeJob: Job | undefined,
    selectedDesign: Design | undefined,
    selectedDesignFampnnPayload: Record<string, UntypedApiValue> | null,
) {
    const stageSequence = typeof selectedDesignFampnnPayload?.sequence === 'string' ? selectedDesignFampnnPayload.sequence.trim() : '';
    const binderSequence = [
        selectedDesign?.binder_sequence,
        selectedDesignFampnnPayload?.binder_sequence,
    ].find((value) => typeof value === 'string' && value.trim());
    const binderChainHint = [
        selectedDesign?.detected_antibody_chains,
        selectedDesignFampnnPayload?.detected_antibody_chains,
        (activeJob?.params as Record<string, unknown> | undefined)?.antibody_chains,
        (activeJob?.params as Record<string, unknown> | undefined)?.binder_chains,
    ].find((value) => typeof value === 'string' && value.trim());

    if (hasExplicitBinderTargetRoles(activeJob)) {
        if (typeof binderSequence === 'string' && binderSequence.trim()) {
            return { sequence: binderSequence.trim(), kind: 'binder' as const };
        }
        const binderFilteredStageSequence = filterStageSequenceToBinderChains(
            stageSequence,
            selectedDesignFampnnPayload?.chain_avg_psce,
            binderChainHint,
        );
        if (binderFilteredStageSequence) {
            return { sequence: binderFilteredStageSequence, kind: 'stage' as const };
        }
    }
    if (stageSequence) {
        return { sequence: stageSequence, kind: 'stage' as const };
    }
    return {
        sequence: typeof binderSequence === 'string' ? binderSequence.trim() : '',
        kind: 'binder' as const,
    };
}

export function buildSelectedDesignStageSettings(
    activeJob: Job | undefined,
    selectedDesignHasPpiflowLens: boolean,
    selectedDesignPpiflowRecord: Record<string, UntypedApiValue> | null,
    selectedDesignProvenance: Record<string, UntypedApiValue> | null,
    selectedDesignSource: OutputSourceFilter | null,
) {
    const provenanceSettings = asRecord(selectedDesignProvenance?.stage_settings)
        ?? asRecord(selectedDesignPpiflowRecord?.stage_settings);
    if (provenanceSettings) return provenanceSettings;
    const params = activeJob?.params || {};
    if (selectedDesignSource === 'fampnn') {
        return {
            fampnn_checkpoint: params.fampnn_checkpoint ?? params.fampnn_checkpoint_path,
            fampnn_temperature: params.fampnn_temperature,
            fampnn_num_steps: params.fampnn_num_steps,
            fampnn_psce_threshold: params.fampnn_psce_threshold,
            fampnn_constraint_mode: params.fampnn_constraint_mode,
            seqs_per_design: params.seqs_per_design,
        };
    }
    if (selectedDesignSource === 'caliby') {
        return {
            caliby_model_name: params.caliby_model_name,
            caliby_temperature: params.caliby_temperature,
            caliby_batch_size: params.caliby_batch_size,
            caliby_num_workers: params.caliby_num_workers,
            caliby_clean_num_workers: params.caliby_clean_num_workers,
            caliby_omit_aas: params.caliby_omit_aas,
            caliby_run_self_consistency_eval: params.caliby_run_self_consistency_eval,
            caliby_self_consistency_num_models: params.caliby_self_consistency_num_models,
            caliby_self_consistency_num_recycles: params.caliby_self_consistency_num_recycles,
            caliby_self_consistency_use_multimer: params.caliby_self_consistency_use_multimer,
            enable_caliby_filter: params.enable_caliby_filter,
            caliby_max_potts_energy: params.caliby_max_potts_energy,
            caliby_min_sc_plddt: params.caliby_min_sc_plddt,
            caliby_max_sc_rmsd: params.caliby_max_sc_rmsd,
            caliby_fixed_pos_override_seq: params.caliby_fixed_pos_override_seq,
            caliby_pos_restrict_aatype: params.caliby_pos_restrict_aatype,
            caliby_symmetry_pos: params.caliby_symmetry_pos,
            caliby_sampling_overrides_json: params.caliby_sampling_overrides_json,
            seqs_per_design: params.seqs_per_design,
        };
    }
    if (!selectedDesignHasPpiflowLens) return null;
    return {
        ppiflow_mode: params.ppiflow_mode ?? params.ppiflow_stage_mode ?? activeJob?.stage_mode,
        ppiflow_start_t: params.ppiflow_start_t,
        ppiflow_samples_per_target: params.ppiflow_samples_per_target,
        ppiflow_checkpoint: params.ppiflow_checkpoint ?? params.ppiflow_checkpoint_path,
        ppiflow_objective_mode: params.ppiflow_objective_mode,
        ppiflow_objective_threshold: params.ppiflow_objective_threshold,
        ppiflow_rotamer_enrichment_enabled: params.ppiflow_rotamer_enrichment_enabled,
        ppiflow_require_anchors: params.ppiflow_require_anchors,
        ppiflow_rotamer_shell_cutoff: params.ppiflow_rotamer_shell_cutoff,
        ppiflow_selected_loops: params.ppiflow_selected_loops,
        maturation_design_mode: params.maturation_design_mode,
        maturation_redesign_enabled: params.maturation_redesign_enabled,
        maturation_redesign_temp: params.maturation_redesign_temp,
        maturation_redesign_steps: params.maturation_redesign_steps,
        maturation_anchor_threshold: params.maturation_anchor_threshold,
        maturation_anchor_distance_cutoff: params.maturation_anchor_distance_cutoff,
        maturation_min_improvement: params.maturation_min_improvement,
        maturation_filter_percentile: params.maturation_filter_percentile,
    };
}

export function buildSelectedDesignStageSettingsRows(
    selectedDesignStageSettings: Record<string, UntypedApiValue> | null,
    selectedDesignSource: OutputSourceFilter | null,
    selectedDesignPpiflowRecord: Record<string, UntypedApiValue> | null,
    activeJobSelectedLoops: string,
) {
    const settings = selectedDesignStageSettings || {};
    const baseRows = selectedDesignSource === 'fampnn'
        ? [
            ['Checkpoint', settings.fampnn_checkpoint],
            ['Temperature', settings.fampnn_temperature],
            ['Steps', settings.fampnn_num_steps],
            ['pSCE Gate', settings.fampnn_psce_threshold],
            ['Constraint Mode', settings.fampnn_constraint_mode],
            ['Seqs/Backbone', settings.seqs_per_design],
        ]
        : selectedDesignSource === 'caliby'
            ? [
                ['Model', settings.caliby_model_name],
                ['Temperature', settings.caliby_temperature],
                ['Batch Size', settings.caliby_batch_size],
                ['Workers', settings.caliby_num_workers],
                ['Clean Workers', settings.caliby_clean_num_workers],
                ['AF2 Self-Consistency', settings.caliby_run_self_consistency_eval],
                ['SC Models', settings.caliby_self_consistency_num_models],
                ['SC Recycles', settings.caliby_self_consistency_num_recycles],
                ['SC Multimer', settings.caliby_self_consistency_use_multimer],
                ['Filter Enabled', settings.enable_caliby_filter],
                ['Max Potts Energy', settings.caliby_max_potts_energy],
                ['Min SC pLDDT', settings.caliby_min_sc_plddt],
                ['Max SC RMSD', settings.caliby_max_sc_rmsd],
                ['Omit AAs', settings.caliby_omit_aas],
                ['Override Seq', settings.caliby_fixed_pos_override_seq],
                ['Restrict AAs', settings.caliby_pos_restrict_aatype],
                ['Symmetry', settings.caliby_symmetry_pos],
                ['Seqs/Backbone', settings.seqs_per_design],
                ['Overrides', settings.caliby_sampling_overrides_json],
            ]
        : [
            ['Mode', settings.ppiflow_mode],
            ['Region', normalizeLoopScopeLabel(settings.ppiflow_selected_loops) ?? selectedDesignPpiflowRecord?.selected_loop_scope ?? activeJobSelectedLoops],
            ['Start t', settings.ppiflow_start_t],
            ['Samples/Target', settings.ppiflow_samples_per_target],
            ['Checkpoint', settings.ppiflow_checkpoint],
            ['Objective', settings.ppiflow_objective_mode],
            ['Objective ≤', settings.ppiflow_objective_threshold],
            ['Rotamer Enrichment', settings.ppiflow_rotamer_enrichment_enabled],
            ['Require Anchors', settings.ppiflow_require_anchors],
            ['Rotamer Shell', settings.ppiflow_rotamer_shell_cutoff],
            ['Design Mode', settings.maturation_design_mode],
            ['Redesign', settings.maturation_redesign_enabled],
            ['Redesign Temp', settings.maturation_redesign_temp],
            ['Redesign Steps', settings.maturation_redesign_steps],
            ['Pair Cutoff', settings.maturation_anchor_distance_cutoff],
            ['ΔIface Gate', settings.maturation_min_improvement],
            ['Percentile', settings.maturation_filter_percentile],
        ];
    return baseRows
        .filter(([, value]) => value !== undefined && value !== null && value !== '')
        .map(([label, value]) => [label, isBmsBlobRef(value) ? formatBmsBlobRefSummary(value) : Array.isArray(value) ? value.join(', ') : String(value)] as const);
}

export function buildSelectedDesignPpiflowSummaryRows(
    selectedDesign: Design | undefined,
    selectedDesignHasPpiflowLens: boolean,
    selectedDesignPpiflowRecord: Record<string, UntypedApiValue> | null,
) {
    if (!selectedDesignHasPpiflowLens || !selectedDesign) return [];
    return [
        ['Source Design', selectedDesign.source_design_name ?? selectedDesignPpiflowRecord?.source_design_name],
        ['Source PDB', selectedDesign.source_pdb_path ?? selectedDesignPpiflowRecord?.source_pdb_path],
        ['Movable Span', selectedDesignPpiflowRecord?.ppiflow_positions ?? selectedDesignPpiflowRecord?.movable_region_positions],
        ['Anchor Count', selectedDesignPpiflowRecord?.anchors?.anchor_count],
        ['Anchor Candidates', selectedDesignPpiflowRecord?.anchors?.anchor_candidate_count],
        ['Movable Anchors', selectedDesignPpiflowRecord?.anchors?.movable_anchor_candidate_count],
        ['Iface Residues', selectedDesignPpiflowRecord?.interface_score?.interface_residue_count ?? selectedDesignPpiflowRecord?.maturation_score?.interface_residue_count_matured],
        ['Enriched Complex', selectedDesignPpiflowRecord?.enriched_complex_pdb],
        ['ΔIface Selected', selectedDesign.maturation_selected_delta_interface ?? selectedDesignPpiflowRecord?.maturation_score?.selected_delta_interface_score],
        ['ΔIface Global', selectedDesign.maturation_delta_interface],
        ['Iface Selected', selectedDesign.maturation_selected_interface_score ?? selectedDesignPpiflowRecord?.maturation_score?.selected_interface_score_matured],
        ['Iface Global', selectedDesign.maturation_interface_score],
        ['Backbone RMSD Selected', selectedDesign.maturation_selected_rmsd ?? selectedDesignPpiflowRecord?.maturation_score?.selected_rmsd_backbone],
        ['Backbone RMSD Global', selectedDesign.maturation_rmsd ?? selectedDesignPpiflowRecord?.maturation_score?.rmsd_backbone],
        ['Backbone RMSD Rest', selectedDesign.maturation_nonselected_rmsd ?? selectedDesignPpiflowRecord?.maturation_score?.nonselected_rmsd_backbone],
        ['Primary Loop', selectedDesign.ppiflow_primary_loop],
        ['Primary Loop RMSD', selectedDesign.ppiflow_primary_loop_rmsd],
        ['Objective Mode', selectedDesign.ppiflow_objective_mode ?? selectedDesignPpiflowRecord?.maturation_score?.objective_mode],
        ['Objective Score', selectedDesign.ppiflow_objective_score ?? selectedDesignPpiflowRecord?.maturation_score?.objective_score],
        ['Primary Loop ΔTgt Cts', selectedDesign.ppiflow_primary_loop_target_contact_delta],
        ['Primary Loop ΔTgt Dist', selectedDesign.ppiflow_primary_loop_target_distance_delta],
        ['Primary Loop ΔEpi Cts', selectedDesign.ppiflow_primary_loop_epitope_contact_delta],
        ['Primary Loop ΔEpi Dist', selectedDesign.ppiflow_primary_loop_epitope_distance_delta],
        ['Seq Identity', selectedDesignPpiflowRecord?.maturation_score?.sequence_identity],
        ['CA Clashes', selectedDesignPpiflowRecord?.maturation_score?.clash_count_ca],
        ['Filter Pass', selectedDesign.ppiflow_filter_passed ?? selectedDesignPpiflowRecord?.maturation_filter?.passed],
        ['Filter Reason', selectedDesign.ppiflow_filter_reason ?? selectedDesignPpiflowRecord?.maturation_filter?.filter_reason],
    ]
        .filter(([, value]) => value !== undefined && value !== null && value !== '')
        .map(([label, value]) => {
            if (typeof value === 'boolean') return [label, value ? 'true' : 'false'] as const;
            if (isBmsBlobRef(value)) return [label, formatBmsBlobRefSummary(value)] as const;
            if (typeof value === 'number') return [label, Number.isInteger(value) ? String(value) : value.toFixed(2)] as const;
            return [label, String(value)] as const;
        });
}

export function buildSelectedDesignLineageRows(
    activeJob: Job | undefined,
    selectedDesign: Design | undefined,
) {
    if (!selectedDesign) return [] as readonly (readonly [string, string])[];
    const sourceStageLabel = formatStageDescriptor(selectedDesign.source_stage_family ?? activeJob?.source_stage_family, selectedDesign.source_stage_mode ?? activeJob?.source_stage_mode);
    const producedStageLabel = formatStageDescriptor(selectedDesign.stage_family, selectedDesign.stage_mode);
    const stagePathLabel = formatLineagePathSummary(
        selectedDesign.stage_family,
        selectedDesign.stage_mode,
        selectedDesign.source_stage_family ?? activeJob?.source_stage_family,
        selectedDesign.source_stage_mode ?? activeJob?.source_stage_mode,
    );
    return [
        ['Stage Path', stagePathLabel],
        ['Produced By', producedStageLabel],
        ['Source Stage', sourceStageLabel],
        ['Source Stage Job', selectedDesign.source_stage_job_id ?? activeJob?.source_stage_job_id ?? null],
        ['Selection Dataset', activeJob?.selection_dataset_name ?? null],
        ['Selection Set Size', activeJob?.source_selection_count != null ? String(activeJob.source_selection_count) : null],
        ['Selection Manifest', activeJob?.source_selection_manifest_path ?? null],
        ['Lineage Root Job', selectedDesign.lineage_root_job_id ?? activeJob?.lineage_root_job_id ?? null],
        ['Immediate Parent Design', selectedDesign.parent_design_id],
        ['Origin Design', selectedDesign.origin_design_id],
        ['Origin Backbone', selectedDesign.origin_backbone_design_id],
        ['Source Design', selectedDesign.source_design_name ?? getPpiflowSourceName(selectedDesign as UntypedApiValue)],
        ['Source PDB', selectedDesign.source_pdb_path ?? null],
    ]
        .filter(([, value]) => value !== undefined && value !== null && value !== '')
        .map(([label, value]) => [label, String(value)] as const);
}

export function buildSelectedDesignPpiflowLoopRows(
    selectedDesign: Design | undefined,
    selectedDesignSupportsPpiFlowAnalysis: boolean,
): SelectedDesignPpiflowLoopRow[] {
    if (!selectedDesignSupportsPpiFlowAnalysis || !selectedDesign) return [] as Array<{
        loopId: string;
        selected: boolean;
        objectiveScore: number | null;
        deltaInterface: number | null;
        rmsd: number | null;
        targetContactDelta: number | null;
        targetDistanceDelta: number | null;
        epitopeContactDelta: number | null;
        epitopeDistanceDelta: number | null;
    }>;
    return getPpiflowLoopEntries(selectedDesign).map(({ loopId, metrics }) => ({
        loopId,
        selected: Boolean(metrics.selected),
        objectiveScore: typeof metrics.objective_score === 'number' ? metrics.objective_score : null,
        deltaInterface: typeof metrics.delta_interface_score === 'number' ? metrics.delta_interface_score : null,
        rmsd: typeof metrics.rmsd_backbone === 'number' ? metrics.rmsd_backbone : null,
        targetContactDelta: typeof metrics.target_contact_delta === 'number' ? metrics.target_contact_delta : null,
        targetDistanceDelta: typeof metrics.target_distance_delta === 'number' ? metrics.target_distance_delta : null,
        epitopeContactDelta: typeof metrics.epitope_contact_delta === 'number' ? metrics.epitope_contact_delta : null,
        epitopeDistanceDelta: typeof metrics.epitope_distance_delta === 'number' ? metrics.epitope_distance_delta : null,
    }));
}
