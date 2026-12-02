import { requireGoldenGateAssemblyResponse } from '../goldenGateAuthority';
import { api } from './http';
import type { NucleotideSequence, SequenceFeature } from './molbio';

export interface AssemblyFragmentEnd {
    /** Physical protrusion written 5′→3′; absent means historical unspecified notation. */
    protruding_strand?: 'top' | 'bottom' | null;
    type: 'blunt' | 'sticky_5' | 'sticky_3';
    overhang?: string;
    label?: string;
}

export interface AssemblyFragmentInput {
    id: string;
    name: string;
    sequence: string;
    orientation?: 'forward' | 'reverse';
    circular?: boolean;
    role?: string;
    source_sequence_id?: string;
    source_name?: string;
    source_revision?: number;
    source_start?: number;
    source_end?: number;
    source_wraps_origin?: boolean;
    left_end?: AssemblyFragmentEnd | null;
    right_end?: AssemblyFragmentEnd | null;
    metadata?: Record<string, unknown>;
}

export interface AssemblyFragmentResult {
    id: string;
    name: string;
    orientation: 'forward' | 'reverse' | string;
    role?: string | null;
    source_sequence_id?: string | null;
    source_name?: string | null;
    source_revision?: number | null;
    source_start?: number | null;
    source_end?: number | null;
    source_wraps_origin?: boolean;
    left_end?: AssemblyFragmentEnd | null;
    right_end?: AssemblyFragmentEnd | null;
    metadata?: Record<string, unknown> | null;
}

export interface AssemblyJunction {
    left_fragment_id: string;
    right_fragment_id: string;
    left_fragment_name: string;
    right_fragment_name: string;
    mode: 'ligation' | 'gibson' | 'golden_gate' | string;
    left_end_type?: string | null;
    right_end_type?: string | null;
    overhang_sequence?: string | null;
    overlap_sequence?: string | null;
    overlap_length: number;
    junction_sequence: string;
    validation: string;
    notes: string[];
}

export type FivePrimePhosphate = 'unknown' | 'phosphorylated' | 'unphosphorylated';

export interface AssemblyFragmentEnd { five_prime_phosphate?: FivePrimePhosphate }

export interface AssemblyFragmentInput { features?: SequenceFeature[] | null }

export interface AssemblyJunction { sealed?: 'both' | 'one_strand' | 'none' | 'unknown'; overlap_tm?: number | null; overlap_tm_2_4?: number | null; overlap_gc?: number | null; distribution?: GibsonJunctionDistribution | 'homology' | null }

export interface GibsonPrimerSite { start: number; end: number; strand: 1 | -1 }

export interface GibsonDesignedPrimer {
    tm_model?: string | null;
    tm_assumptions?: Record<string, unknown> | null;
    template_site?: GibsonPrimerSite | null;
    product_site?: GibsonPrimerSite | null;
}

export type EndOperationName = 'fill_in' | 'remove_3_overhang' | 'remove_5_overhang_nuclease' | 'phosphorylate' | 'dephosphorylate';

export interface EndOperationRequest {
    source: { kind: 'molecular_revision'; revision_id: string }
        | { kind: 'inline'; name: string; sequence: string; left_end: AssemblyFragmentEnd | null; right_end: AssemblyFragmentEnd | null; features: SequenceFeature[] | null };
    operation: EndOperationName;
    end: 'left' | 'right' | 'both';
    new_name?: string | null;
}

export interface EndOperationResponse {
    sequence: string;
    topology: 'linear';
    left_end: AssemblyFragmentEnd;
    right_end: AssemblyFragmentEnd;
    features: SequenceFeature[];
    changed: { bases_added: number; bases_removed: number };
    notes: string[];
    operation_id?: string; document_id?: string; revision_id?: string; sequence_id?: string | null;
}

/** Saved Gibson design request restored on reopen (operation_params.design_request; falls back to assembly_request). */
export interface SavedGibsonDesignRequest {
    fragments: GibsonDesignFragmentInput[];
    circular?: boolean;
    overlap?: number;
    target_tm?: number;
    min_anneal?: number;
    junctions?: GibsonJunctionInput[];
}

