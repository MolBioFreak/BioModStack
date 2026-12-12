import { api } from './http';

export interface PrimerDesignSearchProfile {
    version: 'flanking_exact_v1'; candidates_per_strand: 48; target_overlap_bases: 4;
    origin_wrapping_candidates: boolean; product_size_includes_tails: true; overlapping_footprints: false; substrate: 'dna_template'; qc: PrimerQcProfile;
}

export interface PrimerDesignRequest {
    schema_version?: 'primer-design-v1';
    search_profile?: PrimerDesignSearchProfile;
    sequence_id?: string;
    name?: string;
    sequence?: string;
    sequence_type?: 'dna' | 'rna';
    is_circular?: boolean;
    target_start: number;
    target_end?: number;
    primer_min_length?: number;
    primer_max_length?: number;
    product_min_length?: number;
    product_max_length?: number;
    flank_search_span?: number;
    gc_min_percent?: number;
    gc_max_percent?: number;
    tm_target_c?: number;
    tm_max_delta_c?: number;
    gc_clamp_min?: number;
    max_poly_x?: number;
    max_pairs?: number;
    overhang_forward?: string;
    overhang_reverse?: string;
    tm_settings?: PrimerTmSettings;
}

export interface PrimerDesignCandidate {
    sequence: string;
    anneal_sequence: string;
    start: number;
    end: number;
    strand: 1 | -1;
    length: number;
    anneal_length: number;
    overhang_length: number;
    tm: number;
    gc_percent: number;
    gc_clamp: number;
    max_homopolymer: number;
    max_self_complement: number;
    three_prime_self_complement: number;
    max_hairpin_stem: number;
    hairpin_loop_size?: number | null;
    binding_site_count?: number | null;
    off_target_site_count?: number | null;
    warnings: string[];
}

export interface PrimerDesignPair {
    rank: number;
    penalty: number;
    tm_delta: number;
    product_start: number;
    product_end: number;
    product_length: number;
    heterodimer_complement: number;
    three_prime_heterodimer: number;
    warnings: string[];
    forward: PrimerDesignCandidate;
    reverse: PrimerDesignCandidate;
}

export interface PrimerDesignResponse {
    schema_version?: 'primer-design-result-v1';
    effective_request?: PrimerDesignRequest;
    search_profile?: PrimerDesignSearchProfile;
    sequence_name?: string | null;
    sequence_type: 'dna' | 'rna';
    target_start: number;
    target_end: number;
    target_length: number;
    pair_count: number;
    pairs: PrimerDesignPair[];
    warnings: string[];
}

export interface PrimerQcBindingPosition {
    start: number;
    end: number;
    strand: number;
    anneal_length: number;
    overhang_length: number;
    reverse_primer_binding: boolean;
}

export interface PrimerQcMetrics {
    sequence: string;
    sequence_type: 'dna' | 'rna' | string;
    length: number;
    gc_percent: number;
    max_self_complement: number | null;
    three_prime_self_complement: number | null;
    max_hairpin_stem: number | null;
    hairpin_loop_size?: number | null;
    binding_site_count?: number | null;
    off_target_site_count?: number | null;
    binding_positions: PrimerQcBindingPosition[];
    warnings: string[];
}

export interface PrimerQcEntry {
    id?: string | null;
    name?: string | null;
    qc: PrimerQcMetrics;
}

export interface PrimerPairQcEntry {
    left_id?: string | null;
    left_name?: string | null;
    right_id?: string | null;
    right_name?: string | null;
    heterodimer_complement: number | null;
    three_prime_heterodimer: number | null;
    warnings: string[];
}

export interface PrimerQcProfile {
    version: 'exact_match_v1';
    binding_core_bases: number;
    shorter_primer_uses_whole_sequence: boolean;
    hairpin_min_stem: number;
    hairpin_min_loop: number;
    hairpin_max_loop: number;
    moderate_complement_bases: number;
    strong_complement_bases: number;
    three_prime_warning_bases: number;
    hairpin_warning_stem_bases: number;
    three_prime_requires_both_ends: boolean;
    template_scope: 'provided_template_only';
}

