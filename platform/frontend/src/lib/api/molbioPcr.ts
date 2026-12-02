import { api } from './http';
import { apiData } from './httpInternal';
import type { NucleotideSequence } from './molbio';
import type { PrimerTmResult, PrimerTmSettings } from './molbioPrimers';

export interface MolecularRevision {
    document_id: string;
    sequence_id: string;
    document_kind: string;
    document_name: string;
    revision_id: string;
    revision_number: number;
    parent_revision_id: string | null;
    change_kind: string;
    relation: 'current' | 'historical';
    snapshot: Record<string, unknown>;
    content_sha256: string;
    content_length: number;
    operation_id: string | null;
    provenance: Record<string, unknown>;
    created_at: string;
    created_by: string | null;
    reopen_destination: {
        surface: 'molbio-sequence-revision';
        params: { sequence_id: string; revision_id: string };
    };
}

export interface MolecularRevisionSummary {
    id: string;
    revision_id: string;
    sequence_id: string;
    revision_number: number;
    change_kind: string;
    content_sha256: string;
    content_length: number;
    topology: 'circular' | 'linear';
    created_at: string;
    created_by: string | null;
    is_current: boolean;
}

export const fetchMolecularRevisionSummaries = (sequenceId: string, limit = 50, offset = 0, signal?: AbortSignal) =>
    apiData(api.get<MolecularRevisionSummary[]>(
        `/api/molbio/sequences/${encodeURIComponent(sequenceId)}/revisions`, { params: { limit, offset }, signal },
    ));

export const fetchMolecularRevision = (sequenceId: string, revisionId: string) =>
    apiData(api.get<MolecularRevision>(
        `/api/sequences/${encodeURIComponent(sequenceId)}/revisions/${encodeURIComponent(revisionId)}`,
    ));

export interface ChooserEnd {
    kind: 'natural' | 'blunt' | 'five_prime_overhang' | 'three_prime_overhang';
    overhang_sequence_5to3?: string | null;
    protruding_strand?: 'top' | 'bottom' | null;
    length_nt?: number;
    five_prime_phosphate?: string;
    enzyme_created?: boolean;
}

export interface ChooserItem {
    document_id: string;
    revision_id: string;
    revision_number: number;
    sequence_id: string | null;
    name: string;
    topology: 'linear' | 'circular';
    length: number;
    is_current: boolean;
    origin: 'shelf' | 'retained';
    produced_by: { operation_id: string; operation_kind: string; role: string } | null;
    left_end?: ChooserEnd | null;
    right_end?: ChooserEnd | null;
}

export interface ChooserPage { items: ChooserItem[]; next_cursor: string | null }

export const fetchChooser = (
    params: { q?: string; kinds?: string[]; cursor?: string | null; limit?: number } = {},
    signal?: AbortSignal,
) => apiData(api.get<ChooserPage>('/api/molbio/chooser', {
    params: {
        ...(params.q ? { q: params.q } : {}),
        ...(params.kinds?.length ? { kinds: params.kinds.join(',') } : {}),
        ...(params.cursor ? { cursor: params.cursor } : {}),
        limit: params.limit ?? 50,
    },
    signal,
}));

export interface RelativeEdge {
    revision_id: string;
    document_id: string;
    document_name: string;
    revision_number: number;
    role: string;
    position: number;
    topology: 'linear' | 'circular';
    length: number;
}

export interface RelativeOperation {
    operation_id: string;
    operation_kind: string;
    created_at: string;
    inputs: RelativeEdge[];
    outputs: RelativeEdge[];
}

export interface RevisionRelatives {
    revision: { revision_id: string; document_id: string; document_name: string; revision_number: number };
    sources: RelativeOperation[];
    derived: { items: RelativeOperation[]; next_cursor: string | null };
}

export const fetchRevisionRelatives = (
    revisionId: string,
    params: { cursor?: string | null; limit?: number } = {},
    signal?: AbortSignal,
) => apiData(api.get<RevisionRelatives>(
    `/api/molbio/revisions/${encodeURIComponent(revisionId)}/relatives`,
    { params: { ...(params.cursor ? { cursor: params.cursor } : {}), limit: params.limit ?? 25 }, signal },
));

