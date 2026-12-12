import type { SpatialVolumeDescriptorV1, VolumeRegistrationV1, VolumeSegmentationV1 } from '../../structureViewer/contracts/spatialVolumes';
import type { ViewerSnapshotV2 } from '../../structureViewer/contracts/m6Reproducibility';
import { api } from './http';
import { assertLocalOnlySubmission, submitPreparedJobAction } from './jobs';
import type { Job } from './typesJobs';

export interface BoltzApiStructureRequest {
    name: string;
    client_request_id: string;
    model: 'boltz-2.1';
    sequence: string;
    primary_chain_id: string;
    complex_components: Array<Record<string, unknown>>;
    num_samples: number;
    use_msa: boolean;
}

export interface BoltzApiEstimateResponse {
    model: string;
    provider_input: Record<string, unknown>;
    estimate: Record<string, unknown>;
    estimate_fingerprint: string;
}

export type BoltzApiEntityType = 'protein' | 'dna' | 'rna' | 'ligand_ccd' | 'ligand_smiles';

export type BoltzApiUpdateCheckStatus =
    | 'current'
    | 'update_available'
    | 'unavailable'
    | 'unavailable_pending_official_feed_verification';

export interface BoltzApiProviderCapabilities {
    contract_version: 'bms.boltz_api.capabilities.v1';
    entities: {
        status: 'supported';
        types: BoltzApiEntityType[];
    };
    msa: {
        status: 'supported';
        provider_default: 'omit';
        disable_value: { type: 'empty' };
    };
    num_samples: {
        status: 'supported';
        minimum: number;
        maximum: number;
    };
    templates: {
        status: 'unavailable_pending_schema_verification';
    };
    unsupported_local_controls: {
        diffusion_sampling_steps: 'unsupported';
        recycling_steps: 'unsupported';
        potentials: 'unsupported';
        denoiser_chunking: 'unsupported';
        gpu_pinning: 'unsupported';
        parallelism: 'unsupported';
        oom_retry: 'unsupported';
        conditioning: 'unsupported';
    };
}

export interface BoltzApiCliUpdateStatus {
    check_status: BoltzApiUpdateCheckStatus;
    installed_version: string | null;
    latest_version: string | null;
    source: 'boltz_api_static_cli';
    release_feed_url: string | null;
    release_url: string | null;
    checked_at: string | null;
}

export interface BoltzApiProviderStatus {
    available: boolean;
    cli_available: boolean;
    credential_configured: boolean;
    model: string;
    message: string;
    capabilities: BoltzApiProviderCapabilities;
    cli_update: BoltzApiCliUpdateStatus;
}

export const fetchBoltzApiProviderStatus = () => (
    api.get<BoltzApiProviderStatus>('/api/jobs/boltz-api/status')
);

export const estimateBoltzApiJob = (payload: BoltzApiStructureRequest) => (
    api.post<BoltzApiEstimateResponse>('/api/jobs/boltz-api/estimate', payload)
);

export const submitBoltzApiJob = (
    payload: BoltzApiStructureRequest & { approved_estimate_fingerprint: string },
) => {
    assertLocalOnlySubmission('Boltz API');
    return api.post<Job>('/api/jobs/boltz-api', payload);
};

export interface BoltzGenPreviewResponse {
    yaml_text: string;
    scaffold_specs: Array<Record<string, UntypedApiValue>>;
    resolved_params: Record<string, UntypedApiValue>;
    notes: string[];
    check_ok: boolean;
    check_stdout?: string | null;
    check_stderr?: string | null;
}

export const previewBoltzGenDesignSpec = (payload: {
    params: Record<string, UntypedApiValue>;
    validate?: boolean;
}) => api.post<BoltzGenPreviewResponse>('/api/boltzgen/preview', payload);

export type AntibodyIterationAction =
    | 'validate_boltz2'
    | 'validate_protenix'
    | 'validate_opendde'
    | 'ppiflow_backbone_refine'
    | 'ppiflow_maturation'
    | 'fampnn_redesign'
    | 'pytorch_frustratometer'
    | 'cdr_indel_round'
    | 'mutation_seeded_refinement'
    | 'ui_refinement';

