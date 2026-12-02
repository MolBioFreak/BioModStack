import { api } from './http';
import type { SequenceFeature } from './molbio';
import type { GibsonJunctionDistribution, LigationAssemblyRequest, SavedGibsonDesignRequest } from './molbioAssembly';
import type { PrimerDesignCandidate } from './molbioPrimers';

export interface SuggestGibsonSource {
    id: string; name: string; sequence: string; circular: boolean;
    source_sequence_id?: string; source_revision?: number; features?: SequenceFeature[] | null;
}

export interface SuggestGibsonRequest {
    target: { name: string; sequence: string; circular: boolean; features?: SequenceFeature[] | null };
    sources: SuggestGibsonSource[];
    min_match: number; overlap?: number | null; target_tm: number; min_anneal: number;
    allow_synthesis: boolean; limit: number;
    fixed_boundaries?: number[]; protected_feature_ids?: string[]; max_pcr_length?: number;
    fragment_count?: number | null; max_synthesis_length?: number | null;
}

export interface SuggestGibsonJunction {
    left_id: string; right_id: string; overlap_length: number; overlap_sequence?: string;
    overlap_tm?: number | null; overlap_tm_2_4?: number | null; overlap_gc?: number | null;
    distribution?: GibsonJunctionDistribution | 'homology' | null; notes?: string[];
}

export interface SuggestGibsonFragment {
    id: string; name: string; preparation: 'pcr' | 'synthesis' | 'existing'; orientation: 'forward' | 'reverse';
    source: { id: string; start: number; end: number; strand: 1 | -1; wraps_origin: boolean } | null;
    sequence: string | null;
}

export interface SuggestGibsonProposal {
    rank: number; summary: string;
    counts: { pcr: number; synthesis: number; existing: number };
    fragments: SuggestGibsonFragment[];
    design_request: SavedGibsonDesignRequest;
    junctions?: SuggestGibsonJunction[];
    features: { kept: string[]; removed: string[]; clipped: string[] };
    notes: string[];
}

export interface SuggestGibsonResponse { proposals: SuggestGibsonProposal[]; diagnostics: string[] }

export const suggestGibsonPlan = (data: SuggestGibsonRequest, signal?: AbortSignal) =>
    api.post<SuggestGibsonResponse>('/api/molbio/assembly/gibson/suggest', data, { signal });

export type SuggestGoldenGateSource = { id: string; source:
    | { kind: 'inline'; sequence: string; topology: 'linear' | 'circular'; features: unknown[] }
    | { kind: 'molecular_revision'; revision_id: string } };

export interface SuggestGoldenGateRequest {
    target?: SuggestGoldenGateSource;
    enzymes: string[];
    fragment_count?: number | null;
    target_fragment_length?: number | null;
    min_fragment_length?: number;
    max_fragment_length?: number | null;
    avoid_repeats?: boolean;
    max_homopolymer_run?: number | null;
    homopolymer_junction_buffer?: number;
    fixed_boundaries: number[];
    preparation_kind: 'synthesis' | 'pcr';
    terminal_right_fusion?: string | null;
    proposals: number;
    // Assemble-from-fragments mode (additive)
    parts?: GoldenGatePartSpec[];
    order?: 'given' | 'auto';
    vector?: SuggestGoldenGateSource | null;
    circular?: boolean;
}

export interface GoldenGatePartSpec {
    source: SuggestGoldenGateSource;
    name?: string | null;
    region?: { start: number; end: number } | null;
    orientation?: 'forward' | 'reverse';
    left_overhang?: string | null;
    right_overhang?: string | null;
    kind?: 'auto' | 'bare' | 'prepared';
    retained_fragment_index?: number | null;
}

export interface GoldenGatePartReport {
    index: number; name: string; length: number; topology: string; enzyme_id: string; enzyme_name: string;
    requested_kind: string; kind: 'bare' | 'prepared' | 'ambiguous' | 'invalid';
    site_count: number; site_positions: number[];
    left_overhang?: string | null; right_overhang?: string | null; retained_fragment_index?: number | null; payload_length?: number | null;
    candidates: Array<{ fragment_index: number; length: number; left_overhang: string; right_overhang: string }>;
    message: string;
}

export interface GoldenGateOrderSummary {
    bare_parts: number; prepared_parts: number; order_lengths: number[]; order_total_bp: number; method: 'synthesis' | 'pcr';
}

export interface GoldenGatePreparedRow {
    part_id: string; name: string; preparation: 'pcr' | 'synthesis' | 'donor'; part_kind: 'bare' | 'prepared';
    input_index?: number | null; order_sequence: string | null; tailed_length: number | null; payload_length: number | null;
    primers: string[]; digested_sequence: string | null; left_overhang: string | null; right_overhang: string | null;
}

export interface GoldenGateJunctionSlot { index: number; overhang: string; origin: 'user' | 'prepared' | 'vector' | 'optimizer'; between: unknown[] }

