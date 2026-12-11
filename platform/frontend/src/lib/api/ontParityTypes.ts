import type { OntPqcResult, OntBarcodeSampleInput, OntRunUntilPayload } from './ont';

export interface OntRunUntilCriteria {
    runtime_seconds?: number;
    estimated_bases?: number;
    passed_basecalled_bases?: number;
    available_pores_percent?: number;
    number_available_pores?: number;
    coverage?: number;
    barcode_coverage?: number;
    bed_coverage?: number;
    bed_barcode_coverage?: number;
    read_count?: number;
    barcode_read_count?: number;
}

export interface OntRunIntentPayload {
    option_id: string;
    option_receipt_id: string;
    sample_id?: string;
    experiment_group?: string;
    pool_output?: boolean;
    barcode_samples?: OntBarcodeSampleInput[];
    basecalling?: {
        enabled?: boolean;
        quality?: string;
        model_version?: string;
        duplex?: boolean;
        modified_bases?: string[];
        min_qscore?: number;
        min_duplex_qscore?: number;
        min_read_length?: number;
        min_bases?: number;
        max_bases?: number;
        estimate_poly_a?: boolean;
    };
    barcoding?: {
        enabled?: boolean;
        kits?: string[];
        trim_barcodes?: boolean;
        barcodes_both_ends?: boolean;
        ignore_unspecified_barcodes?: boolean;
    };
    alignment?: {
        reference_path?: string;
        reference_molbio_sequence_id?: string;
        reference_molbio_revision_id?: string;
        bed_path?: string;
        filter_unaligned?: boolean;
    };
    adaptive_sampling?: {
        mode: 'enrich' | 'deplete' | 'barcode_balance';
        reference_path?: string;
        reference_molbio_sequence_id?: string;
        reference_molbio_revision_id?: string;
        bed_path?: string;
        first_channel?: number;
        last_channel?: number;
        skip_rejected_reads?: boolean;
        barcode_balance_barcodes?: string[];
        barcode_balance_after_seconds?: number;
        barcode_balance_min_percent?: number;
    };
    sequencing?: {
        active_channel_selection?: boolean;
        mux_scan_period?: number;
        pore_reserve?: boolean;
        group_change_period?: number;
        start_bias_voltage?: number;
        simulation_path?: string;
    };
    run_until?: OntRunUntilPayload;
    output?: {
        pod5?: boolean;
        fastq?: boolean;
        fastq_compress?: boolean;
        bam?: boolean;
        bam_only_primary_alignment?: boolean;
        split_files_by_barcode?: boolean;
        split_pod5_files_by_barcode?: boolean;
        pod5_reads_per_file?: number;
        pod5_bases_per_batch?: number;
        pod5_batch_duration?: number;
        fastq_reads_per_file?: number;
        fastq_bases_per_batch?: number;
        fastq_batch_duration?: number;
        bam_reads_per_file?: number;
        bam_bases_per_batch?: number;
        bam_batch_duration?: number;
        generate_bulk_file?: boolean;
        bulk_file_content?: string[];
        output_subdirectory?: string;
    };
    auto_handoff?: OntRunAutoHandoffConfig;
}

export interface OntRunAutoHandoffConfig {
    enabled: boolean;
    mode: 'plasmid_qc' | 'barcode_basecall';
    workflow_preset?: string;
    reference_molbio_sequence_id?: string;
    reference_molbio_revision_id?: string;
    barcode?: string;
}

export interface OntRunAutoHandoffState {
    enabled: boolean;
    mode: 'plasmid_qc' | 'barcode_basecall' | string;
    workflow_preset?: string | null;
    reference_molbio_sequence_id?: string | null;
    reference_molbio_revision_id?: string | null;
    barcode?: string | null;
    status: 'armed' | 'ready' | 'failed' | 'disabled' | string;
    handoff_summary?: Record<string, unknown> | null;
    error?: string | null;
}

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

export interface OntPositionResetResponse {
    action: 'restart';
    position: string;
    accepted: boolean;
    detail: string;
    fake_or_demo_devices: false;
}

