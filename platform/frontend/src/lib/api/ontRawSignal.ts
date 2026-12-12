import { api } from './http';
import { apiData } from './httpInternal';
import type { OntExternalPod5Candidate, OntExternalPod5Registration, OntInstrumentRunListOptions, OntRawSignalCapabilities, OntRawSignalPreference, OntRawSignalWaveform, OntRunGeneration, OntRunSummary } from './ont';

export const fetchOntInstrumentRuns = (limit = 100, options: OntInstrumentRunListOptions = {}) =>
    apiData(api.get<OntRunSummary[]>('/api/ont/runs', {
        params: {
            limit,
            ...(options.offset ? { offset: options.offset } : {}),
            ...(options.experimentGroup !== undefined ? { experiment_group: options.experimentGroup } : {}),
        },
    }));

export const fetchOntInstrumentRunGeneration = (runId: string, observedGeneration: number) =>
    apiData(api.get<OntRunGeneration>(
        `/api/ont/runs/${encodeURIComponent(runId)}/generations/${encodeURIComponent(String(observedGeneration))}`,
    ));

export const fetchOntExternalPod5Candidates = () =>
    apiData(api.get<{ candidates: OntExternalPod5Candidate[] }>(
        '/api/ont/raw-signal/external-pod5-candidates',
    ));

export const importOntRawSignalUpload = (request: {
    file_path: string;
    format: 'pod5' | 'slow5' | 'blow5';
    index_file_path: string | null;
    experiment_group: string;
    sample_id: string | null;
}) => apiData(api.post<OntExternalPod5Registration>('/api/ont/raw-signal/import', request));

export const registerOntExternalPod5Candidate = (
    candidateId: string,
    experimentGroup: string,
    sampleId?: string,
) => apiData(api.post<OntExternalPod5Registration>(
    '/api/ont/raw-signal/external-pod5-candidates/register',
    {
        candidate_id: candidateId,
        experiment_group: experimentGroup,
        sample_id: sampleId || null,
    },
));

export const fetchOntRawSignalCapabilities = (
    runId: string,
    observedGeneration: number,
    representationPreference: OntRawSignalPreference,
) => apiData(api.get<OntRawSignalCapabilities>(
    `/api/ont/runs/${encodeURIComponent(runId)}/generations/${encodeURIComponent(String(observedGeneration))}/raw-signal`,
    { params: { representation_preference: representationPreference } },
));

export const requestOntRawSignalWaveform = (
    runId: string,
    observedGeneration: number,
    representationId: string,
    readId: string,
) => apiData(api.post<OntRawSignalWaveform>(
    `/api/ont/runs/${encodeURIComponent(runId)}/generations/${encodeURIComponent(String(observedGeneration))}/raw-signal/waveforms`,
    { representation_id: representationId, read_id: readId },
));

export const fetchOntRawSignalWaveform = (lookupId: string) =>
    apiData(api.get<OntRawSignalWaveform>(`/api/ont/raw-signal/waveforms/${encodeURIComponent(lookupId)}`));

export interface OntRawSignalSource {
    run_id: string;
    observed_generation: number;
    origin: 'sequenced' | 'imported';
    name: string;
    status: string;
    created_at: string;
    source: { representation_id: string; format: 'pod5' | 'slow5' | 'blow5'; bytes: number; removed: boolean } | null;
    /** `readable` is false when the BLOW5 files no longer match what BMS recorded, so nothing new can be read from them. */
    blow5: { representation_id: string; read_count: number | null; readable: boolean } | null;
    conversion: { job_id: string; state: string; reason_code: string } | null;
    /** Newest move-tagged basecalls registered against this signal; squiggle views are built from them. */
    basecalls: { move_source_id: string; state: string; reason_code: string; basecall_model_id: string | null; read_count: number | null; external: boolean } | null;
    results: Array<{ job_id: string; name: string; created_at: string | null; signal_workbench: boolean }>;
}

