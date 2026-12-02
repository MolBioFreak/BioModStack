import type {
    Design,
    DesignFilters,
    PersistedAnalysisRun,
    SavedReviewFilterSet as ApiSavedReviewFilterSet,
} from '../../lib/api';
import type { NativeResults, NativeScalarQuery } from '../../lib/scientificAnalytics';
import type {
    AnalysisLens,
    OutputSourceFilter,
} from '../../components/designOutputSource';
import type { REVIEW_TAB_DEFINITIONS } from './constants';

export type TabId = typeof REVIEW_TAB_DEFINITIONS[number]['id'];

export type BindingMetricKey = 'ipsae' | 'iptm';

export type BindingMetricSummary = {
    key: BindingMetricKey;
    label: 'ipSAE' | 'iPTM';
    rawValue: number | null;
    scoreValue: number | null;
    contactBonus: number;
};

export type BindingTierInfo = {
    tier: string;
    color: string;
    bgColor: string;
    label: string;
    metric: BindingMetricSummary;
};

export type OutputSourceAnalysisLens = Extract<AnalysisLens, OutputSourceFilter>;

export type StageSequenceEntry = {
    chain: string;
    sequence: string;
    length: number;
    psce: number | null;
};

export type AntibodyLoopRow = {
    chain: 'H' | 'L';
    region: 'H1' | 'H2' | 'H3' | 'L1' | 'L2' | 'L3';
    sequence: string | null;
    length: number | null;
};

export type GateBackboneSummary = {
    mode?: string | null;
    total?: number | null;
    assigned_total?: number | null;
    unassigned_total?: number | null;
    backbones?: Record<string, {
        count?: number | null;
        representative_file?: string | null;
        preview?: string[] | null;
        sample_names?: string[] | null;
    }> | null;
};

export type ReviewRepresentative = {
    name?: string | null;
    plddt_overall?: number | null;
    epitope_contact_count?: number | null;
    epitope_min_distance?: number | null;
    target_contact_count?: number | null;
    target_min_distance?: number | null;
    rfa_hotspot_covered_count?: number | null;
};

export type RfReviewSet = 'filtered' | 'raw';
export type ReviewSourceSelectorValue = '' | 'live:filtered' | 'live:raw' | `saved:${string}`;
export type SavedReviewFilterState = {
    native?: NativeScalarQuery | null;
    native_snapshot?: Pick<NativeResults, 'count_exact' | 'unread_ids' | 'unresolved_ids' | 'read_identity' | 'population_count' | 'evaluated_count' | 'matching_count' | 'scope'> & {partial: boolean; transport_error?: string; retry_filters: DesignFilters};
    rf_review_set?: RfReviewSet | null;
    output_source_filter?: OutputSourceFilter;
    sort_field?: string;
    sort_dir?: 'asc' | 'desc';
    filter_text?: string;
    selected_backbone_id?: number | null;
    plddt_min?: number;
    iptm_min?: number;
    ipsae_min?: number;
    contacts_min?: number;
    target_contacts_min?: number;
    binder_size_min?: string;
    binder_size_max?: string;
    cdr_h1_min?: string;
    cdr_h1_max?: string;
    cdr_h2_min?: string;
    cdr_h2_max?: string;
    cdr_h3_min?: string;
    cdr_h3_max?: string;
    rog_min?: string;
    rog_max?: string;
    rfd_rog_min?: string;
    rfd_rog_max?: string;
    epitope_max_dist?: string;
    target_max_dist?: string;
};

export type SavedReviewFilterSet = Omit<ApiSavedReviewFilterSet, 'filter_state'> & {
    design_ids?: string[];
    filter_state: SavedReviewFilterState;
};

export type FilterDraftState = {
    sortField: string;
    sortDir: 'asc' | 'desc';
    plddtMin: number;
    iptmMin: number;
    ipsaeMin: number;
    contactsMin: number;
    targetContactsMin: number;
    binderSizeMin: string;
    binderSizeMax: string;
    cdrH1Min: string;
    cdrH1Max: string;
    cdrH2Min: string;
    cdrH2Max: string;
    cdrH3Min: string;
    cdrH3Max: string;
    rogMin: string;
    rogMax: string;
    rfdRogMin: string;
    rfdRogMax: string;
    epitopeMaxDist: string;
    targetMaxDist: string;
};

export type BoltzgenClusterMode = 'exact_sequence' | 'identity_95' | 'identity_90' | 'cdr_h3_exact';

export type BoltzgenCluster = {
    key: string;
    representative: Design;
    members: Design[];
    sequence: string | null;
    cdrH3: string | null;
};

export type BoltzgenClusterSummary = {
    clusters: BoltzgenCluster[];
    totalCount: number;
    uniqueCount: number;
    duplicateCount: number;
    largestClusterSize: number;
    uniqueSequenceCount: number;
    uniqueCdrH3Count: number;
    medianConfidence: number | null;
    medianAffinity: number | null;
    medianBinderProbability: number | null;
    medianBinderLength: number | null;
};

export type JobSelectorOption = {
    key: string;
    value: string;
    group: 'jobs' | 'lineage';
    groupKey?: string;
    title: string;
    detail: string;
    searchText: string;
    createdAt: number;
};

export type JobSelectorGroup = {
    key: string;
    label: string;
    options: JobSelectorOption[];
};

export type ReviewBackboneRow = {
    id: number;
    count: number;
    avgPlddt: number | null;
    avgIptm: number | null;
    avgH3: number | null;
    avgTargetContacts: number | null;
    minTargetContacts: number | null;
    maxTargetContacts: number | null;
    avgEpitopeContacts: number | null;
    minEpitopeContacts: number | null;
    maxEpitopeContacts: number | null;
    avgEpitopeDistance: number | null;
    minEpitopeDistance: number | null;
    maxEpitopeDistance: number | null;
    representative: UntypedApiValue;
    candidateCount: number | null;
    rawCount: number | null;
    filteredCount: number | null;
    previewName: string | null;
};

export type SelectedDesignMetricCard = {
    label: string;
    value: string | number;
    tone: string;
};

export type SelectedDesignPpiflowLoopRow = {
    loopId: string;
    selected: boolean;
    objectiveScore: number | null;
    deltaInterface: number | null;
    rmsd: number | null;
    targetContactDelta: number | null;
    targetDistanceDelta: number | null;
    epitopeContactDelta: number | null;
    epitopeDistanceDelta: number | null;
};

export type OverviewAnalysisItem = {
    key: string;
    supported: boolean;
    label: string;
    scope: string;
    status: PersistedAnalysisRun['status'] | 'missing';
    busy: boolean;
    error: string;
    unavailableReason: string;
    summary: string | null;
    run: () => Promise<unknown>;
};
