import type { OntRunUntilCriteria } from './ontParityTypes';

export type OntDeviceType =
    | 'mk1d'
    | 'mk1b'
    | 'mk1c'
    | 'gridion'
    | 'promethion'
    | 'p2_solo'
    | 'p2_integrated'
    | 'pebble'
    | 'unknown'
    | (string & {});

export interface OntSupportedDeviceType {
    id: string;
    display_name: string;
    requires_minknow: boolean;
    primary: boolean;
}

export interface OntHostInfo {
    minknow_version?: string | null;
    bream_version?: string | null;
    basecaller_version?: string | null;
    protocol_configuration_version?: string | null;
    live_basecalling_supported?: boolean;
    adaptive_sampling_supported?: boolean;
    host_device?: string | null;
    can_basecall?: string | null;
    can_connect_to_usb_device?: string | null;
    basecalling_hardware?: { is_gpu: boolean; gpus: string[] } | null;
    basecaller_api_port?: number | null;
}

export interface OntDiskSpace {
    bytes_available: number;
    bytes_capacity: number;
    bytes_used: number;
    recommended_for_stopping: boolean;
    recommended_for_alert: boolean;
}

export interface OntFlowCellInfo {
    present: boolean;
    is_ctc?: boolean;
    has_adapter?: boolean;
    adapter_id?: string | null;
    flow_cell_id?: string | null;
    user_specified_flow_cell_id?: string | null;
    product_code?: string | null;
    user_specified_product_code?: string | null;
    sample_rate?: number | null;
    channel_count?: number | null;
    wells_per_channel?: number | null;
    use_count?: number | null;
    use_count_limit?: number | null;
    barcode_kit?: string | null;
    barcodes?: string[];
    asic_version?: string | null;
}

export interface OntTemperatureInfo {
    current?: number | null;
    target?: number | null;
    heatsink?: number | null;
    asic?: number | null;
    can_set_temperature?: boolean;
    fan_speed?: number | null;
}

export interface OntFirmwareComponent {
    component: string;
    version: string;
}

export interface OntPqcResult {
    flow_cell_id?: string | null;
    passed: boolean;
    total_pore_count: number;
}

export interface OntHardwareCheckBriefResult {
    status: string;
    failure_reason?: string | null;
}

export interface OntCurrentProtocol {
    run_id: string;
    protocol_id?: string | null;
    purpose?: string | null;
    state?: string | null;
    phase?: string | null;
    can_pause?: boolean;
    can_trigger_mux_scan?: boolean;
    sample_id?: string | null;
    experiment_group?: string | null;
    started_at?: number | null;
    hardware_check_like?: boolean;
    platform_qc_like?: boolean;
    pqc_result?: OntPqcResult | null;
    hardware_check_result?: OntHardwareCheckBriefResult | null;
}

export interface OntLastFlowCellCheck {
    run_id: string;
    flow_cell_id?: string | null;
    product_code?: string | null;
    passed: boolean;
    total_pore_count: number;
    completed_at?: number | null;
}

export interface OntLastHardwareCheck {
    run_id: string;
    status: string;
    overall_result?: boolean | null;
    completed_at?: number | null;
}

export interface OntLiveDevice {
    position: string;
    device_type: OntDeviceType;
    device_id?: string | null;
    is_simulated?: boolean;
    state?: string | null;
    device_state?: string | null;
    flow_cell_connector?: string | null;
    running: boolean;
    available_for_run: boolean;
    protocol_state?: string | null;
    flow_cell: OntFlowCellInfo;
    temperature?: OntTemperatureInfo | null;
    bias_voltage?: number | null;
    firmware_version?: OntFirmwareComponent[];
    current_protocol?: OntCurrentProtocol | null;
    last_flow_cell_check?: OntLastFlowCellCheck | null;
    last_hardware_check?: OntLastHardwareCheck | null;
    fake_or_demo_device: false;
}

export interface OntDeviceStatus {
    owner?: string;
    analysis_owner?: string;
    implementation_status: string;
    supported_device_types?: OntSupportedDeviceType[];
    host_info?: OntHostInfo | null;
    disk_space?: OntDiskSpace | null;
    live_devices: OntLiveDevice[];
    fake_or_demo_devices: false;
    message?: string;
    warnings?: string[];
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
    versions?: string[];
    duplex_supported?: boolean;
    modified_bases: Array<{ id: string; canonical_base: string | null; context: string | null }>;
}

export interface OntKitCatalogEntry {
    id: string;
    filters: string[];
    is_barcoding: boolean;
    expansion_kits: string[];
    barcode_count?: number | null;
}

export interface OntExpansionKitCatalogEntry {
    id: string;
    is_barcoding: boolean;
    barcode_count?: number | null;
}

export interface OntBarcodingKitInfo {
    id: string;
    barcode_count: number;
    barcodes: string[];
    both_ends_supported: boolean;
}

export interface OntAvailableProtocol {
    identifier: string;
    name: string;
    experiment_type: string;
    speed?: number | null;
    sample_rate?: number | null;
}

export interface OntProtocolOption {
    option_id: string;
    option_receipt_id: string;
    expires_at: string;
    protocol_label: string;
    basecalling_enabled: boolean;
    basecalling_choices?: OntBasecallingChoice[];
    barcoding_supported?: boolean;
    barcoding_kits_for_selection?: string[];
    barcode_names?: string[];
    is_flongle?: boolean;
    channel_count?: number | null;
    output_policy_id: string;
    output_policy_label: string;
}

export interface OntProtocolOptions {
    position: string;
    can_start: boolean;
    blockers: string[];
    flow_cell_present: boolean;
    flow_cell?: OntFlowCellInfo;
    basecalling_enabled?: boolean;
    kit?: string | null;
    available_kits?: string[];
    kit_catalog?: OntKitCatalogEntry[];
    expansion_kit_catalog?: OntExpansionKitCatalogEntry[];
    available_barcoding_kits?: OntBarcodingKitInfo[];
    available_protocols?: OntAvailableProtocol[];
    selected_expansion_kits?: string[];
    output_subdirectories?: string[];
    run_hours?: number;
    options: OntProtocolOption[];
    fake_or_demo_devices: false;
}

export type OntBarcodeSampleType =
    | 'test_sample'
    | 'positive_control'
    | 'negative_control'
    | 'no_template_control';

export interface OntBarcodeSampleInput {
    barcode: string;
    alias: string;
    sample_type?: OntBarcodeSampleType;
}

export interface OntRunUntilPayload {
    stop_criteria?: OntRunUntilCriteria;
    pause_criteria?: OntRunUntilCriteria;
}

export interface OntPositionRefreshResponse {
    action: 'refresh';
    detail: string;
    position: OntLiveDevice;
    fake_or_demo_devices: false;
}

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
