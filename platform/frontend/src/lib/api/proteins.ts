import { parseNativeResults } from '../scientificAnalytics';
import { api, uploadFile } from './http';
import { submitPreparedJobAction } from './jobs';
import type { BackboneSummary, Design, DesignFilters, DesignListResponse, DesignNormalizedMetricsResponse, JobNormalizedMetricsResponse } from './typesDesigns';
import type { Job, NativeGenerationSettingsInventory } from './typesJobs';
import type { JobStructureSourceItemsResponse, JobStructureSourcesResponse, ProteinLocalRedesignResultSurface, StructureMaterialization, StructureSourceSelection } from './typesProteins';

export interface BlindPoseSelectedRequest {
    source_job_id: string;
    execution_target_id?: string | null;
    launch_context_id?: string | null;
    candidate_documents?: import('../binderDiagnosticSelection').CandidateDocuments;
    target_name?: string;
    design_ids: string[];
    binder_chains: Record<string, string[]>;
    target_chains: string[];
    settings: {
        model_variant: 'fast' | 'full'; model_id_or_path: string;
        num_loops: number; num_sampling_steps: number; num_diffusion_samples: number; seed?: number;
    };
}

export const fetchCalibyNativeResults = async (jobId: string): Promise<import('../../components/NativeSequenceResults').CalibyNativeResults> =>
    (await api.get<import('../../components/NativeSequenceResults').CalibyNativeResults>(`/api/jobs/${encodeURIComponent(jobId)}/caliby-native-results`)).data;

export const fetchLigandMPNNDesignResults = async (jobId: string): Promise<import('../../components/NativeSequenceResults').LigandMPNNDesignResults> =>
    (await api.get<import('../../components/NativeSequenceResults').LigandMPNNDesignResults>(`/api/jobs/${encodeURIComponent(jobId)}/ligandmpnn-design-results`)).data;

export interface SelectedNativeResult {
    records: Array<Record<string, unknown>>;
    [key: string]: unknown;
}

export const submitBlindPoseSelected = async (request: BlindPoseSelectedRequest): Promise<Job> => {
    const { data } = await submitPreparedJobAction(() =>
        api.post<Job & { launched_job?: Job }>('/api/blind-pose/selected', request));
    return data.launched_job ?? data;
};

export const fetchBlindPoseSelectedResult = async (jobId: string): Promise<SelectedNativeResult> =>
    (await api.get<SelectedNativeResult>(`/api/blind-pose/${encodeURIComponent(jobId)}/result`)).data;

export const submitLigandInterfaceContext = async (
    request: import('../../components/BindLigandMPNNInterfaceContext').BindInterfaceContextSelection,
): Promise<{ job: Job; selection: import('../../components/BindLigandMPNNInterfaceContext').BindInterfaceContextSelection }> => {
    const { data } = await submitPreparedJobAction(() =>
        api.post<{ job: Job; launched_job?: Job; selection: import('../../components/BindLigandMPNNInterfaceContext').BindInterfaceContextSelection }>(
            '/api/ligandmpnn/interface-context/selected', request));
    return { job: data.launched_job ?? data.job, selection: data.selection };
};

export const fetchLigandInterfaceContextResult = async (jobId: string): Promise<SelectedNativeResult> =>
    (await api.get<SelectedNativeResult>(`/api/ligandmpnn/interface-context/${encodeURIComponent(jobId)}/result`)).data;

export const fetchNativeGenerationSettings = (model: 'rfd4_proteina' | 'complexa', mode: string) =>
    api.get<NativeGenerationSettingsInventory>(`/api/models/${model}/generation-settings`, { params: { mode } });

export const fetchProteinLocalRedesignResults = (id: string) => api.get<ProteinLocalRedesignResultSurface>(`/api/jobs/${encodeURIComponent(id)}/workflow-results`);

