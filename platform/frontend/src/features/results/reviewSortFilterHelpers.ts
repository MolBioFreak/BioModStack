import type {
    Design,
    Job,
    RfLoopMetric,
    RfLoopMetrics,
    RfScopeHeadlineMetrics,
    RfScreeningScope,
} from '../../lib/api';
import {
    inferJobOutputSource,
    inferPreferredAnalysisLens,
    type AnalysisLens,
} from '../../components/designOutputSource';
import { ANALYSIS_LENS_LABELS, ASCENDING_DEFAULT_SORT_FIELDS } from './constants';
import { getBindingMetricSummary } from './metricHelpers';
import {
    getPpiflowAnchorRecord,
    getPpiflowSampleIndex,
    getPpiflowScoreRecord,
    getPpiflowSourceName,
} from './modelRecordHelpers';
import type {
    GateBackboneSummary,
    ReviewRepresentative,
    RfReviewSet,
    SavedReviewFilterSet,
    SavedReviewFilterState,
} from './types';

export const isFiniteNumber = (value: unknown): value is number => typeof value === 'number' && Number.isFinite(value);
export const getRfReviewSetLabel = (value: RfReviewSet | null | undefined) => value === 'raw' ? 'Raw' : value === 'filtered' ? 'Screened' : 'No Set';
const isActiveAwaitingReviewJob = (job: Job | null | undefined): boolean => {
    if (!job) return false;
    if (job.status === 'completed' || job.status === 'cancelled' || job.status === 'failed') return false;
    return Boolean(job.awaiting_input) || job.status === 'awaiting_input';
};
export const isStageReviewJob = (job: Job | null | undefined): boolean =>
    isActiveAwaitingReviewJob(job)
    && ['post_rfantibody', 'post_boltzgen', 'post_ppiflow_generator', 'post_fampnn', 'post_caliby', 'post_structure_validation']
        .includes(String(job?.awaiting_stage || job?.current_stage || '').toLowerCase());
export const isPostRfantibodyStage = (job: Job | null | undefined): boolean =>
    isActiveAwaitingReviewJob(job)
    && String(job?.awaiting_stage || job?.current_stage || '').toLowerCase() === 'post_rfantibody';

export const normalizeLoopScopeLabel = (value: unknown): string | null => {
    if (Array.isArray(value)) {
        const loops = value.map((item) => String(item).trim().toUpperCase()).filter(Boolean);
        return loops.length > 0 ? loops.join(', ') : null;
    }
    if (value && typeof value === 'object') {
        const scopeRecord = value as Record<string, unknown>;
        const regionMode = String(
            scopeRecord.region_mode
            ?? scopeRecord.ppiflow_region_mode
            ?? scopeRecord.ppiflow_backbone_region_mode
            ?? scopeRecord.ppiflow_maturation_region_mode
            ?? ''
        ).trim().toLowerCase();
        const selectedLoops = scopeRecord.selected_loops ?? scopeRecord.ppiflow_selected_loops;
        const selectedLoopLabel = normalizeLoopScopeLabel(selectedLoops);
        if (regionMode === 'all_cdrs') return 'All CDRs';
        if (regionMode === 'framework_only') return 'Framework Only';
        if (regionMode === 'all_antibody') return 'Whole Antibody';
        if (regionMode === 'selected_cdrs') return selectedLoopLabel ? `Selected CDRs: ${selectedLoopLabel}` : 'Selected CDRs';
        return selectedLoopLabel;
    }
    if (typeof value === 'string') {
        const loops = value
            .split('[').join('').split(']').join('')
            .split(/[\s,;|]+/)
            .map((item) => item.trim().toUpperCase())
            .filter(Boolean);
        return loops.length > 0 ? loops.join(', ') : null;
    }
    return null;
};
export const getLineageFamily = (job: Job): string => {
    const outputSource = inferJobOutputSource(job);
    if (outputSource === 'imported') return 'imported';

    const stageFamily = String(job.stage_family || '').trim().toLowerCase();
    if (stageFamily) {
        if (stageFamily.includes('boltzgen')) return 'boltzgen';
        if (stageFamily.includes('validation') || stageFamily.includes('protenix') || stageFamily.includes('boltz2')) return 'validation';
        if (stageFamily.includes('ppiflow') || stageFamily.includes('maturation')) return 'ppiflow';
        if (stageFamily.includes('fampnn')) return 'fampnn';
        if (stageFamily.includes('caliby')) return 'caliby';
        if (stageFamily.includes('frustratometer')) return 'pytorch_frustratometer';
        if (stageFamily.includes('rfantibody')) return 'rfantibody';
    }
    const lens = inferPreferredAnalysisLens(job, []);
    return lens ?? 'child';
};

