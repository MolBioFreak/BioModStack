export interface ProteinLocalRedesignResultSurface {
    schema: 'bms.workflow.protein-local-redesign.results.v1';
    job: {
        id: string;
        name: string;
        status: string;
        model_id: string;
        mode: string;
        request_sha256: string | null;
    };
    source: { artifacts: ProteinLocalRedesignResultArtifact[] };
    receipt: Record<string, UntypedApiValue> | null;
    tabs: Array<{
        id: 'fampnn' | 'esmfold2' | 'protenix_v2';
        label: string;
        role: string;
        status: 'complete' | 'partial';
        count: number;
        candidate_count: number;
        expected_candidate_count: number;
        items: ProteinLocalRedesignResultItem[];
    }>;
    artifacts: ProteinLocalRedesignResultArtifact[];
    capabilities: {
        model_native_tabs: string[];
        structure_viewer: boolean;
        sequence_viewer: boolean;
        volume_viewer: boolean;
    };
    counts: {
        persisted_design_rows: number;
        source_artifacts: number;
        tabs: Record<string, number>;
    };
    composition: { algorithm: string; sha256: string };
}

export interface ProteinLocalRedesignResultArtifact {
    artifact_id: string;
    kind: string;
    label: string;
    relative_path: string;
    sha256: string;
    bytes: number;
    media_type: string;
    content_url: string;
}

export interface ProteinLocalRedesignResultItem {
    producer_sample_id?: string;
    sample_index_semantics?: 'producer_suffix_not_generation_index' | 'producer_sample_id';
    confidence_status?: 'available' | 'unavailable';
    confidence_reason?: string | null;
    metric_interpretations?: Record<string, string>;
    item_id: string;
    design_id: string | null;
    candidate_id: string;
    candidate_label: string;
    sample_index: number | null;
    name: string;
    structure: ProteinLocalRedesignResultArtifact;
    metrics: Record<string, UntypedApiValue>;
    metadata: Record<string, UntypedApiValue>;
    sequence?: string;
    metrics_artifact?: string;
    confidence_artifact?: string;
    msa_artifact?: string;
    native_metadata_artifact?: string;
    msa?: Record<string, UntypedApiValue>;
}

export interface StructureMaterialization {
    native_recipe?: {
        complex_components: import('../../components/protenixChemistry').ProtenixComponent[];
        covalent_bonds: import('../../components/protenixChemistry').ProtenixBond[];
        entries: Array<{ id: string; model_number: number; auth_asym_id: string; positions: unknown[] }>;
        unresolved: unknown[];
        declared_chemistry?: Record<string, unknown>;
    };
    source_structure?: StructureSourceSelection;
    original_path?: string; original_sha256?: string;
    path: string; format: 'pdb' | 'cif' | 'bcif'; sha256: string;
    native_path: string; native_format: 'pdb' | 'cif' | 'bcif'; native_sha256: string;
    decoded_path?: string; decoded_sha256?: string; selected_path?: string; selected_sha256?: string;
    stored_encoding?: string; inspection_error?: string | null;
    source_positions?: Array<Record<string, unknown>>; declared_chemistry?: Record<string, unknown>;
    model_number: number | null; model_numbers: number[];
    author_residues: Array<{ model_number: number; auth_asym_id: string; auth_seq_id: number; insertion_code: string; residue_name: string }>;
    source_identity: Record<string, unknown>; source_path: string;
}

export interface StructureSourceSelection {
    path?: string; design_id?: string; job_id?: string;
    request_id?: string; candidate_id?: string;
    document?: { artifact_id?: string; target_state?: string; model?: number };
    candidate?: import('../binderSelectedRound').CandidateRef;
    output_format?: 'native' | 'pdb' | 'cif'; model_number?: number; expected_sha256?: string;
}

export type NativeGenerationSourceBinding = StructureSourceSelection | { kind: 'file'; path: string; expected_sha256?: string };

export type NativeGenerationSourceBindings = Record<string, NativeGenerationSourceBinding>;