/** Per-junction user choice; `after_fragment_id` is the fragment on the LEFT of the join (the last one addresses the circular closure). */
export type GibsonJunctionDistribution = 'split' | 'left' | 'right';

export interface GibsonJunctionInput {
    after_fragment_id: string;
    overlap?: number | null;
    distribution?: GibsonJunctionDistribution | null;
}

export const endOperations = (mode: 'preview' | 'apply', data: EndOperationRequest, signal?: AbortSignal) =>
    api.post<EndOperationResponse>(`/api/molbio/end-operations/${mode}`, data, { signal });

export interface GoldenGateCatalogAuthority {
    enzyme_id: string;
    catalog_id: string;
    catalog_sha256: string;
}

export interface AssemblyProduct {
    sequence: string;
    circular: boolean;
    length: number;
    mode: 'ligation' | 'gibson' | 'golden_gate' | string;
    fragments: AssemblyFragmentResult[];
    junctions: AssemblyJunction[];
    warnings: string[];
    validation_notes: string[];
    golden_gate_authority: GoldenGateCatalogAuthority | null;
}

export type SavedSequenceMetadata = Omit<NucleotideSequence, 'sequence'>;

export interface AssemblyOperationResponse {
    product: AssemblyProduct;
    saved_sequence?: SavedSequenceMetadata | null;
    message: string;
    junction_sites?: Array<{ left_fragment_id: string; right_fragment_id: string; position: number; regenerated: string[]; destroyed: string[]; note: string }>;
}

export interface LigationAssemblyRequest {
    fragments: AssemblyFragmentInput[];
    circular?: boolean;
    observe_enzymes?: string[];
    new_name?: string;
    save_description?: string;
}

export interface GibsonAssemblyRequest {
    fragments: AssemblyFragmentInput[];
    circular?: boolean;
    minimum_overlap?: number;
    preferred_overlap?: number | null;
    maximum_overlap?: number | null;
    new_name?: string;
    save_description?: string;
}

export interface DnaWeaverPlanRequest {
    target_sequence: string;
    target_sequence_id?: string;
    circular?: boolean;
    min_fragment_length?: number;
    max_fragment_length?: number;
    overlap_length?: number;
    vendor_name?: string;
    price_per_bp?: number;
    lead_time_days?: number;
}

export interface DnaWeaverPlanSaveRequest extends DnaWeaverPlanRequest {
    computation_id?: string | null;
    selected_plan_checksum: string;
    new_name?: string;
    save_description?: string;
}

export interface DnaWeaverQualityCheck {
    check_id: string;
    status: 'pass' | 'advisory' | 'blocker';
    detail: string;
    [key: string]: unknown;
}

export interface DnaWeaverPlanResponse {
    computation_id?: string | null;
    planner_engine: string;
    planner_version: string;
    validator_engine: string;
    validator_version: string;
    vendor_name: string;
    estimated_price?: number | null;
    estimated_lead_time_days?: number | null;
    ordered_fragments: (AssemblyFragmentInput & { sequence_sha256: string })[];
    quote: Record<string, unknown>;
    pydna_exact_candidate_count: number;
    selected_product: AssemblyProduct;
    target_checksum: string;
    plan_checksum: string;
    planning_parameters: Record<string, unknown>;
    manufacturability_profile: string;
    quality_checks: DnaWeaverQualityCheck[];
    order_ready: boolean;
    warnings: string[];
    validation_notes: string[];
    saved_sequence?: NucleotideSequence | null;
    message: string;
}

export interface GibsonDesignFragmentInput extends AssemblyFragmentInput {
    preparation: 'pcr' | 'ready_linear';
}

export interface GibsonDesignRequest {
    computation_id?: string | null;
    fragments: GibsonDesignFragmentInput[];
    circular?: boolean;
    overlap?: number;
    target_tm?: number;
    min_anneal?: number;
    selected_candidate_checksum?: string;
    new_name?: string;
    save_description?: string;
    junctions?: GibsonJunctionInput[];
}

export interface GibsonDesignedPrimer {
    id: string;
    fragment_id: string;
    fragment_name: string;
    direction: 'forward' | 'reverse';
    full_sequence: string;
    annealing_sequence: string;
    tail_sequence: string;
    tm: number;
    warnings: string[];
}