export const getAuthoritativeDesignLens = (design: Design | null | undefined): AnalysisLens | null => {
    const profileId = String(design?.analysis_contract_id || design?.review_profile_id || '').trim().toLowerCase();
    if (profileId === 'antibody_backbone_v1') return 'rfantibody';
    if (profileId === 'ppiflow_maturation_v1') return 'ppiflow';
    if (profileId === 'de_novo_generation_v1') return 'boltzgen';
    if (profileId === 'sequence_design_v1') return 'fampnn';
    if (profileId === 'protein_local_redesign_validation_v1') return 'validation';
    if (profileId === 'structure_prediction_v1') return 'validation';
    return null;
};

export const sanitizeDesignForReview = (design: Design): Design => {
    const sanitized = { ...design } as Design & Record<string, unknown>;
    const capabilities = new Set(design.viewer_capabilities ?? []);
    const clear = (prefixes: string[], names: string[] = []) => {
        Object.keys(sanitized).forEach((key) => {
            if (names.includes(key) || prefixes.some((prefix) => key.startsWith(prefix))) {
                sanitized[key] = null;
            }
        });
    };
    if (!capabilities.has('complex_interface_metrics')) {
        // Native interchain confidence (iptm*, ipsae*) has no binder/target-role
        // prerequisite and stays aligned with backend _design_to_response().
        clear(['binder_', 'epitope_', 'target_'], [
            'plddt_binder', 'plddt_target', 'pae_interaction', 'rmsd_binder', 'rmsd_target',
            'affinity_score',
            'binder_probability', 'detected_target_chain',
        ]);
    }
    if (!capabilities.has('antibody_backbone_metrics')) {
        clear(['antibody_', 'cdr_', 'rfa_'], ['detected_antibody_chains']);
    }
    if (!capabilities.has('ppiflow_maturation_metrics')) {
        clear(['maturation_', 'ppiflow_', 'rosetta_interface_']);
    }
    if (!capabilities.has('sequence_design_metrics')) {
        clear(['fampnn_'], ['mpnn_score']);
    }
    if (sanitized.provenance && typeof sanitized.provenance === 'object') {
        const provenance = { ...(sanitized.provenance as Record<string, unknown>) };
        if (!capabilities.has('ppiflow_maturation_metrics')) delete provenance.ppiflow;
        if (!capabilities.has('antibody_backbone_metrics')) delete provenance.rfantibody;
        sanitized.provenance = provenance;
    }
    return sanitized;
};

export const getLineageGroupLabel = (job: Job): string => {
    const family = getLineageFamily(job);
    if (family === 'imported') return 'Imported';
    if (family === 'validation') {
        const validator = String(job.params?.structure_validator || '').toLowerCase();
        if (validator === 'protenix') return 'Validation';
    }
    if (family === 'child') return 'Child Outputs';
    return ANALYSIS_LENS_LABELS[family as AnalysisLens] ?? 'Child Outputs';
};
export const normalizeRfScreeningScope = (value: unknown): RfScreeningScope | null =>
    value === 'whole_antibody' ? 'whole_antibody' : (value === 'cdr_loops' ? 'cdr_loops' : null);

export const coerceRfLoopMetrics = (value: unknown): RfLoopMetrics | null => {
    if (!value || typeof value !== 'object' || Array.isArray(value)) return null;
    return value as RfLoopMetrics;
};

export const getRfLoopSummary = (design: Design | ReviewRepresentative | null | undefined): Record<string, unknown> | null => {
    if (!design || !('rfa_loop_metrics' in design)) return null;
    const metrics = coerceRfLoopMetrics((design as Design).rfa_loop_metrics);
    const summary = metrics?._screening;
    return summary && typeof summary === 'object' && !Array.isArray(summary) ? summary as Record<string, unknown> : null;
};

export const getRfHeadlineMetrics = (
    design: Design | ReviewRepresentative | null | undefined,
    scope: RfScreeningScope,
): RfScopeHeadlineMetrics | null => {
    const summary = getRfLoopSummary(design);
    const headlineMetrics = summary?.headline_metrics_by_scope;
    if (!headlineMetrics || typeof headlineMetrics !== 'object' || Array.isArray(headlineMetrics)) return null;
    const scopedMetrics = (headlineMetrics as Record<string, unknown>)[scope];
    if (!scopedMetrics || typeof scopedMetrics !== 'object' || Array.isArray(scopedMetrics)) return null;
    return scopedMetrics as RfScopeHeadlineMetrics;
};

