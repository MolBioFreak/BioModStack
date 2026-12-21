import { api } from './http';
import { apiData } from './httpInternal';
import type { PrimerTmSettings } from './molbioPrimers';

export interface SequenceFeature {
    id: string;
    name: string;
    type: string;
    start: number;
    end: number;
    strand: number;
    color?: string;
    description?: string;
    notes?: Record<string, UntypedApiValue>;
    qualifiers?: Record<string, UntypedApiValue>;
    provenance?: Record<string, UntypedApiValue>;
    segments?: Array<{
        start: number;
        end: number;
    }>;
}

export interface SequencePrimer {
    id: string;
    name: string;
    sequence: string;
    sequence_type?: 'dna' | 'rna';
    start: number;
    end: number;
    strand?: number;
    tm?: number;
    gc_percent?: number;
    tm_algorithm?: string;
    tm_salt_correction?: string;
    tm_settings?: PrimerTmSettings;
    notes?: Record<string, UntypedApiValue>;
    provenance?: Record<string, UntypedApiValue>;
    sites?: Array<{
        start: number;
        end: number;
        strand: number;
        tm?: number;
        note?: string;
    }>;
}

export interface SequenceAnalysisTrack {
    id: string;
    name: string;
    kind: 'reactivity' | 'coverage' | 'mismatch' | 'custom';
    description?: string | null;
    color?: string | null;
    source_format?: string | null;
    source_name?: string | null;
    source_url?: string | null;
    normalization?: string | null;
    values: Array<number | null>;
    min_value?: number | null;
    max_value?: number | null;
    created_at?: string | null;
}

export type NucleotideMoleculeStrandedness = 'single' | 'double' | 'unknown';

export type NucleotideMoleculeOrientation = 'positive' | 'negative' | 'ambisense' | 'not_applicable' | 'unknown';

export interface NucleotideSequence {
    id: string;
    name: string;
    description: string | null;
    sequence: string;
    sequence_type: 'dna' | 'rna';
    molecule_strandedness: NucleotideMoleculeStrandedness;
    molecule_orientation: NucleotideMoleculeOrientation;
    molecule_label: string;
    is_circular: boolean;
    length: number;
    features: SequenceFeature[] | null;
    primers: SequencePrimer[] | null;
    analysis_tracks?: SequenceAnalysisTrack[] | null;
    organism: string | null;
    accession: string | null;
    source_file: string | null;
    gc_content: number | null;
    parent_id?: string | null;
    operation?: string | null;
    operation_params?: Record<string, unknown> | null;
    version?: number | null;
    current_revision_id?: string | null;
    entity_kind?: string;
    topology?: 'circular' | 'linear';
    created_at: string;
    updated_at: string | null;
}

export interface NucleotideSequenceListItem {
    id: string;
    revision_id?: string;
    reopen_href?: string;
    name: string;
    description: string | null;
    sequence_type: 'dna' | 'rna';
    molecule_strandedness: NucleotideMoleculeStrandedness;
    molecule_orientation: NucleotideMoleculeOrientation;
    molecule_label: string;
    is_circular: boolean;
    length: number;
    gc_content: number | null;
    feature_count: number;
    organism: string | null;
    accession: string | null;
    source_file: string | null;
    entity_kind: string;
    topology: 'circular' | 'linear';
    created_at: string;
    updated_at: string | null;
}

export interface SavedGibsonWorkupListItem {
    id: string;
    name: string;
    description: string | null;
    length: number;
    topology: 'circular' | 'linear';
    engine: string | null;
    engine_version: string | null;
    fragment_count: number;
    primer_count: number;
    created_at: string;
    updated_at: string | null;
}

export interface NucleotideSequenceCreate {
    name: string;
    description?: string;
    sequence: string;
    sequence_type?: 'dna' | 'rna';
    molecule_strandedness?: NucleotideMoleculeStrandedness;
    molecule_orientation?: NucleotideMoleculeOrientation;
    is_circular?: boolean;
    features?: SequenceFeature[];
    primers?: SequencePrimer[];
    analysis_tracks?: SequenceAnalysisTrack[];
    organism?: string;
    accession?: string;
    source_file?: string;
}