export interface OntSimulatedDeviceResponse {
    name: string;
    device_type?: string;
    added?: boolean;
    removed?: boolean;
    fake_or_demo_devices: false;
}

export interface OntFlowCellCheckStartResponse {
    run_id: string;
    position: string;
    flow_cell_id?: string | null;
    product_code?: string | null;
    status: string;
    fake_or_demo_devices: false;
}

export interface OntFlowCellCheckRecord {
    run_id: string;
    flow_cell_id?: string | null;
    product_code?: string | null;
    passed: boolean;
    total_pore_count: number;
    started_at?: number | null;
    completed_at?: number | null;
    state: string;
}

export interface OntFlowCellChecksResponse {
    position: string;
    checks: OntFlowCellCheckRecord[];
    fake_or_demo_devices: false;
}

export interface OntHardwareCheckStartResponse {
    hardware_check_id: string;
    position: string;
    status: string;
    fake_or_demo_devices: false;
}

export interface OntHardwareCheckPositionResult {
    position_id: string;
    device_type: string;
    status: string;
    failure_reason?: string;
    adapter_id?: string | null;
}

export interface OntHardwareCheckRecord {
    hardware_check_id: string;
    state: string;
    progress_percent: number;
    progress_eta_seconds: number;
    overall_result?: boolean | null;
    started_at?: number | null;
    completed_at?: number | null;
    positions: OntHardwareCheckPositionResult[];
}

export interface OntHardwareChecksResponse {
    hardware_checks: OntHardwareCheckRecord[];
    fake_or_demo_devices: false;
}

export interface OntHardwareCheckReportResponse {
    hardware_check_id?: string;
    format?: string;
    content: string;
    fake_or_demo_devices?: false;
}

export interface OntProtocolSelectionParams {
    kit?: string;
    run_hours?: number;
    expansion_kits?: string[];
    protocol_id?: string;
    basecalling_enabled?: boolean;
}

export interface OntReferenceValidationResponse {
    valid: boolean;
    reference: {
        valid: boolean;
        sequence_count: number | null;
        total_length: number | null;
        error: string | null;
    };
    bed: {
        valid: boolean;
        error: string | null;
    } | null;
    molbio_reference?: {
        sequence_id: string;
        revision_id: string | null;
        name: string;
        length: number;
        sha256: string;
    };
}

export interface OntBarcodeBasecallHandoff {
    run_id: string;
    pod5_dir: string;
    pod5_pass_dir?: string | null;
    pod5_skip_dir?: string | null;
    pod5_fail_dir?: string | null;
    pod5_root?: string | null;
    barcode_kit: string | null;
    barcode_kits?: string[];
    barcode_samples: Array<{ barcode: string; alias: string }>;
    sample_sheet: string | null;
}

/** A finished run's POD5 folder, barcoding kit and sample names, ready for the ONT form. */

export type OntStopDataAction = 'default' | 'finish_processing' | 'keep_all_data';

export interface OntRunUntilState {
    stop_criteria?: OntRunUntilCriteria;
    pause_criteria?: OntRunUntilCriteria;
    progress?: Record<string, unknown>;
    eta_seconds?: number | null;
}

export interface OntPositionMinknowRun {
    minknow_run_id: string;
    protocol_id?: string | null;
    purpose?: string | null;
    state?: string | null;
    phase?: string | null;
    sample_id?: string | null;
    experiment_group?: string | null;
    started_at?: number | null;
    ended_at?: number | null;
    flow_cell_id?: string | null;
    product_code?: string | null;
    pqc_result?: OntPqcResult | null;
    already_tracked_bms_run_id?: string | null;
}

export interface OntPositionMinknowRunsResponse {
    position?: string;
    runs: OntPositionMinknowRun[];
    fake_or_demo_devices?: false;
}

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

export interface OntRunLiveHistogram {
    buckets: Array<{ start: number; end: number; value: number }>;
    modal_q_score?: number | null;
    modal_q_accuracy?: number | null;
}