export const getRfHeadlineMetricValue = (
    design: Design | ReviewRepresentative | null | undefined,
    scope: RfScreeningScope,
    key: keyof RfScopeHeadlineMetrics,
): number | null => {
    const scopedMetrics = getRfHeadlineMetrics(design, scope);
    const scopedValue = scopedMetrics?.[key];
    if (isFiniteNumber(scopedValue)) return scopedValue;
    if (design && key in design) {
        const fallback = (design as Record<string, unknown>)[key];
        return isFiniteNumber(fallback) ? fallback : null;
    }
    return null;
};

export const getRfLoopEntries = (design: Design | null | undefined): Array<{ loopId: string; metrics: RfLoopMetric }> => {
    const metrics = coerceRfLoopMetrics(design?.rfa_loop_metrics);
    if (!metrics) return [];
    return Object.entries(metrics)
        .filter(([loopId, value]) => /^[HL][123]$/.test(loopId) && value && typeof value === 'object' && !Array.isArray(value))
        .map(([loopId, value]) => ({ loopId, metrics: value as RfLoopMetric }))
        .sort((a, b) => a.loopId.localeCompare(b.loopId));
};

export const getPreferredRfMetricScope = (
    job: Job | null | undefined,
    design: Design | null | undefined,
): RfScreeningScope => {
    const fromJob = normalizeRfScreeningScope(job?.params?.rfantibody_screen_reference_scope);
    if (fromJob) return fromJob;
    const summary = getRfLoopSummary(design);
    const fromSummary = normalizeRfScreeningScope(summary?.effective_scope ?? summary?.requested_scope);
    return fromSummary ?? 'cdr_loops';
};

export const coerceGateBackboneSummary = (value: unknown): GateBackboneSummary | null => {
    if (!value || typeof value !== 'object') return null;
    const typed = value as Record<string, unknown>;
    if (!typed.backbones || typeof typed.backbones !== 'object') return null;
    return typed as GateBackboneSummary;
};

export const getDefaultSortDirection = (field: string): 'asc' | 'desc' =>
    ASCENDING_DEFAULT_SORT_FIELDS.has(field) ? 'asc' : 'desc';

export const isTableColumnSortable = (field: string, sortable?: boolean): boolean =>
    sortable !== false && field !== 'selected';

export const getDirectNumberField = (design: Design, field: string): number | null => {
    const value = (design as unknown as Record<string, unknown>)[field];
    return typeof value === 'number' && Number.isFinite(value) ? value : null;
};

export const getDirectStringField = (design: Design, field: string): string | null => {
    const value = (design as unknown as Record<string, unknown>)[field];
    return typeof value === 'string' && value.trim().length > 0 ? value : null;
};