export interface NativeConfidenceArtifacts {
    design_id: string; status: 'ok' | 'unavailable'; reason: string | null;
    artifacts: Array<{ role: string; filename: string; retained: boolean; scope: string; download_url: string | null; download_reason?: string | null }>;
}

export const fetchNativeConfidenceArtifacts = (id: string) => api.get<NativeConfidenceArtifacts>(`/api/designs/${id}/confidence-artifacts`);

export interface DesignDocumentSelection { artifact_id?: string; target_state?: string }

export const fetchDesignById = (id: string, jobId?: string, document?: DesignDocumentSelection) =>
    api.get<Design>(`/api/designs/${id}`, { params: { job_id: jobId, ...document } });

export interface NativeStructureDocumentResponse {
    status: 'ok' | 'unavailable'; reason: string | null;
    candidate_ref: { kind: 'native_document'; job_id: string; artifact_id: string };
    document: import('../../structureViewer/contracts/structureIdentity').StructureDocumentRef | null;
}

export const fetchNativeStructureDocument = (jobId: string, artifactId: string, targetState?: string | null) =>
    api.get<NativeStructureDocumentResponse>(`/api/designs/native/${encodeURIComponent(jobId)}/${encodeURIComponent(artifactId)}/document`, { params: { target_state: targetState } });

export const fetchNativeResidueMetrics = (jobId: string, artifactId: string, targetState?: string | null) =>
    api.get<unknown>(`/api/designs/native/${encodeURIComponent(jobId)}/${encodeURIComponent(artifactId)}/residue-metrics`, { params: { target_state: targetState } });

export interface ProteinBaseBundleImportRequest {
    bundle_path: string;
    dataset_name: string;
    job_name?: string;
}

export const importProteinBaseBundle = (payload: ProteinBaseBundleImportRequest) => api.post<Job>('/api/jobs/imports/proteinbase', payload);

export interface ExternalImportPreview {
    provider: string;
    resource_type: string;
    provider_job_id: string;
    model: string | null;
    model_version: string | null;
    status: string;
    sample_count: number;
    entities: Array<Record<string, unknown>>;
    source_fingerprint: string;
    run_metadata_sha256: string;
    archive_sha256: string | null;
    importable: boolean;
    error_code: string | null;
    errors: string[];
    warnings: string[];
    provider_metadata: Record<string, unknown>;
}

export interface ExternalResultImport {
    id: string;
    provider_id: string;
    resource_type: string;
    provider_job_id: string;
    state: 'discovered' | 'validating' | 'staging' | 'normalizing' | 'committing' | 'completed' | 'failed';
    source_fingerprint: string;
    bms_job_id: string | null;
    failure_code: string | null;
    failure_message: string | null;
    created_at: string;
    updated_at: string;
    imported_at: string | null;
}

export const previewExternalImport = (sourcePath: string) => api.post<ExternalImportPreview>(
    '/api/jobs/imports/external/preview',
    { source_path: sourcePath, provider_hint: 'boltz_api' },
);

export const createExternalImport = (payload: {
    source_path: string;
    provider: 'boltz_api';
    preview_fingerprint: string;
    dataset_name: string;
    job_name?: string;
}) => api.post<ExternalResultImport>('/api/jobs/imports/external', payload);

export const fetchExternalImport = (importId: string) => api.get<ExternalResultImport>(
    `/api/jobs/imports/external/${importId}`,
);

export const materializeExactStructure = async (source: StructureSourceSelection): Promise<StructureMaterialization> =>
    (await api.post<StructureMaterialization>('/api/files/materialize-structure', source)).data;

export const fetchJobStructureSources = async (params?: {
    model_id?: string;
    search?: string;
    limit?: number;
    offset?: number;
}): Promise<JobStructureSourcesResponse> =>
    (await api.get<JobStructureSourcesResponse>('/api/jobs/structure-sources', { params })).data;