export interface OntRunLiveBoxplotPoint {
    seconds: number;
    min: number;
    q25: number;
    median: number;
    q75: number;
    max: number;
}

export interface OntRunLiveTemperaturePoint {
    seconds: number;
    current: number;
    target?: number | null;
}

export interface OntRunLiveBiasVoltagePoint {
    seconds: number;
    voltage: number;
}

export interface OntRunLiveMuxScan {
    timestamp_seconds: number;
    counts: Record<string, number>;
}

export interface OntRunLiveAlignmentEntry {
    reference: string;
    barcode?: string | null;
    read_count: number;
    pass_reads: number;
    pass_bases: number;
}

export interface OntRunEndReasonEntry {
    code: number;
    key: string;
    label: string;
    category: string;
    read_count: number;
    pass_reads: number;
    fail_reads: number;
    pass_bases: number;
    fail_bases: number;
    estimated_bases: number;
    fraction_of_reads: number;
}

export interface OntRunLiveWriterThroughput {
    bytes_written: number;
    reads_written: number;
    bytes_to_write_produced?: number;
    bytes_to_write_failed?: number;
    files_written?: number;
}

export interface OntRunLiveChannelCell {
    channel: number;
    x: number;
    y: number;
    state: string;
    group: string;
}

export interface OntRunLiveChannelMap {
    width: number;
    height: number;
    channels: OntRunLiveChannelCell[];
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
    started_at?: number | string | null;
    ended_at?: number | string | null;
    channel_count?: number | null;
    protocol_phase?: string | null;
    can_pause?: boolean;
    can_trigger_mux_scan?: boolean;
    run_until?: OntRunUntilState | null;
    mux_scans?: OntRunLiveMuxScan[];
    alignment_summary?: OntRunLiveAlignmentEntry[];
    end_reason_breakdown?: OntRunEndReasonEntry[];
    writer_throughput?: OntRunLiveWriterThroughput | null;
    totals?: OntRunLiveYield;
    read_length_n50?: { estimated_n50?: number | null; basecalled_n50?: number | null } | null;
    barcodes?: Array<OntRunLiveYield & { barcode: string; alias: string | null }>;
    channels?: { sequencing_fraction: number; open_pore_fraction: number; other_fraction: number } | null;
    charts?: {
        pore_activity: OntRunLiveActivity[];
        cumulative: OntRunLiveCumulative[];
        read_lengths: OntRunLiveReadLengths | null;
        q_scores?: OntRunLiveHistogram | null;
        q_accuracy?: OntRunLiveHistogram | null;
        q_score_boxplots?: OntRunLiveBoxplotPoint[];
        speed_boxplots?: OntRunLiveBoxplotPoint[];
        temperature?: OntRunLiveTemperaturePoint[];
        bias_voltages?: OntRunLiveBiasVoltagePoint[];
    };
    channel_map?: OntRunLiveChannelMap | null;
    warnings?: string[];
}

/** Live reads, basecalled yield and per-barcode output MinKNOW reports for a run. Read-only. */

export interface OntRunReportResponse {
    run_id: string;
    format: 'html' | 'json';
    content: string;
    fake_or_demo_devices?: false;
}

export interface OntNotification {
    id: string;
    severity: string;
    code?: string | null;
    message: string;
    created_at?: number | null;
    read: boolean;
    position?: string | null;
    source?: 'notification' | 'user_message' | (string & {});
}

export interface OntNotificationsResponse {
    notifications: OntNotification[];
    fake_or_demo_devices?: false;
}

export interface OntPositionOutputDirectoriesResponse {
    position?: string;
    output?: string | null;
    reads?: string | null;
    intermediate?: string | null;
    logs?: string | null;
    queued_reads?: string | null;
    base?: string | null;
    detail?: string;
    fake_or_demo_devices?: false;
}

export interface OntSetReadsDirectoryResponse {
    position?: string;
    path?: string;
    reads?: string | null;
    detail?: string;
    fake_or_demo_devices?: false;
}

export interface OntClearHistoryPayload {
    protocol_ids?: string[];
    clear_all?: boolean;
}