export interface AntibodyCdrIndelConfig {
    loop_ids: string[];
    variants_per_design: number;
    allow_insertions: boolean;
    allow_deletions: boolean;
    indel_sizes: number[];
    indel_probability: number;
    allowed_aas?: string[];
    blocked_aas?: string[];
    predictor: 'protenix' | 'opendde' | 'boltz2' | 'esmfold2';
    msa_provider: 'local' | 'colabfold_api' | 'neurosnap_api';
}

export interface LaunchAntibodyIterationRequest {
    source_job_id: string;
    design_ids: string[];
    review_filter_set_id?: string;
    action: AntibodyIterationAction;
    name_suffix?: string;
    param_overrides?: Record<string, unknown>;
    frustratometer_settings?: import('../frustratometerApi').FrustratometerSettings;
    cdr_indel_config?: AntibodyCdrIndelConfig;
    manual_mutagenesis_config?: ManualMutagenesisConfig;
}

export interface LaunchAntibodyIterationResponse {
    message: string;
    action: AntibodyIterationAction;
    source_job_id: string;
    root_job_id: string;
    selection_dir: string;
    selected_design_count: number;
    launched_job: Job;
    launched_jobs: Job[];
    fanout_id?: string | null;
}

export const launchAntibodyIteration = (request: LaunchAntibodyIterationRequest) =>
    submitPreparedJobAction(() => api.post<LaunchAntibodyIterationResponse>('/api/jobs/antibody-iteration/from-designs', request));

export interface ManualMutagenesisConfig {
    chain_id?: string;
    mutation_sets: string[];
    predictor: 'protenix' | 'opendde' | 'boltz2' | 'esmfold2';
    msa_provider: 'local' | 'colabfold_api' | 'neurosnap_api';
}

export interface LaunchManualMutagenesisRequest {
    source_job_id: string;
    design_ids: string[];
    review_filter_set_id?: string;
    config: ManualMutagenesisConfig;
    name_suffix?: string;
    param_overrides?: Record<string, unknown>;
}

export interface LaunchManualMutagenesisResponse {
    message: string;
    source_job_id: string;
    selected_design_count: number;
    variant_count: number;
    launched_job: Job;
}

export const launchManualMutagenesis = (request: LaunchManualMutagenesisRequest) =>
    submitPreparedJobAction(() => api.post<LaunchManualMutagenesisResponse>('/api/jobs/mutagenesis/from-designs', request));

export interface UserSequence {
    id: string;
    name: string;
    sequence: string;
    description: string | null;
    length: number;
    organism: string | null;
    uniprot_id: string | null;
    ncbi_id: string | null;
    is_preset: boolean;
    created_at: string;
    updated_at: string | null;
}

export interface UserSequenceCreate {
    name: string;
    sequence: string;
    description?: string;
    organism?: string;
    uniprot_id?: string;
    ncbi_id?: string;
}

export const fetchUserSequences = (search?: string) =>
    api.get<UserSequence[]>('/api/user-sequences', { params: { search } });

export const fetchUserSequence = (id: string) =>
    api.get<UserSequence>(`/api/user-sequences/${encodeURIComponent(id)}`);

export const createUserSequence = (data: UserSequenceCreate) =>
    api.post<UserSequence>('/api/user-sequences', data);

export const updateUserSequence = (id: string, data: Partial<UserSequenceCreate>) =>
    api.put<UserSequence>(`/api/user-sequences/${id}`, data);

export const deleteUserSequence = (id: string) =>
    api.delete(`/api/user-sequences/${id}`);

export interface UserTemplate {
    id: string;
    name: string;
    description: string | null;
    icon: string;
    color: string;
    base_template_id: string | null;
    model_id: string | null;
    mode: string | null;
    params: Record<string, UntypedApiValue>;
    created_at: string;
    updated_at: string | null;
}

export interface UserTemplateCreate {
    name: string;
    description?: string;
    icon?: string;
    color?: string;
    base_template_id?: string | null;
    model_id?: string | null;
    mode?: string;
    params: Record<string, UntypedApiValue>;
}

export const fetchUserTemplates = (search?: string, model_id?: string, mode?: string, exclude_mode?: string) =>
    api.get<UserTemplate[]>('/api/user-templates', { params: { search, model_id, mode, exclude_mode } });