export const getDesignSortValue = (design: Design, field: string): string | number | boolean | null => {
    switch (field) {
        case 'plddt':
            return design.plddt_overall ?? null;
        case 'pae':
            return design.pae_overall ?? null;
        case 'confidence':
            return design.conf_score ?? null;
        case 'backbone':
            return design.backbone_id ?? null;
        case 'binding_tier':
            return getBindingMetricSummary(design).scoreValue ?? null;
        case 'maturation_delta_interface':
            return getDirectNumberField(design, field) ?? getPpiflowScoreRecord(design)?.delta_interface_score ?? null;
        case 'maturation_interface_score':
            return getDirectNumberField(design, field) ?? getPpiflowScoreRecord(design)?.interface_score_matured ?? null;
        case 'maturation_rmsd':
            return getDirectNumberField(design, field) ?? getPpiflowScoreRecord(design)?.rmsd_backbone ?? null;
        case 'maturation_selected_delta_interface':
            return getDirectNumberField(design, field) ?? getPpiflowScoreRecord(design)?.selected_delta_interface_score ?? null;
        case 'maturation_selected_interface_score':
            return getDirectNumberField(design, field) ?? getPpiflowScoreRecord(design)?.selected_interface_score_matured ?? null;
        case 'maturation_selected_rmsd':
            return getDirectNumberField(design, field) ?? getPpiflowScoreRecord(design)?.selected_rmsd_backbone ?? null;
        case 'maturation_nonselected_rmsd':
            return getDirectNumberField(design, field) ?? getPpiflowScoreRecord(design)?.nonselected_rmsd_backbone ?? null;
        case 'ppiflow_source_name':
            return getPpiflowSourceName(design) ?? null;
        case 'ppiflow_sample_index':
            return getPpiflowSampleIndex(design);
        case 'ppiflow_objective_score':
            return getDirectNumberField(design, field) ?? getPpiflowScoreRecord(design)?.objective_score ?? null;
        case 'ppiflow_primary_loop':
            return getDirectStringField(design, field) ?? getPpiflowScoreRecord(design)?.primary_loop ?? null;
        case 'ppiflow_primary_loop_rmsd':
            return getDirectNumberField(design, field) ?? getPpiflowScoreRecord(design)?.primary_loop_rmsd ?? null;
        case 'ppiflow_primary_loop_target_contact_delta':
            return getDirectNumberField(design, field) ?? getPpiflowScoreRecord(design)?.primary_loop_target_contact_delta ?? null;
        case 'ppiflow_primary_loop_target_distance_delta':
            return getDirectNumberField(design, field) ?? getPpiflowScoreRecord(design)?.primary_loop_target_distance_delta ?? null;
        case 'ppiflow_primary_loop_epitope_contact_delta':
            return getDirectNumberField(design, field) ?? getPpiflowScoreRecord(design)?.primary_loop_epitope_contact_delta ?? null;
        case 'ppiflow_primary_loop_epitope_distance_delta':
            return getDirectNumberField(design, field) ?? getPpiflowScoreRecord(design)?.primary_loop_epitope_distance_delta ?? null;
        case 'ppiflow_seq_identity': {
            const direct = (design as unknown as Record<string, unknown>).ppiflow_seq_identity;
            if (typeof direct === 'number' && Number.isFinite(direct)) return direct;
            const fallback = getPpiflowScoreRecord(design)?.sequence_identity;
            return typeof fallback === 'number' && Number.isFinite(fallback) ? fallback : null;
        }
        case 'ppiflow_anchor_count': {
            const direct = (design as unknown as Record<string, unknown>).ppiflow_anchor_count;
            if (typeof direct === 'number' && Number.isFinite(direct)) return direct;
            const fallback = getPpiflowAnchorRecord(design)?.anchor_count;
            return typeof fallback === 'number' && Number.isFinite(fallback) ? fallback : null;
        }
        case 'ppiflow_clash_count': {
            const direct = (design as unknown as Record<string, unknown>).ppiflow_clash_count;
            if (typeof direct === 'number' && Number.isFinite(direct)) return direct;
            const fallback = getPpiflowScoreRecord(design)?.clash_count_ca;
            return typeof fallback === 'number' && Number.isFinite(fallback) ? fallback : null;
        }
        default: {
            const value = (design as unknown as Record<string, unknown>)[field];
            if (typeof value === 'string' || typeof value === 'number' || typeof value === 'boolean') {
                return value;
            }
            return null;
        }
    }
};

export const compareDesignSortValues = (
    left: string | number | boolean | null,
    right: string | number | boolean | null,
    direction: 'asc' | 'desc',
): number => {
    const normalize = (value: string | number | boolean | null): string | number | null => {
        if (value == null) return null;
        if (typeof value === 'boolean') return value ? 1 : 0;
        if (typeof value === 'string') {
            const trimmed = value.trim();
            return trimmed.length > 0 ? trimmed.toLocaleLowerCase() : null;
        }
        return Number.isFinite(value) ? value : null;
    };

    const leftValue = normalize(left);
    const rightValue = normalize(right);

    if (leftValue == null && rightValue == null) return 0;
    if (leftValue == null) return 1;
    if (rightValue == null) return -1;

    let result = 0;
    if (typeof leftValue === 'string' || typeof rightValue === 'string') {
        result = String(leftValue).localeCompare(String(rightValue), undefined, { numeric: true, sensitivity: 'base' });
    } else {
        result = leftValue - rightValue;
    }

    return direction === 'asc' ? result : -result;
};

export const compareDesignsByField = (
    left: Design,
    right: Design,
    field: string,
    direction: 'asc' | 'desc',
): number => {
    const valueCompare = compareDesignSortValues(
        getDesignSortValue(left, field),
        getDesignSortValue(right, field),
        direction,
    );
    if (valueCompare !== 0) return valueCompare;

    const nameCompare = left.name.localeCompare(right.name, undefined, { numeric: true, sensitivity: 'base' });
    if (nameCompare !== 0) return nameCompare;
    return left.id.localeCompare(right.id);
};