export interface OntClearHistoryResponse {
    position?: string;
    cleared?: boolean;
    cleared_count?: number;
    detail?: string;
    fake_or_demo_devices?: false;
}

export type OntLogNoteSeverity = 'info' | 'warning' | 'error';

export interface OntLogNotePayload {
    message: string;
    severity?: OntLogNoteSeverity;
    identifier?: string;
}

export interface OntLogNoteResponse {
    position?: string;
    sent?: boolean;
    severity?: string;
    detail?: string;
    fake_or_demo_devices?: false;
}

export interface OntDumpStateResponse {
    position?: string;
    id?: string | null;
    dump_id?: string | null;
    path?: string | null;
    detail?: string;
    fake_or_demo_devices?: false;
}

export interface OntBiasVoltageResponse {
    position?: string;
    bias_voltage?: number;
    detail?: string;
    fake_or_demo_devices?: false;
}

export interface OntSampleRateResponse {
    position?: string;
    sample_rate?: number;
    detail?: string;
    fake_or_demo_devices?: false;
}

export interface OntResetDeviceSettingsResponse {
    position?: string;
    reset?: boolean;
    detail?: string;
    fake_or_demo_devices?: false;
}

export interface OntAnalysisStateResponse {
    position?: string;
    enabled?: boolean;
    enable?: boolean;
    can_change?: boolean;
    detail?: string;
    fake_or_demo_devices?: false;
}

export interface OntRestartAdminServiceResponse {
    restarted?: boolean;
    accepted?: boolean;
    detail?: string;
    fake_or_demo_devices?: false;
}

export interface OntSimulatedFlowCellPayload {
    action: 'connect' | 'disconnect';
    flow_cell_id?: string;
    product_code?: string;
    asic_id_str?: string;
    adapter_id?: string;
    use_count?: number;
    flow_cell_partner?: string;
}

export interface OntSimulatedFlowCellResponse {
    position: string;
    action: string;
    connected: boolean;
    flow_cell: {
        present: boolean;
        flow_cell_id?: string | null;
        product_code?: string | null;
        asic_id_str?: string | null;
        use_count?: number | null;
    };
    fake_or_demo_devices?: false;
}

export interface OntRunOutputDirectoryEntry {
    name: string;
    subpath: string;
    directory_count: number;
    file_count: number;
}

export interface OntRunOutputFileEntry {
    name: string;
    subpath: string;
    kind: string;
    bytes: number;
    mtime_epoch: number | null;
}

export interface OntRunOutputFilesResponse {
    run_id?: string | null;
    position?: string | null;
    available: boolean;
    current_subpath: string;
    parent_subpath: string | null;
    directories: OntRunOutputDirectoryEntry[];
    files: OntRunOutputFileEntry[];
    total_entries: number;
    truncated: boolean;
    fake_or_demo_devices?: false;
}

export interface OntBasecallerIntrospectionResponse {
    available: boolean;
    api_port?: number | null;
    guppy_port?: number | null;
    basecaller_version?: string | null;
    basecalling_availability?: string | null;
    hardware?: { is_gpu: boolean; gpus: string[] } | null;
    adaptive_sampling_recommended?: boolean | null;
    configs_count: number;
    server_state?: Record<string, unknown> | string | null;
    client_states?: Array<Record<string, unknown> | string>;
    active_runs: Array<{ id: string; state: string; progress?: number | null }>;
    post_processing_protocols: Array<{ identifier: string; name: string }>;
    fake_or_demo_devices?: false;
}

export interface OntAnalysisWorkflowsResponse {
    available: boolean;
    status_code?: number | null;
    workflows: Array<{ id: string; name: string; version?: string | null; description?: string | null }>;
    detail?: string | null;
    fake_or_demo_devices?: false;
}

export interface OntPositionCalibrationResponse {
    position: string;
    has_calibration: boolean;
    digitisation?: number | null;
    channel_count?: number | null;
    offset_summary?: { min: number; median: number; max: number } | null;
    pa_range_summary?: { min: number; median: number; max: number } | null;
    fake_or_demo_devices?: false;
}