export interface FetchNucleotideSequencesParams {
    sequence_ids?: string;
    project_membership?: 'all' | 'unassigned';
    limit?: number;
    offset?: number;
    search?: string;
    sequence_type?: 'dna' | 'rna';
    topology?: 'all' | 'circular' | 'linear';
    sort_by?: 'updated_at' | 'created_at' | 'name' | 'length' | 'gc_content' | 'feature_count';
    sort_desc?: boolean;
}

export const fetchNucleotideSequences = async (params: FetchNucleotideSequencesParams = {}, signal?: AbortSignal) => {
    const response = await api.get<NucleotideSequenceListItem[]>('/api/sequences/', { params, signal });
    if (params.project_membership === 'unassigned' && response.headers['x-bns-sequence-scope'] !== 'unassigned') {
        throw new Error('The sequence shelf needs the updated Project membership API. Project sequences were hidden.');
    }
    return response;
};

export interface MolBioSequenceRevision {
    id: string;
    revision_id: string;
    sequence_id: string;
    revision_number: number;
    change_kind: string;
    content_sha256: string;
    content_length: number;
    topology: 'circular' | 'linear';
    created_at: string;
    created_by?: string | null;
    is_current: boolean;
}

export const fetchMolBioSequenceRevisions = (sequenceId: string) =>
    api.get<MolBioSequenceRevision[]>(
        `/api/molbio/sequences/${encodeURIComponent(sequenceId)}/revisions`,
    );

export interface MolBioRawDnaImportRow {
    name: string;
    sequence: string;
    topology: 'circular' | 'linear';
}

export interface MolBioSequenceImportPayload {
    source_format: 'fasta' | 'genbank' | 'csv' | 'raw_dna';
    source_text?: string;
    raw_rows?: MolBioRawDnaImportRow[];
    topology_default: 'circular' | 'linear';
    topology_overrides?: Record<number, 'circular' | 'linear'>;
    idempotency_key: string;
    origin_surface?: 'molbio' | 'ngs';
    source_provider?: 'upload' | 'paste' | 'ncbi' | 'library';
    source_id?: string;
}

export interface MolBioSequenceImportPreviewRecord {
    record_ordinal: number;
    source_name: string;
    name: string;
    canonical_digest: string;
    content_sha256: string;
    topology: 'circular' | 'linear';
    length: number;
    exact_duplicate_of?: number | null;
}

export interface MolBioSequenceImportError {
    record_ordinal?: number | null;
    code: string;
    field?: string | null;
    message: string;
}

export interface MolBioSequenceImportPreviewResponse {
    valid: boolean;
    records: MolBioSequenceImportPreviewRecord[];
    errors: MolBioSequenceImportError[];
}

export interface MolBioSequenceImportCommitResponse {
    records: Array<{
        sequence_id: string;
        name: string;
        revision_id?: string;
        revision_number?: number;
        topology?: 'linear' | 'circular';
        content_sha256?: string;
        reused_existing_revision?: boolean;
    }>;
}

export interface MolBioAnnotationSourceArtifact {
    content: string;
    file_name: string;
    media_type: string;
    source: {
        provider: 'ncbi' | 'addgene';
        source_id: string;
        source_url: string;
        artifact_sha256: string;
    };
}

export const fetchNcbiSequenceArtifact = (accession: string) =>
    api.get<MolBioAnnotationSourceArtifact>(`/api/molbio/annotation-sources/ncbi/${encodeURIComponent(accession)}`);

export const previewMolBioSequenceImport = (payload: MolBioSequenceImportPayload) =>
    api.post<MolBioSequenceImportPreviewResponse>('/api/molbio/sequences/import/preview', payload);

export const commitMolBioSequenceImport = (payload: MolBioSequenceImportPayload) =>
    api.post<MolBioSequenceImportCommitResponse>('/api/molbio/sequences/import/commit', payload);