export const fetchUserTemplate = (id: string) =>
    api.get<UserTemplate>(`/api/user-templates/${encodeURIComponent(id)}`);

export const createUserTemplate = (data: UserTemplateCreate) =>
    api.post<UserTemplate>('/api/user-templates', data);

export const updateUserTemplate = (id: string, data: Partial<UserTemplateCreate>) =>
    api.put<UserTemplate>(`/api/user-templates/${id}`, data);

export const deleteUserTemplate = (id: string) =>
    api.delete(`/api/user-templates/${id}`);

export interface SmilesConvertRequest {
    sequence: string;
    sequence_type: 'peptide' | 'dna' | 'rna' | 'ntp';
}

export interface SmilesConvertResponse {
    smiles: string;
    sequence: string;
    sequence_type: string;
    length: number;
    notes?: string;
}

export const convertToSmiles = (data: SmilesConvertRequest) =>
    api.post<SmilesConvertResponse>('/api/smiles/convert', data);

export const getNtpLibrary = () =>
    api.get('/api/smiles/ntp-library');

export interface Generate3DRequest {
    smiles: string;
    name: string;
    energy_minimize?: boolean;
    output_format?: 'pdb' | 'sdf';
}

export interface Generate3DResponse {
    success: boolean;
    pdb_block?: string;
    file_path?: string;
    smiles: string;
    name: string;
    num_atoms: number;
    energy?: number;
    error?: string;
}

export const generate3DConformer = (data: Generate3DRequest) =>
    api.post<Generate3DResponse>('/api/smiles/generate-3d', data);

export const generateNTP3D = (ntpName: string) =>
    api.get<Generate3DResponse>(`/api/smiles/generate-3d/ntp/${ntpName}`);

export interface ViewerVolumeInventoryV1 {
    readonly schema: 'bms.viewer.volume-list.v1';
    readonly jobId: string;
    readonly volumes: readonly SpatialVolumeDescriptorV1[];
    readonly segmentations: readonly VolumeSegmentationV1[];
    readonly registrations: readonly VolumeRegistrationV1[];
}

export interface ViewerSnapshotRecordV2 {
    readonly schema: 'bms.viewer.snapshot-record.v2';
    readonly snapshotId: string;
    readonly jobId: string;
    readonly label: string;
    readonly createdBy: string;
    readonly createdAt: string;
    readonly schemaVersion: 2;
    readonly snapshotSha256: string;
    readonly snapshot?: ViewerSnapshotV2;
}

export const fetchViewerVolumes = (jobId: string) =>
    api.get<ViewerVolumeInventoryV1>(`/api/jobs/${encodeURIComponent(jobId)}/viewer/volumes`);

export const viewerArtifactContentUrl = (jobId: string, artifactId: string): string =>
    `/api/jobs/${encodeURIComponent(jobId)}/viewer/artifacts/${encodeURIComponent(artifactId)}/content`;

export const fetchViewerSnapshots = (jobId: string) =>
    api.get<{ schema: 'bms.viewer.snapshot-list.v2'; jobId: string; snapshots: ViewerSnapshotRecordV2[]; nextCursor: string | null }>(
        `/api/jobs/${encodeURIComponent(jobId)}/viewer/snapshots`,
    );

export const fetchViewerSnapshot = (jobId: string, snapshotId: string) =>
    api.get<ViewerSnapshotRecordV2>(
        `/api/jobs/${encodeURIComponent(jobId)}/viewer/snapshots/${encodeURIComponent(snapshotId)}`,
    );

export const createViewerSnapshot = (
    jobId: string,
    label: string,
    snapshot: ViewerSnapshotV2,
    snapshotSha256: string,
) => api.post<ViewerSnapshotRecordV2>(`/api/jobs/${encodeURIComponent(jobId)}/viewer/snapshots`, {
    schema: 'bms.viewer.snapshot-create.v2', label, snapshot, snapshotSha256,
});

export const deleteViewerSnapshot = (jobId: string, snapshotId: string) =>
    api.delete(`/api/jobs/${encodeURIComponent(jobId)}/viewer/snapshots/${encodeURIComponent(snapshotId)}`);