export interface PcrExperimentRevision {
    id: string;
    experiment_id: string;
    revision_number: number;
    payload_sha256: string;
    parent_revision_id: string | null;
    relation: 'current' | 'historical';
    operation_id: string;
    template_document_id: string | null;
    template_revision_id: string | null;
    template_sha256: string;
    template_snapshot: Record<string, unknown>;
    forward_primer_snapshot: Record<string, unknown>;
    reverse_primer_snapshot: Record<string, unknown>;
    tm_model_revision_id: string;
    tm_snapshot: Record<string, unknown>;
    polymerase_preset_revision_id: string | null;
    polymerase_snapshot: Record<string, unknown> | null;
    reaction_settings: Record<string, unknown>;
    cycling_assumptions: Record<string, unknown>;
    product_document_id: string | null;
    product_revision_id: string | null;
    product_snapshot: Record<string, unknown>;
    warnings: string[];
    notes: string | null;
    review_state: 'draft' | 'in_review' | 'approved' | 'rejected';
    provenance: Record<string, unknown>;
    created_by: string | null;
    created_at: string;
    reopen_destination: {
        surface: 'molbio-pcr-experiment-revision';
        params: { experiment_id: string; revision_id: string };
    };
}

export interface PcrExperimentListItem {
    id: string;
    name: string;
    review_state: string;
    current_revision_id: string | null;
    created_at: string;
    updated_at: string;
    current_revision: Omit<PcrExperimentRevision, 'parent_revision_id' | 'relation' | 'reopen_destination'> | null;
}

export interface PcrBindingSelection { start: number; anneal_length: number; }

export interface PcrPrimerResult {
    sequence: string;
    annealing_sequence: string;
    tail_sequence: string;
    binding: PcrBindingSelection & { end: number; overhang_length: number };
    annealing_tm: PrimerTmResult;
    full_oligo_tm: PrimerTmResult;
}

export interface PcrOperationRequest {
    schema_version?: 'pcr-v2';
    sequence_id?: string;
    name?: string;
    sequence?: string;
    sequence_type?: 'dna' | 'rna';
    is_circular: boolean;
    min_anneal_length?: number;
    forward_binding?: PcrBindingSelection | null;
    reverse_binding?: PcrBindingSelection | null;
    primer_fwd: string;
    primer_rev: string;
    new_name: string;
    save: boolean;
    persist_experiment: boolean;
    tm_settings: PrimerTmSettings;
}

export interface PcrOperationResponse {
    sequence: NucleotideSequence | null;
    product: {
        sequence: string;
        start: number;
        end: number;
        length: number;
        wraps_origin: boolean;
        template_span?: number | null;
        min_anneal_length?: number | null;
        method?: string | null;
        forward_primer?: PcrPrimerResult | null;
        reverse_primer?: PcrPrimerResult | null;
        warnings?: string[];
    } | null;
    message: string;
    experiment_id: string | null;
    experiment_revision_id: string | null;
    operation_id: string | null;
    reused: boolean;
}

export const runPcrOperation = (payload: PcrOperationRequest, signal?: AbortSignal) =>
    apiData(api.post<PcrOperationResponse>('/api/molbio/pcr', payload, { signal }));

export const fetchPcrExperiments = (limit = 100) =>
    apiData(api.get<{ items: PcrExperimentListItem[]; count: number; limit: number }>(
        '/api/molbio/pcr-experiments', { params: { limit } },
    ));

export type PcrExperimentRevisionSummary = Pick<PcrExperimentRevision,
    'id' | 'experiment_id' | 'revision_number' | 'operation_id' | 'template_document_id'
    | 'template_revision_id' | 'template_sha256' | 'product_document_id' | 'product_revision_id'
    | 'review_state' | 'created_by' | 'created_at'>;

export interface PcrExperimentSummaryPage {
    id: string;
    name: string;
    current_revision_id: string | null;
    revisions: PcrExperimentRevisionSummary[];
    limit: number;
    offset: number;
    has_more: boolean;
    next_offset: number | null;
    summary: true;
}

export const fetchPcrExperimentSummaryPage = (experimentId: string, limit = 50, offset = 0, signal?: AbortSignal) =>
    apiData(api.get<PcrExperimentSummaryPage>(
        `/api/molbio/pcr-experiments/${encodeURIComponent(experimentId)}`,
        { params: { summary: true, limit, offset }, signal },
    ));

export const fetchPcrExperimentRevisions = (experimentId: string, limit = 100) =>
    apiData(api.get<PcrExperimentRevision[]>(
        `/api/molbio/pcr-experiments/${encodeURIComponent(experimentId)}/revisions`, { params: { limit } },
    ));

export const fetchPcrExperimentRevision = (experimentId: string, revisionId: string) =>
    apiData(api.get<PcrExperimentRevision>(
        `/api/molbio/pcr-experiments/${encodeURIComponent(experimentId)}/revisions/${encodeURIComponent(revisionId)}`,
    ));

export const updatePcrExperimentReviewState = (
    experimentId: string,
    payload: {
        review_state: 'draft' | 'in_review' | 'approved' | 'rejected';
        notes?: string | null;
        provenance?: Record<string, unknown>;
    },
) => apiData(api.patch<Record<string, unknown>>(
    `/api/molbio/pcr-experiments/${encodeURIComponent(experimentId)}/review-state`, payload,
));