export const fetchSavedGibsonWorkups = (params?: { limit?: number; offset?: number }, signal?: AbortSignal) =>
    api.get<SavedGibsonWorkupListItem[]>('/api/sequences/assembly-workups', { params, signal });

export const fetchNucleotideSequence = (id: string, signal?: AbortSignal) =>
    api.get<NucleotideSequence>(`/api/sequences/${id}`, { signal });

export const createNucleotideSequence = (data: NucleotideSequenceCreate) =>
    api.post<NucleotideSequence>('/api/sequences/', data);

export interface NucleotideSequenceUpdate extends Partial<NucleotideSequenceCreate> {
    expected_version?: number | null;
    expected_revision_id?: string | null;
}

export const updateNucleotideSequence = (id: string, data: NucleotideSequenceUpdate) =>
    api.put<NucleotideSequence>(`/api/sequences/${id}`, data);

export const deleteNucleotideSequence = (id: string) =>
    api.delete(`/api/sequences/${id}`);

export const addSequenceFeature = (sequenceId: string, feature: Omit<SequenceFeature, 'id'>) =>
    api.post<NucleotideSequence>(`/api/sequences/${sequenceId}/features`, feature);

export const deleteSequenceFeature = (sequenceId: string, featureId: string) =>
    api.delete(`/api/sequences/${sequenceId}/features/${featureId}`);

export interface MolBioBranchBundle {
    format: 'molbio-branch';
    version: number;
    selected: string[];
    documents: Array<{ id: string; [key: string]: unknown }>;
    revisions: Array<{ id: string; document_id: string; [key: string]: unknown }>;
    operations: Array<Record<string, unknown>>;
    inputs: Array<Record<string, unknown>>;
    outputs: Array<Record<string, unknown>>;
}

export interface MolBioBranchImportResult {
    batch_id: string;
    already_imported: boolean;
    id_map: { documents: Record<string, string>; revisions: Record<string, string>; operations: Record<string, string> };
    created: { documents: number; revisions: number; operations: number };
    selected: string[];
}

export const exportMolBioBranch = (revisionIds: string[]) =>
    apiData(api.post<MolBioBranchBundle>('/api/molbio/branches/export', { revision_ids: revisionIds }));

export const importMolBioBranch = (bundle: MolBioBranchBundle, idempotencyKey?: string) =>
    apiData(api.post<MolBioBranchImportResult>('/api/molbio/branches/import', {
        bundle, ...(idempotencyKey ? { idempotency_key: idempotencyKey } : {}),
    }));

export interface SavedSequenceAlignmentRequest {
    title: string;
    reference_sequence_id: string;
    reference_revision_id: string;
    query_sequence_id: string;
    query_revision_id: string;
    reference_start?: number | null;
    reference_end?: number | null;
    settings?: Record<string, unknown>;
    idempotency_key: string;
}

export interface SavedSequenceAlignmentDetail {
    operation_id: string;
    operation_kind: string;
    title: string;
    created_at: string;
    reference_sequence_id: string;
    reference_revision_id: string;
    reference_name?: string | null;
    query_sequence_id: string;
    query_revision_id: string;
    query_name?: string | null;
    reference_start?: number | null;
    reference_end?: number | null;
    settings?: Record<string, unknown>;
    score: number;
    identity_pct: number;
    variant_count: number;
    has_full_result: boolean;
    result?: Record<string, unknown> | null;
    reopen_href: string;
}

export const saveMolBioAlignment = (payload: SavedSequenceAlignmentRequest) =>
    api.post<SavedSequenceAlignmentDetail>('/api/molbio/alignment/save', payload);

export const fetchSavedMolBioAlignment = (operationId: string, signal?: AbortSignal) =>
    api.get<SavedSequenceAlignmentDetail>(
        `/api/molbio/alignment/saved/${encodeURIComponent(operationId)}`,
        { signal },
    );
