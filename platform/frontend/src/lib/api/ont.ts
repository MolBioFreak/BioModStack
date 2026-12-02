import { api } from './http';

export interface OntFlowCellInfo {
    present: boolean;
}

export interface OntLiveDevice {
    position: string;
    device_type: 'mk1d';
    state?: string | null;
    running: boolean;
    available_for_run: boolean;
    flow_cell: OntFlowCellInfo;
    fake_or_demo_device: false;
}

export interface OntDeviceStatus {
    implementation_status: string;
    live_devices: OntLiveDevice[];
    fake_or_demo_devices: false;
    message?: string;
}

export interface OntRunEvent {
    id: string;
    event_type: string;
    status: string;
    observed_at: string;
    observed_generation: number;
}

export interface OntInstrumentRun {
    id: string;
    position: string;
    status: string;
    observed_generation: number;
    sample_id?: string | null;
    experiment_group?: string | null;
    handoff_ready: boolean;
    output_summary: Record<'fastq' | 'pod5' | 'bam', number>;
    events: OntRunEvent[];
    fake_or_demo_devices: false;
}

export interface OntBasecallingChoice {
    quality: string;
    default: boolean;
    default_min_qscore: number | null;
    modified_bases: Array<{ id: string; canonical_base: string | null; context: string | null }>;
}

export interface OntProtocolOption {
    option_id: string;
    option_receipt_id: string;
    expires_at: string;
    protocol_label: string;
    basecalling_enabled: boolean;
    basecalling_choices?: OntBasecallingChoice[];
    output_policy_id: string;
    output_policy_label: string;
}

export interface OntProtocolOptions {
    position: string;
    can_start: boolean;
    blockers: string[];
    flow_cell_present: boolean;
    kit?: string | null;
    available_kits?: string[];
    run_hours?: number;
    options: OntProtocolOption[];
    fake_or_demo_devices: false;
}

export const fetchOntDeviceStatus = () =>
    api.get<OntDeviceStatus>('/api/ont/devices/status');

export interface OntMk1dReconnectResponse {
    action: 'manual_mk1d_reconnect';
    receipt: {
        receipt_id: string;
        status: 'completed' | 'failed' | 'blocked' | 'busy';
        minknow: string;
        host_agent_recreate: string;
        host_agent_health: string;
    };
    device_status_observed: boolean;
    connected: boolean;
}

export const requestMk1dReconnect = () =>
    api.post<OntMk1dReconnectResponse>('/api/ont/devices/reconnect', { confirm_reconnect: true });

export const fetchOntProtocolOptions = (position: string, selection: { kit?: string; run_hours?: number } = {}) =>
    api.get<OntProtocolOptions>(`/api/ont/positions/${encodeURIComponent(position)}/protocol-options`, {
        params: { kit: selection.kit || undefined, run_hours: selection.run_hours },
    });

export const createOntRunIntent = (position: string, payload: {
    option_id: string;
    option_receipt_id: string;
    sample_id?: string;
    experiment_group?: string;
    barcode_samples?: Array<{ barcode: string; alias: string }>;
    basecalling?: { quality?: string; modified_bases?: string[]; min_qscore?: number };
    adaptive_sampling?: { mode: 'enrich' | 'deplete' | 'barcode_balance'; reference_path?: string; bed_path?: string };
}) => api.post<OntInstrumentRun>(`/api/ont/positions/${encodeURIComponent(position)}/run-intents`, payload);

export interface OntBarcodeBasecallHandoff {
    run_id: string;
    pod5_dir: string;
    barcode_kit: string | null;
    barcode_samples: Array<{ barcode: string; alias: string }>;
    sample_sheet: string | null;
}

/** A finished run's POD5 folder, barcoding kit and sample names, ready for the ONT form. */
export const requestOntBarcodeBasecallHandoff = (runId: string) =>
    api.post<OntBarcodeBasecallHandoff>(`/api/ont/runs/${encodeURIComponent(runId)}/handoff/barcode-basecall`, {});

export const startOntRunIntent = (runId: string, payload: { confirm_start: boolean; intent_generation: number }) =>
    api.post<OntInstrumentRun>(`/api/ont/runs/${encodeURIComponent(runId)}/start`, payload);

export const stopOntInstrumentRun = (runId: string) =>
    api.post<OntInstrumentRun>(`/api/ont/runs/${encodeURIComponent(runId)}/stop`, { confirm_stop: true });

export interface OntRunLiveYield {
    read_count: number;
    basecalled_pass_read_count: number;
    basecalled_fail_read_count: number;
    basecalled_pass_bases: number;
    basecalled_fail_bases: number;
    estimated_selected_bases: number;
}

export interface OntRunLiveActivity {
    start_seconds: number;
    sequencing: number;
    pore: number;
    recovering: number;
    inactive: number;
    unclassified: number;
}

export type OntRunLiveCumulative = OntRunLiveYield & { seconds: number };

export interface OntRunLiveReadLengths {
    n50: number;
    buckets: Array<{ start: number; end: number; value: number; rejected?: number }>;
}