/** Runs and imported files of one Project that hold raw signal. */
export const fetchOntRawSignalSources = (experimentGroup: string) =>
    apiData(api.get<{ sources: OntRawSignalSource[] }>('/api/ont/raw-signal/sources', { params: { experiment_group: experimentGroup } }));

export interface OntRawSignalReadPage {
    representation_id: string;
    total: number;
    matched: number;
    offset: number;
    read_ids: string[];
}

/** Read IDs in one ready indexed BLOW5, sorted and paged; `query` matches any part of the ID. */
export const fetchOntRawSignalReads = (
    runId: string, observedGeneration: number, representationId: string,
    options: { offset?: number; limit?: number; query?: string } = {},
) => apiData(api.get<OntRawSignalReadPage>(
    `/api/ont/runs/${encodeURIComponent(runId)}/generations/${observedGeneration}/raw-signal/${encodeURIComponent(representationId)}/reads`,
    { params: { offset: options.offset ?? 0, limit: options.limit ?? 50, ...(options.query ? { q: options.query } : {}) } },
));

export interface OntRawSignalOpenedRead {
    lookup_id: string;
    representation_id: string;
    read_id: string;
    state: OntRawSignalWaveform['state'];
    sample_count: number | null;
}

/** Reads whose waveform was already opened for this file, newest first. */
export const fetchOntRawSignalOpenedReads = (runId: string, observedGeneration: number) =>
    apiData(api.get<{ lookups: OntRawSignalOpenedRead[] }>(
        `/api/ont/runs/${encodeURIComponent(runId)}/generations/${observedGeneration}/raw-signal/waveform-lookups`,
    ));

export interface OntBasecallDeviceOptions {
    default: string;
    cuda_available: boolean | null;
    options: Array<{ value: string; label: string }>;
}

export const fetchOntBasecallDevices = (executionTargetId: string | null = null) =>
    apiData(api.get<OntBasecallDeviceOptions>('/api/ont/ngs/basecall-devices', { params: { execution_target_id: executionTargetId || undefined } }));

export type OntRawSignalRetentionPolicy = 'pod5_and_blow5' | 'blow5_only';

export interface OntRawSignalRetentionSettings {
    policy: OntRawSignalRetentionPolicy;
    remove_pod5_after_verified_blow5: boolean;
    installation_default: string;
}

export const fetchOntRawSignalRetention = () =>
    apiData(api.get<OntRawSignalRetentionSettings>('/api/ont/raw-signal/retention'));

export const saveOntRawSignalRetention = (policy: OntRawSignalRetentionPolicy) =>
    apiData(api.put<OntRawSignalRetentionSettings>('/api/ont/raw-signal/retention', { policy }));

export interface OntPod5RestoreStatus {
    representation_id: string;
    state: 'not_requested' | 'running' | 'ready' | 'failed';
    directory?: string;
    restored_read_count?: number;
    expected_read_count?: number | null;
    error?: string;
}

const ontPod5RestorePath = (runId: string, generation: number, representationId: string) =>
    `/api/ont/runs/${encodeURIComponent(runId)}/generations/${generation}/raw-signal/${encodeURIComponent(representationId)}/restore-pod5`;

export const requestOntPod5Restore = (runId: string, generation: number, representationId: string) =>
    apiData(api.post<OntPod5RestoreStatus>(ontPod5RestorePath(runId, generation, representationId)));

export const fetchOntPod5Restore = (runId: string, generation: number, representationId: string) =>
    apiData(api.get<OntPod5RestoreStatus>(ontPod5RestorePath(runId, generation, representationId)));

export const requestOntBlow5Preparation = (
    runId: string,
    observedGeneration: number,
    sourceRepresentationId: string,
    representationPreference: 'auto' | 'blow5' = 'auto',
) => apiData(api.post<{
    job_id: string;
    state: string;
    reason_code: string;
    profile_id: string;
}>(`/api/ont/runs/${encodeURIComponent(runId)}/generations/${encodeURIComponent(String(observedGeneration))}/raw-signal/derive-blow5`, {
    source_representation_id: sourceRepresentationId,
    consumer_id: 'ont-instrument-panel',
    representation_preference: representationPreference,
}));