export interface JobStructureSourceJob {
    id: string;
    name: string;
    model_id: string;
    mode: string;
    status: string;
    created_at: string;
    completed_at?: string | null;
    structure_count: number;
    formats: Array<'mmcif' | 'pdb'>;
}

export interface JobStructureSourcesResponse {
    jobs: JobStructureSourceJob[];
    total: number;
    limit: number;
    offset: number;
    models: Array<{ model_id: string; count: number }>;
}

export interface JobStructureSourceItem {
    source_kind: 'design' | 'job_artifact' | 'cm_artifact';
    source_id: string;
    name: string;
    filename: string;
    format: 'mmcif' | 'pdb';
    media_type: 'chemical/x-mmcif' | 'chemical/x-pdb';
    download_url: string;
    size_bytes?: number | null;
    sha256?: string | null;
    role?: string | null;
    design_id?: string | null;
    artifact_id?: string | null;
    plddt?: number | null;
    iptm?: number | null;
    ptm?: number | null;
    pae?: number | null;
    conf_score?: number | null;
    created_at?: string | null;
}

export interface JobStructureSourceItemsResponse {
    job_id: string;
    job_name: string;
    model_id: string;
    items: JobStructureSourceItem[];
    total: number;
    limit: number;
    offset: number;
}

export type RfScreeningScope = 'cdr_loops' | 'whole_antibody';

export interface RfScopeHeadlineMetrics {
    epitope_contact_count?: number | null;
    epitope_min_distance?: number | null;
    epitope_min_atom_distance?: number | null;
    epitope_centroid_distance?: number | null;
    target_contact_count?: number | null;
    target_min_distance?: number | null;
    target_min_atom_distance?: number | null;
    target_centroid_distance?: number | null;
}

export interface RfLoopScreeningSummary {
    requested_scope?: RfScreeningScope | string | null;
    effective_scope?: RfScreeningScope | string | null;
    fallback_reason?: string | null;
    headline_metrics_by_scope?: Partial<Record<RfScreeningScope, RfScopeHeadlineMetrics>> | null;
    redesign_candidate_loops?: string[] | null;
    engaged_loops?: string[] | null;
    detached_loops?: string[] | null;
}

export interface RfLoopMetric {
    residue_count?: number | null;
    epitope_contact_count?: number | null;
    epitope_min_distance?: number | null;
    epitope_min_atom_distance?: number | null;
    epitope_centroid_distance?: number | null;
    epitope_nearest_antibody_residue?: string | null;
    epitope_nearest_target_residue?: string | null;
    target_contact_count?: number | null;
    target_min_distance?: number | null;
    target_min_atom_distance?: number | null;
    target_centroid_distance?: number | null;
    target_nearest_antibody_residue?: string | null;
    target_nearest_target_residue?: string | null;
    engaged_epitope?: boolean | null;
    engaged_target?: boolean | null;
    redesign_candidate?: boolean | null;
    screening_status?: string | null;
    passes_reference_filters?: boolean | null;
    screening_note?: string | null;
}

export type RfLoopMetrics = Record<string, RfLoopMetric | RfLoopScreeningSummary | unknown> & {
    _screening?: RfLoopScreeningSummary;
};

export interface RfaModifiableResidue {
    chain_id: string;
    residue_number: number;
    insertion_code?: string | null;
    loop_id?: string | null;
    label?: string | null;
}

export interface RfaModifiableRange {
    chain_id: string;
    start_residue_number: number;
    end_residue_number: number;
    label?: string | null;
}

export interface RfaConfidenceScope {
    metric_family?: string | null;
    primary_scope: 'modifiable_residues' | 'all_residues' | 'unknown' | string;
    source?: string | null;
    modifiable_residues?: RfaModifiableResidue[] | null;
    modifiable_ranges?: RfaModifiableRange[] | null;
    counts?: Record<string, number> | null;
    plddt?: Record<string, number | null> | null;
    status?: string | null;
}