export const fetchJobStructureSourceItems = async (
    jobId: string,
    params?: {
        limit?: number;
        offset?: number;
        sort_by?: string;
        sort_desc?: boolean;
    },
): Promise<JobStructureSourceItemsResponse> =>
    (await api.get<JobStructureSourceItemsResponse>(`/api/jobs/${encodeURIComponent(jobId)}/structure-sources`, { params })).data;

/** Materialize a selected structure through the existing upload authority. */
export const materializeStructureTarget = async (
    target: { path?: string; file?: File; url?: string; name: string },
    destination: string,
): Promise<string> => {
    if (target.path && !target.file) return target.path;
    let file = target.file;
    if (!file && target.url) {
        const response = await fetch(target.url);
        if (!response.ok) throw new Error(`Failed to load selected structure (${response.status})`);
        const name = target.name.replace(/[^\w.-]+/g, '_') || 'structure';
        file = new File([await response.blob()], /\.(pdb|cif|mmcif)$/i.test(name) ? name : `${name}.pdb`);
    }
    if (!file) throw new Error('The selected structure has no available file or canonical path.');
    // Generic upload is exclusive-create; keep the selected bytes and format,
    // but use a fresh basename rather than a shared/guessed destination file.
    const basename = file.name.replace(/[^A-Za-z0-9_.-]/g, '_');
    const dot = basename.lastIndexOf('.');
    const stem = dot > 0 ? basename.slice(0, dot) : basename;
    const suffix = dot > 0 ? basename.slice(dot) : '.pdb';
    const upload = new File([file], `${stem}-${crypto.randomUUID()}${suffix}`, { type: file.type });
    return (await uploadFile(destination, upload)).data.path;
};

export interface ExtractChainResult {
    success: boolean;
    input_path: string;
    output_path: string;
    chain_extracted: string;
    atom_count: number;
    renamed_to: string | null;
}

export const extractChain = async (
    inputPath: string,
    chainId: string,
    renameTo?: string,
    modelNumber?: number
): Promise<{ data: ExtractChainResult }> => {
    const formData = new FormData();
    formData.append('input_path', inputPath);
    formData.append('chain_id', chainId);
    if (renameTo) {
        formData.append('rename_to', renameTo);
    }
    if (modelNumber != null) {
        formData.append('model_number', String(modelNumber));
    }
    return api.post<ExtractChainResult>('/api/files/extract-chain', formData, {
        headers: {
            'Content-Type': 'multipart/form-data',
        },
    });
};

/** Advisory PyTorch Frustratometer bound strictly to selected Designs and parent Job. */
export const analyzeLoopCandidates = async (jobId: string, designIds: string[], options: {
    execution_target_id?: string | null;
    launch_context_id?: string | null;
    settings?: import('../frustratometerApi').FrustratometerSettings;
    idempotency_key?: string | null;
} = {}) => {
    const { analyzeFrustratometerLoopCandidates } = await import('../frustratometerApi');
    const result = await analyzeFrustratometerLoopCandidates({
        source_job_id: jobId,
        design_ids: designIds,
        settings: options.settings,
        execution_target_id: options.execution_target_id,
        launch_context_id: options.launch_context_id,
        idempotency_key: options.idempotency_key,
    });
    const launched = result.launched_jobs ?? result.jobs ?? [];
    const analyses = launched.map((job, idx) => ({
        job_id: job.id,
        design_id: designIds[idx] ?? null,
        candidate: job.name ?? designIds[idx] ?? job.id,
    }));
    return {
        data: {
            loop_job_id: jobId,
            source_job_id: jobId,
            selected_design_ids: designIds,
            analyses,
        },
    };
};

export const continueProteinLocalReview = (
    jobId: string,
    designIds: string[],
    nameSuffix?: string,
) => {
    const requestBody = {
        design_ids: designIds,
        ...(nameSuffix && nameSuffix.trim() ? { name_suffix: nameSuffix } : {}),
    };
    return api.post<{
        message: string;
        original_job_id: string;
        new_job_id: string;
        new_job_name: string;
        resume_from_stage: string;
        resume_stage_mode?: string;
        resume_stage_note?: string;
        preserved_stages: string[];
        applied_overrides?: string[];
    }>(`/api/jobs/${jobId}/continue-protein-local-review`, requestBody);
};