export interface OntRunLive {
    run_id: string;
    status: string;
    available: boolean;
    basecalling_enabled?: boolean;
    fraction_basecalled?: number | null;
    fraction_skipped?: number | null;
    acquisition_count?: number | null;
    barcoding_enabled?: boolean;
    barcodes_available?: boolean;
    channel_count?: number | null;
    totals?: OntRunLiveYield;
    barcodes?: Array<OntRunLiveYield & { barcode: string; alias: string | null }>;
    channels?: { sequencing_fraction: number; open_pore_fraction: number; other_fraction: number } | null;
    charts?: {
        pore_activity: OntRunLiveActivity[];
        cumulative: OntRunLiveCumulative[];
        read_lengths: OntRunLiveReadLengths | null;
    };
}

/** Live reads, basecalled yield and per-barcode output MinKNOW reports for a run. Read-only. */
export const fetchOntInstrumentRunLive = (runId: string) =>
    api.get<OntRunLive>(`/api/ont/runs/${encodeURIComponent(runId)}/live`);

export const fetchOntInstrumentRun = (runId: string) =>
    api.get<OntInstrumentRun>(`/api/ont/runs/${encodeURIComponent(runId)}`);

export interface OntRunSummary {
    run_id: string;
    position_id: string;
    can_stop?: boolean;
    status: 'armed' | 'starting' | 'running' | 'stopping' | 'stopped' | 'completed' | 'failed' | 'unknown';
    observed_at: string;
    observed_generation: number;
    created_at: string;
    sample_id: string | null;
    experiment_group: string | null;
    output_counts: { fastq: number; pod5: number; bam: number };
    terminal_manifest_sha256: string | null;
    reopen_destination: {
        surface: 'ont-instrument-run-generation';
        params: { run_id: string; observed_generation: number };
    };
}

export interface OntRunGeneration extends OntRunSummary {
    event_id: string;
    event_type: string;
}

export type OntRawSignalPreference = 'auto' | 'pod5' | 'blow5';

export type OntRawSignalReadiness = 'ready' | 'preparable' | 'unavailable';

export interface OntRawSignalMode {
    state: OntRawSignalReadiness;
    reason_code: string;
    representation_id: string | null;
}

export interface OntRawSignalRepresentation {
    representation_id: string;
    run_id: string;
    observed_generation: number;
    role: 'source' | 'derived';
    source_kind: string;
    format: 'pod5' | 'slow5' | 'blow5';
    source_fidelity: string;
    state: OntRawSignalReadiness;
    reason_code: string;
    manifest_sha256: string;
    source_removed?: boolean;
    artifact_count: number;
    artifacts: Array<{
        artifact_id?: string;
        kind?: string;
        bytes?: number;
        sha256?: string;
        partition_fingerprint?: string;
        read_count?: number;
    }>;
    read_count: number | null;
    profile_id: string | null;
    compression: Record<string, unknown>;
    parent_representation_ids: string[];
    parent_manifest_sha256s: string[];
    runtime_identity: Record<string, unknown>;
    validation_receipts: {
        adjacent_index?: boolean;
        semantic?: {
            status?: string;
            mapping_contract?: string;
            signal_samples?: string;
            read_count?: number;
            partition_count?: number;
            indexed_lookup_count?: number;
            duplicate_read_ids?: number;
            total_signal_samples_compared?: number;
            routing_sha256?: string;
            partition_counts?: Record<string, number>;
        };
        [key: string]: unknown;
    };
    published_at: string | null;
    created_at: string;
    validation: {
        source_identity_closed: boolean;
        adjacent_index_validated: boolean;
        semantic_contract_validated: boolean;
    };
}

export interface OntRawSignalCapabilities {
    run_id: string;
    observed_generation: number;
    representation_preference: OntRawSignalPreference;
    selected_representation_id: string | null;
    selected_format: 'pod5' | 'blow5' | null;
    selection_reason_code: string;
    representations: OntRawSignalRepresentation[];
    modes: Record<'pod5_direct' | 'blow5_indexed' | 'raw_waveform' | 'signal_to_read' | 'signal_to_reference' | 'signal_pileup' | 'igv', OntRawSignalMode>;
}

export interface OntRawSignalWaveform {
    lookup_id: string;
    run_id: string;
    observed_generation: number;
    representation_id: string;
    read_id: string;
    state: 'requested' | 'running' | 'ready' | 'failed';
    reason_code: string;
    sample_count: number | null;
    samples: number[] | null;
}

export interface OntExternalPod5Candidate {
    candidate_id: string;
    display_name: string;
    size_bytes: number;
    modified_at_ns: number;
}

export interface OntExternalPod5Registration {
    run_id: string;
    observed_generation: number;
    representation: OntRawSignalRepresentation;
    already_registered: boolean;
}

export interface OntInstrumentRunListOptions {
    /** Exact Project (experiment_group) id; filtered server-side before paging. */
    experimentGroup?: string;
    offset?: number;
}