export interface PrimerQcResponse {
    schema_version?: 'primer-qc-result-v1';
    effective_request?: PrimerQcRequest;
    profile?: PrimerQcProfile;
    primers: PrimerQcEntry[];
    pairwise: PrimerPairQcEntry[];
}

export interface PrimerTmSettings {
    schema_version?: 'primer-tm-settings-v1';
    algorithm: string;
    salt_correction: string;
    primer_concentration_nM: number;
    template_concentration_nM: number;
    na_mM: number;
    k_mM: number;
    tris_mM: number;
    mg_mM: number;
    dntps_mM: number;
    dmso_percent: number;
    formamide_percent: number;
    self_complementary: boolean;
}

export interface PrimerTmOption {
    id: string;
    label: string;
    description: string;
    sequence_types: Array<'dna' | 'rna'>;
    polymer_pairing?: string | null;
    salt_corrections?: string[];
    applicability?: string;
}

export interface PrimerTmSaltCorrectionOption {
    id: string;
    label: string;
    description: string;
}

export interface PrimerTmOptionsResponse {
    schema_version?: 'primer-options-v1';
    qc_profile?: PrimerQcProfile;
    design_profile?: PrimerDesignSearchProfile;
    algorithms: PrimerTmOption[];
    salt_corrections: PrimerTmSaltCorrectionOption[];
    defaults: {
        dna: PrimerTmSettings;
        rna: PrimerTmSettings;
    };
}

export interface PrimerTmInput {
    schema_version?: 'primer-tm-input-v1';
    id?: string;
    name?: string;
    sequence: string;
    sequence_type?: 'dna' | 'rna';
    complement_sequence?: string;
    shift?: number;
}

export interface PrimerTmResult {
    schema_version?: 'primer-tm-result-v1';
    effective_input?: PrimerTmInput | null;
    effective_settings?: PrimerTmSettings | null;
    id?: string | null;
    name?: string | null;
    sequence: string;
    sequence_type: 'dna' | 'rna';
    length: number;
    gc_percent: number;
    tm: number | null;
    algorithm: string;
    algorithm_label: string;
    salt_correction: string;
    salt_correction_label: string;
    polymer_pairing: string;
    warnings: string[];
}

export interface Primer {
    id: string;
    name: string;
    sequence: string;
    sequence_type: 'dna' | 'rna';
    length: number;
    tm: number | null;
    gc_percent: number | null;
    tm_algorithm: string | null;
    tm_salt_correction: string | null;
    tm_settings: PrimerTmSettings | null;
    primer_type: string;
    description: string | null;
    target_sequence_id: string | null;
    binding_start: number | null;
    binding_end: number | null;
    binding_strand: number;
    tags: string[] | null;
    is_favorite: boolean;
    created_at: string;
    updated_at: string | null;
}

export interface PrimerCreate {
    name: string;
    sequence: string;
    sequence_type?: 'dna' | 'rna';
    primer_type?: string;
    description?: string;
    target_sequence_id?: string;
    binding_start?: number;
    binding_end?: number;
    binding_strand?: number;
    tags?: string[];
    tm_settings?: PrimerTmSettings;
}

export interface PrimerUpdate {
    name?: string;
    sequence?: string;
    sequence_type?: 'dna' | 'rna';
    primer_type?: string;
    description?: string;
    target_sequence_id?: string;
    binding_start?: number;
    binding_end?: number;
    binding_strand?: number;
    tags?: string[];
    is_favorite?: boolean;
    tm_settings?: PrimerTmSettings;
}

export const fetchPrimerTmOptions = (signal?: AbortSignal) =>
    api.get<PrimerTmOptionsResponse>('/api/molbio/primer-tm/options', { signal });

