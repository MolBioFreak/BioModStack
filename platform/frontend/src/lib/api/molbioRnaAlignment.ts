import { api } from './http';

export interface RnaStructureSettings {
    temperature_c: number;
    no_lonely_pairs: boolean;
    dangles: number;
    circular?: boolean | null;
    max_bp_span?: number | null;
    gamma: number;
    probability_cutoff: number;
    max_pairs: number;
    shape_method?: string | null;
    shape_slope?: number;
    shape_intercept?: number;
    shape_reactivities?: Array<number | null> | null;
    hard_constraints?: string | null;
}

export interface RnaStructurePrediction {
    dot_bracket: string;
    energy_kcal_mol?: number | null;
    score?: number | null;
    distance?: number | null;
    paired_count: number;
}

export interface RnaPartitionSummary {
    dot_bracket: string;
    ensemble_free_energy_kcal_mol: number;
    mean_bp_distance: number;
    probability_cutoff: number;
    pair_count: number;
    truncated: boolean;
}

export interface RnaPairProbability {
    i: number;
    j: number;
    probability: number;
}

export interface RnaBaseProbability {
    index: number;
    base: string;
    paired_probability: number;
    unpaired_probability: number;
    positional_entropy?: number | null;
}

export interface RnaStructureResult {
    source_sequence_id?: string | null;
    name?: string | null;
    sequence: string;
    length: number;
    circular: boolean;
    settings: RnaStructureSettings;
    mfe: RnaStructurePrediction;
    centroid?: RnaStructurePrediction | null;
    mea?: RnaStructurePrediction | null;
    partition?: RnaPartitionSummary | null;
    pair_probabilities: RnaPairProbability[];
    bases: RnaBaseProbability[];
    warnings: string[];
}

export interface RnaStructureOptionsResponse {
    defaults: RnaStructureSettings;
    limits: {
        max_global_fold_length: number;
        max_partition_length: number;
        max_bounded_fold_length: number;
        max_bp_span: number;
    };
    shape_methods: string[];
}

export interface RnaStructureRequest {
    sequence_id?: string;
    name?: string;
    sequence?: string;
    is_circular?: boolean;
    settings?: Partial<RnaStructureSettings>;
}

export interface SequenceAlignmentSettings {
    mode: 'global' | 'local' | 'placement' | 'fragment';
    strand?: 'auto' | 'forward' | 'reverse';
    reference_is_circular?: boolean;
    match_score: number;
    mismatch_score: number;
    gap_open_score: number;
    gap_extend_score: number;
}

export interface SequenceAlignmentVariant {
    type: 'substitution' | 'insertion' | 'deletion' | string;
    start: number;
    end: number;
    reference_wraps_origin?: boolean;
    query_start: number;
    query_end: number;
    reference: string;
    query: string;
    label: string;
    length: number;
}

export interface SequenceAlignmentResult {
    reference_name?: string | null;
    query_name?: string | null;
    reference_sequence: string;
    query_sequence: string;
    reference_aligned: string;
    query_aligned: string;
    midline: string;
    score: number;
    mode: 'global' | 'local' | 'placement' | 'fragment' | string;
    strand?: 'forward' | 'reverse' | string;
    reference_start: number;
    reference_end: number;
    reference_wraps_origin?: boolean;
    query_start: number;
    query_end: number;
    query_coordinate_system?: 'input' | 'reverse_complement';
    query_input_start?: number;
    query_input_end?: number;
    query_soft_clip_left?: number;
    query_soft_clip_right?: number;
    reference_flank_left?: number;
    reference_flank_right?: number;
    alignment_length: number;
    matches: number;
    mismatches: number;
    gap_columns: number;
    aligned_columns?: number;
    reference_aligned_bases?: number;
    query_aligned_bases?: number;
    identity_pct?: number;
    ungapped_identity: number;
    reference_coverage: number;
    query_coverage: number;
    variants: SequenceAlignmentVariant[];
}

export const fetchRnaStructureOptions = () =>
    api.get<RnaStructureOptionsResponse>('/api/molbio/rna-structure/options');

export const foldRnaStructure = (data: RnaStructureRequest & { include_partition?: boolean }) =>
    api.post<RnaStructureResult>('/api/molbio/rna-structure/fold', data);

export const partitionRnaStructure = (data: RnaStructureRequest) =>
    api.post<RnaStructureResult>('/api/molbio/rna-structure/partition', data);

export const alignMolBioSequences = (data: {
    reference_name?: string;
    reference_sequence: string;
    query_name?: string;
    query_sequence: string;
    settings?: Partial<SequenceAlignmentSettings>;
}) => api.post<SequenceAlignmentResult>('/api/molbio/alignment', data);