export interface SuggestGoldenGateProposal {
    rank: number; enzyme_id: string; enzyme_name: string; empirical: string; ranking_mode: string;
    internal_sites: number; junction_mode: string; junctions: string[]; cuts: number[]; fragment_lengths: number[];
    f_set: number | null;
    split_request: Record<string, unknown>;
    candidate?: { design?: { materials: Array<{ id: string; stage: 'source' | 'prepared' | 'digest'; sequence: string }> }; fidelity?: { per_junction?: Array<{ representative: string; probability: number | null }> } };
    pcr_products: Array<{ part_id: string; tailed_length: number; payload_length: number }>;
    donor_retained_fragment_index: number | null;
    notes?: string[];
    assemble_request?: Record<string, unknown> | null;
    junction_slots?: GoldenGateJunctionSlot[];
    prepared_fragments?: GoldenGatePreparedRow[];
    final_sequence?: string | null;
    part_order?: number[];
    order_summary?: GoldenGateOrderSummary | null;
}

export interface SuggestGoldenGateResponse {
    proposals: SuggestGoldenGateProposal[];
    part_reports?: GoldenGatePartReport[];
    enzymes: Array<{ enzyme_id: string; name: string; empirical: string; status: string; internal_sites?: number | null }>;
    diagnostics: string[];
}

export const suggestGoldenGatePlan = (data: SuggestGoldenGateRequest, signal?: AbortSignal) =>
    api.post<SuggestGoldenGateResponse>('/api/molbio/assembly/golden-gate/suggest', data, { signal });

export interface SuggestRestrictionRequest {
    backbone_sequence?: string | null; backbone_revision_id?: string | null; backbone_features?: SequenceFeature[];
    backbone_source_document_id?: string | null; insert_source_document_id?: string | null;
    backbone_topology?: 'circular' | 'linear';
    insert_sequence?: string | null; insert_revision_id?: string | null; insert_features?: SequenceFeature[];
    insert_topology?: 'circular' | 'linear';
    backbone_region_start?: number | null; backbone_region_end?: number | null;
    insert_start?: number | null; insert_end?: number | null;
    vector_five_prime_phosphate?: 'unknown' | 'phosphorylated' | 'unphosphorylated';
    enzymes?: string[]; limit?: number;
}

export interface RestrictionCloningSelection {
    kind: 'existing_flank_sites' | 'primer_tail'; vector_enzymes: string[]; insert_enzymes: string[];
    vector_fragment_index: number; insert_fragment_index: number; insert_orientation: 'forward' | 'reverse';
    primers: PrimerDesignCandidate[]; primer_notes: string[];
    parent_revisions: Partial<Record<'backbone' | 'insert', string>>;
}

export interface SuggestRestrictionProposal {
    kind: 'existing_flank_sites' | 'primer_tail';
    vector_enzymes: string[]; insert_enzymes: string[];
    directional: boolean; insert_orientation: 'forward' | 'reverse' | 'either';
    vector_ends_match_each_other: boolean; vector_self_ligation: string; vector_end_seal: string;
    vector_length: number; insert_payload_length: number; insert_contributed_length: number; product_length: number; product_sequence: string;
    vector_source_segments: Array<[number, number]>; insert_source_segments: Array<[number, number]>;
    assembly_request: LigationAssemblyRequest; selection: RestrictionCloningSelection;
    prepared_insert_sequence?: string | null;
    junction_sites: Array<{ between: string; regenerated: string[]; destroyed: string[]; note: string }>;
    primer_tails: null | { forward_primer_5prime_tail: string; reverse_primer_5prime_tail: string; note: string };
}

export interface SuggestRestrictionResponse {
    proposals: SuggestRestrictionProposal[]; no_suitable_pair: boolean;
    alternatives: Array<{ method: string; note: string }>; notes: string[];
}

export const suggestRestrictionCloning = (data: SuggestRestrictionRequest, signal?: AbortSignal) =>
    api.post<SuggestRestrictionResponse>('/api/molbio/assembly/restriction-cloning/suggest', data, { signal });

export interface PreparedRestrictionCloning {
    operation_id: string; selection: RestrictionCloningSelection; request: SuggestRestrictionRequest;
    outputs: Array<{ document_id: string; revision_id: string; name: string; role: string }>;
    assembly_request: LigationAssemblyRequest; notes: string[];
}

export const prepareRestrictionCloning = (data: {
    request: SuggestRestrictionRequest; selection: RestrictionCloningSelection; name?: string; idempotency_key?: string;
}) => api.post<PreparedRestrictionCloning>('/api/molbio/assembly/restriction-cloning/prepare', data);

export const fetchRestrictionCloningPreparation = (operationId: string, signal?: AbortSignal) =>
    api.get<PreparedRestrictionCloning>(`/api/molbio/assembly/restriction-cloning/preparations/${encodeURIComponent(operationId)}`, { signal });