export interface GibsonDesignedFragment {
    id: string;
    name: string;
    preparation: 'pcr' | 'ready_linear';
    sequence: string;
    checksum: string;
    primer_ids: string[];
}

export interface GibsonDesignCandidate {
    checksum: string;
    product: AssemblyProduct;
    exact_match: boolean;
}

export interface GibsonDesignResponse {
    computation_id?: string | null;
    engine: string;
    engine_version: string;
    circular: boolean;
    overlap: number;
    target_tm: number;
    min_anneal: number;
    primers: GibsonDesignedPrimer[];
    designed_fragments: GibsonDesignedFragment[];
    candidates: GibsonDesignCandidate[];
    selected_candidate_checksum: string;
    selected_product: AssemblyProduct;
    warnings: string[];
    source_provenance: Array<Record<string, unknown>>;
    saved_sequence?: SavedSequenceMetadata | null;
    message: string;
}

export interface GoldenGateAssemblyRequest {
    fragments: AssemblyFragmentInput[];
    circular?: boolean;
    enzyme_id: string;
    catalog_id: string;
    expected_catalog_sha256: string;
    new_name?: string;
    save_description?: string;
}

export interface GoldenGateAssemblyOptionsResponse {
    raw_design?: { schema_version: string; raw_enzyme_adapters: string[]; datasets: Array<{ id: string; restriction_enzyme_variant: string; thermal_profile: string; buffer: string }>; limitations: string[] };
    catalog: {
        catalog_id: string;
        catalog_sha256: string;
    } | null;
    enzymes: Array<{
        enzyme_id: string;
        canonical_name: string;
        overhang_length: number;
    }>;
}

export const simulateLigationAssembly = (data: LigationAssemblyRequest, signal?: AbortSignal) =>
    api.post<AssemblyOperationResponse>('/api/molbio/assembly/ligation/simulate', data, { signal });

export const saveLigationAssembly = (data: LigationAssemblyRequest) =>
    api.post<AssemblyOperationResponse>('/api/molbio/assembly/ligation/save', data, { params: { response_view: 'compact' } });

export const simulateGibsonAssembly = (data: GibsonAssemblyRequest, signal?: AbortSignal) =>
    api.post<AssemblyOperationResponse>('/api/molbio/assembly/gibson/simulate', data, { signal });

export const saveGibsonAssembly = (data: GibsonAssemblyRequest) =>
    api.post<AssemblyOperationResponse>('/api/molbio/assembly/gibson/save', data, { params: { response_view: 'compact' } });

export const planDnaWeaverGibsonAssembly = (data: DnaWeaverPlanRequest, signal?: AbortSignal) =>
    api.post<DnaWeaverPlanResponse>('/api/molbio/assembly/gibson/dnaweaver/plan', data, { signal });

export const saveDnaWeaverGibsonAssembly = (data: DnaWeaverPlanSaveRequest) =>
    api.post<DnaWeaverPlanResponse>('/api/molbio/assembly/gibson/dnaweaver/save', data);

export const designGibsonAssembly = (data: GibsonDesignRequest, signal?: AbortSignal) =>
    api.post<GibsonDesignResponse>('/api/molbio/assembly/gibson/design', data, { signal });

export const saveDesignedGibsonAssembly = (data: GibsonDesignRequest) =>
    api.post<GibsonDesignResponse>('/api/molbio/assembly/gibson/design/save', data, { params: { response_view: 'compact' } });

export const fetchGoldenGateAssemblyOptions = (signal?: AbortSignal) =>
    api.get<GoldenGateAssemblyOptionsResponse>('/api/molbio/assembly/golden-gate/options', { signal });

export const simulateGoldenGateAssembly = (data: GoldenGateAssemblyRequest, signal?: AbortSignal) =>
    api.post<AssemblyOperationResponse>('/api/molbio/assembly/golden-gate/simulate', data, { signal }).then((response) => {
        requireGoldenGateAssemblyResponse(response.data);
        return response;
    });

export const saveGoldenGateAssembly = (data: GoldenGateAssemblyRequest) =>
    api.post<AssemblyOperationResponse>('/api/molbio/assembly/golden-gate/save', data, { params: { response_view: 'compact' } }).then((response) => {
        requireGoldenGateAssemblyResponse(response.data);
        return response;
    });