export const fetchDesigns = async (filters: DesignFilters = {}) => {
    const response = await (filters.native || filters.design_ids?.length
        ? api.post<DesignListResponse>('/api/designs/query', filters)
        : api.get<DesignListResponse>('/api/designs', { params: filters }));
    if (response.data.scientific) response.data.scientific = parseNativeResults(response.data.scientific);
    return response;
};

export const exportNativeResults = (filters: DesignFilters, format: 'csv' | 'json') =>
    api.post<Blob>('/api/designs/query', {...filters, native: filters.native ?? {}, native_output: format}, {responseType: 'blob'});

export const fetchBackboneSummary = (jobId: string, artifactGroup?: string) =>
    api.get<BackboneSummary>(`/api/designs/by-job/${jobId}/backbone-summary`, {
        params: artifactGroup ? { artifact_group: artifactGroup } : undefined,
    });

export const toggleDesignFavorite = (designId: string, isFavorite: boolean) =>
    api.post(`/api/designs/${designId}/favorite`, { is_favorite: isFavorite });

export const downloadDesignPdb = (designId: string, document?: DesignDocumentSelection) => {
    const query = new URLSearchParams();
    if (document?.artifact_id !== undefined) query.set('artifact_id', document.artifact_id);
    if (document?.target_state !== undefined) query.set('target_state', document.target_state);
    return `/api/designs/${designId}/pdb${query.size ? `?${query}` : ''}`;
};

export interface ResidueMetrics {
    schema_name?: string;
    design_id: string;
    design_name: string;
    residue_numbers: number[];
    plddt: number[];
    length: number;
}

export const fetchDesignResidueMetrics = (designId: string, document?: DesignDocumentSelection, signal?: AbortSignal) =>
    api.get<ResidueMetrics>(`/api/designs/${designId}/residue-metrics`, { params: document, signal });

export const fetchDesignNormalizedMetrics = (designId: string, namespace?: string, signal?: AbortSignal) =>
    api.get<DesignNormalizedMetricsResponse>(`/api/designs/${encodeURIComponent(designId)}/metrics`, {
        params: namespace ? { namespace } : undefined,
        signal,
    });

export const fetchJobNormalizedMetrics = (jobId: string, namespace?: string, signal?: AbortSignal) =>
    api.get<JobNormalizedMetricsResponse>(`/api/designs/by-job/${encodeURIComponent(jobId)}/metrics`, {
        params: namespace ? { namespace } : undefined,
        signal,
    });

export interface ChainMetric {
    type: 'protein' | 'dna' | 'rna' | 'ligand' | 'unknown';
    length: number;
    avg_plddt: number | null;
    plddt: number[];
    residue_numbers: number[];
}

export interface FampnnPsceChainMetric {
    type: 'protein';
    length: number;
    avg_psce: number | null;
    max_psce: number | null;
    min_psce: number | null;
    residue_numbers: number[];
    residue_names: string[];
    psce: number[];
}

export interface FampnnPsceProfile {
    design_id: string;
    design_name: string;
    metric_kind: 'fampnn_psce';
    direction: 'lower_is_better';
    status?: 'ok' | 'unavailable';
    reason?: string;
    policy?: { version: number; chain_id: string; ignore_cbeta: boolean } | null;
    scope: string | null;
    ignore_cbeta: boolean | null;
    chains: Record<string, FampnnPsceChainMetric>;
}

export const fetchChainMetrics = (designId: string, document?: DesignDocumentSelection, signal?: AbortSignal) =>
    api.get<unknown>(`/api/designs/${designId}/chain-metrics`, { params: document, signal });