export const calculatePrimerTm = (data: {
    schema_version?: 'primer-tm-batch-v1';
    primers: PrimerTmInput[];
    settings?: PrimerTmSettings;
}, signal?: AbortSignal) => api.post<PrimerTmResult[]>('/api/molbio/primer-tm/calculate', { schema_version: 'primer-tm-batch-v1', ...data, primers: data.primers.map(primer => ({ schema_version: 'primer-tm-input-v1', ...primer })), settings: data.settings ? { schema_version: 'primer-tm-settings-v1', ...data.settings } : undefined }, { signal });

export interface PrimerQcRequest {
    schema_version?: 'primer-qc-v1';
    profile?: PrimerQcProfile;
    primers: Array<{
        id?: string;
        name?: string;
        sequence: string;
        sequence_type?: 'dna' | 'rna';
        intended_binding_start?: number;
        intended_binding_end?: number;
        intended_binding_strand?: number;
    }>;
    template_sequence?: string;
    template_sequence_type?: 'dna' | 'rna';
    template_is_circular?: boolean;
    include_pairwise?: boolean;
}

export type PrimerThermoSeverity = 'none' | 'yellow' | 'orange';

export interface PrimerThermoRequest {
    schema_version?: 'primer-thermo-v1';
    primers: Array<{ id?: string; name?: string; sequence: string }>;
    pairs?: Array<{ left: number; right: number }>;
    settings?: {
        temperature_c?: number;
        na_mM?: number;
        k_mM?: number;
        tris_mM?: number;
        mg_mM?: number;
        dntps_mM?: number;
    };
}

export interface PrimerThermoStructure {
    dg_kcal_mol: number;
    severity: PrimerThermoSeverity;
    structure: string;
    three_prime_paired: boolean;
}

export interface PrimerThermoEntry {
    id?: string | null;
    name?: string | null;
    sequence: string;
    hairpin: PrimerThermoStructure | null;
    self_dimer: PrimerThermoStructure | null;
    warnings: string[];
}

export interface PrimerThermoPairResult extends PrimerThermoStructure {
    left: number;
    right: number;
    left_name?: string | null;
    right_name?: string | null;
}

export interface PrimerThermoResponse {
    schema_version?: 'primer-thermo-result-v1';
    engine: string;
    engine_version: string;
    credit: string;
    citations: string[];
    caveats: string[];
    thresholds_kcal_mol: { yellow_at_or_below: number; orange_at_or_below: number };
    temperature_c: number;
    monovalent_equivalent_mM: number;
    salt_note?: string | null;
    primers: PrimerThermoEntry[];
    pairs: PrimerThermoPairResult[];
}

export const calculatePrimerThermo = (data: PrimerThermoRequest, signal?: AbortSignal) =>
    api.post<PrimerThermoResponse>('/api/molbio/primer-thermo', { schema_version: 'primer-thermo-v1', ...data }, { signal });

export const calculatePrimerQc = (data: PrimerQcRequest, signal?: AbortSignal) => api.post<PrimerQcResponse>('/api/molbio/primer-qc', { schema_version: 'primer-qc-v1', ...data }, { signal });

export const designPrimers = (data: PrimerDesignRequest, signal?: AbortSignal) =>
    api.post<PrimerDesignResponse>('/api/molbio/primer-design', { schema_version: 'primer-design-v1', ...data }, { signal });

export const fetchPrimers = (params?: {
    search?: string;
    primer_type?: string;
    favorites_only?: boolean;
    target_sequence_id?: string;
    limit?: number;
    offset?: number;
}, signal?: AbortSignal) => api.get<Primer[]>('/api/molbio/primers', { params, signal });

export const fetchPrimer = (id: string) =>
    api.get<Primer>(`/api/molbio/primers/${id}`);

export const createPrimer = (data: PrimerCreate) =>
    api.post<Primer>('/api/molbio/primers', data);

export const updatePrimer = (id: string, data: PrimerUpdate) =>
    api.patch<Primer>(`/api/molbio/primers/${id}`, data);

export const deletePrimer = (id: string) =>
    api.delete(`/api/molbio/primers/${id}`);

export const togglePrimerFavorite = (id: string) =>
    api.post<Primer>(`/api/molbio/primers/${id}/toggle-favorite`);