export const coerceSavedReviewFilterSets = (value: unknown): SavedReviewFilterSet[] => {
    if (!Array.isArray(value)) return [];
    return value
        .map((entry): SavedReviewFilterSet | null => {
            if (!entry || typeof entry !== 'object') return null;
            const typed = entry as Record<string, unknown>;
            const filterState = typed.filter_state && typeof typed.filter_state === 'object'
                ? typed.filter_state as SavedReviewFilterState
                : {};
            const designIds = Array.isArray(typed.design_ids)
                ? typed.design_ids.filter((value): value is string => typeof value === 'string' && value.trim().length > 0)
                : [];
            const id = String(typed.id || '').trim();
            const name = String(typed.name || '').trim();
            if (!id || !name) return null;
            return {
                id,
                name,
                created_at: String(typed.created_at || ''),
                visible_count: typeof typed.visible_count === 'number' ? typed.visible_count : (designIds.length > 0 ? designIds.length : null),
                source_total_count: typeof typed.source_total_count === 'number' ? typed.source_total_count : (designIds.length > 0 ? designIds.length : null),
                design_ids: designIds,
                filter_state: filterState,
            } satisfies SavedReviewFilterSet;
        })
        .filter((entry): entry is SavedReviewFilterSet => entry != null);
};

export const normalizeSavedReviewFilterState = (state: SavedReviewFilterState): SavedReviewFilterState => ({
    native: state.native ?? null,
    rf_review_set: state.rf_review_set === 'raw' ? 'raw' : state.rf_review_set === 'filtered' ? 'filtered' : undefined,
    output_source_filter: state.output_source_filter === 'rfantibody'
        || state.output_source_filter === 'boltzgen'
        || state.output_source_filter === 'fampnn'
        || state.output_source_filter === 'caliby'
        || state.output_source_filter === 'ppiflow'
        || state.output_source_filter === 'validation'
        || state.output_source_filter === 'all'
        ? state.output_source_filter
        : 'all',
    sort_field: typeof state.sort_field === 'string' && state.sort_field.trim() ? state.sort_field : 'name',
    sort_dir: state.sort_dir === 'desc' ? 'desc' : 'asc',
    filter_text: typeof state.filter_text === 'string' ? state.filter_text : '',
    selected_backbone_id: typeof state.selected_backbone_id === 'number' && Number.isFinite(state.selected_backbone_id)
        ? state.selected_backbone_id
        : null,
    plddt_min: typeof state.plddt_min === 'number' ? state.plddt_min : 0,
    iptm_min: typeof state.iptm_min === 'number' ? state.iptm_min : 0,
    ipsae_min: typeof state.ipsae_min === 'number' ? state.ipsae_min : 0,
    contacts_min: typeof state.contacts_min === 'number' ? state.contacts_min : 0,
    target_contacts_min: typeof state.target_contacts_min === 'number' ? state.target_contacts_min : 0,
    binder_size_min: typeof state.binder_size_min === 'string' ? state.binder_size_min : '',
    binder_size_max: typeof state.binder_size_max === 'string' ? state.binder_size_max : '',
    cdr_h1_min: typeof state.cdr_h1_min === 'string' ? state.cdr_h1_min : '',
    cdr_h1_max: typeof state.cdr_h1_max === 'string' ? state.cdr_h1_max : '',
    cdr_h2_min: typeof state.cdr_h2_min === 'string' ? state.cdr_h2_min : '',
    cdr_h2_max: typeof state.cdr_h2_max === 'string' ? state.cdr_h2_max : '',
    cdr_h3_min: typeof state.cdr_h3_min === 'string' ? state.cdr_h3_min : '',
    cdr_h3_max: typeof state.cdr_h3_max === 'string' ? state.cdr_h3_max : '',
    rog_min: typeof state.rog_min === 'string' ? state.rog_min : '',
    rog_max: typeof state.rog_max === 'string' ? state.rog_max : '',
    rfd_rog_min: typeof state.rfd_rog_min === 'string' ? state.rfd_rog_min : '',
    rfd_rog_max: typeof state.rfd_rog_max === 'string' ? state.rfd_rog_max : '',
    epitope_max_dist: typeof state.epitope_max_dist === 'string' ? state.epitope_max_dist : '',
    target_max_dist: typeof state.target_max_dist === 'string' ? state.target_max_dist : '',
});

export const savedReviewStatesEqual = (a: SavedReviewFilterState, b: SavedReviewFilterState): boolean =>
    JSON.stringify(normalizeSavedReviewFilterState(a)) === JSON.stringify(normalizeSavedReviewFilterState(b));
