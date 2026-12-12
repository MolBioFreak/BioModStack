import { api } from './http';
import type { OntFlowCellInfo, OntTemperatureInfo, OntDeviceStatus, OntInstrumentRun, OntProtocolOptions, OntRunUntilPayload, OntPositionRefreshResponse } from './ont';
import type { OntRunIntentPayload, OntMk1dReconnectResponse, OntPositionResetResponse, OntSimulatedDeviceResponse, OntFlowCellCheckStartResponse, OntFlowCellChecksResponse, OntHardwareCheckStartResponse, OntHardwareChecksResponse, OntHardwareCheckReportResponse, OntProtocolSelectionParams, OntReferenceValidationResponse, OntBarcodeBasecallHandoff, OntStopDataAction, OntRunUntilState, OntPositionMinknowRunsResponse, OntRunLive, OntRunReportResponse, OntNotificationsResponse, OntPositionOutputDirectoriesResponse, OntSetReadsDirectoryResponse, OntClearHistoryPayload, OntClearHistoryResponse, OntLogNotePayload, OntLogNoteResponse, OntDumpStateResponse, OntBiasVoltageResponse, OntSampleRateResponse, OntResetDeviceSettingsResponse, OntAnalysisStateResponse, OntRestartAdminServiceResponse, OntSimulatedFlowCellPayload, OntSimulatedFlowCellResponse, OntRunOutputFilesResponse, OntRunAutoHandoffConfig, OntBasecallerIntrospectionResponse, OntAnalysisWorkflowsResponse, OntPositionCalibrationResponse } from './ontParityTypes';

export const fetchOntDeviceStatus = () =>
    api.get<OntDeviceStatus>('/api/ont/devices/status');

export const requestMk1dReconnect = () =>
    api.post<OntMk1dReconnectResponse>('/api/ont/devices/reconnect', { confirm_reconnect: true });

export const requestOntPositionRefresh = (position: string) =>
    api.post<OntPositionRefreshResponse>(`/api/ont/positions/${encodeURIComponent(position)}/refresh`, {});

export const requestOntPositionReset = (position: string, options: { force?: boolean } = {}) =>
    api.post<OntPositionResetResponse>(`/api/ont/positions/${encodeURIComponent(position)}/restart`, {
        confirm_restart: true,
        ...(options.force ? { force: true } : {}),
    });

export const setOntPositionTemperature = (position: string, temperature: number) =>
    api.post<{ temperature?: OntTemperatureInfo; detail?: string }>(
        `/api/ont/positions/${encodeURIComponent(position)}/temperature`,
        { temperature },
    );

export const setOntFlowCellIdentity = (
    position: string,
    payload: { flow_cell_id?: string; product_code?: string },
) => api.post<{ flow_cell?: OntFlowCellInfo; detail?: string }>(
    `/api/ont/positions/${encodeURIComponent(position)}/flow-cell-identity`,
    payload,
);

export const incrementOntFlowCellWash = (position: string) =>
    api.post<{ flow_cell?: OntFlowCellInfo; detail?: string }>(
        `/api/ont/positions/${encodeURIComponent(position)}/flow-cell-wash`,
        { confirm_increment: true },
    );

export const addOntSimulatedDevice = (payload: { device_type: 'minion' | 'promethion' | 'p2'; name?: string }) =>
    api.post<OntSimulatedDeviceResponse>('/api/ont/devices/simulated', payload);

export const removeOntSimulatedDevice = (name: string) =>
    api.delete<OntSimulatedDeviceResponse>(`/api/ont/devices/simulated/${encodeURIComponent(name)}`);

export const startOntFlowCellCheck = (position: string) =>
    api.post<OntFlowCellCheckStartResponse>(
        `/api/ont/positions/${encodeURIComponent(position)}/flow-cell-check`,
        { confirm_start: true },
    );

export const fetchOntFlowCellChecks = (position: string) =>
    api.get<OntFlowCellChecksResponse>(`/api/ont/positions/${encodeURIComponent(position)}/flow-cell-checks`);

export const startOntHardwareCheck = (position: string) =>
    api.post<OntHardwareCheckStartResponse>(
        `/api/ont/positions/${encodeURIComponent(position)}/hardware-check`,
        { confirm_start: true },
    );

export const stopOntHardwareCheck = (checkId: string) =>
    api.post<{ hardware_check_id?: string; status?: string }>(
        `/api/ont/hardware-checks/${encodeURIComponent(checkId)}/stop`,
        { confirm_stop: true },
    );

export const fetchOntHardwareChecks = (position?: string) =>
    api.get<OntHardwareChecksResponse>('/api/ont/hardware-checks', {
        params: position ? { position } : undefined,
    });

export const fetchOntHardwareCheckReport = (checkId: string) =>
    api.get<OntHardwareCheckReportResponse | string>(
        `/api/ont/hardware-checks/${encodeURIComponent(checkId)}/report`,
    );

export const fetchOntProtocolOptions = (position: string, selection: OntProtocolSelectionParams = {}) =>
    api.get<OntProtocolOptions>(`/api/ont/positions/${encodeURIComponent(position)}/protocol-options`, {
        params: {
            kit: selection.kit || undefined,
            run_hours: selection.run_hours,
            expansion_kits: selection.expansion_kits?.length ? selection.expansion_kits.join(',') : undefined,
            protocol_id: selection.protocol_id || undefined,
            basecalling_enabled: selection.basecalling_enabled,
        },
    });

export const validateOntReference = (payload: {
    reference_path?: string;
    reference_molbio_sequence_id?: string;
    reference_molbio_revision_id?: string;
    bed_path?: string;
}) => api.post<OntReferenceValidationResponse>('/api/ont/validate-reference', payload);

export const createOntRunIntent = (position: string, payload: OntRunIntentPayload) =>
    api.post<OntInstrumentRun>(`/api/ont/positions/${encodeURIComponent(position)}/run-intents`, payload);

export const requestOntBarcodeBasecallHandoff = (runId: string) =>
    api.post<OntBarcodeBasecallHandoff>(`/api/ont/runs/${encodeURIComponent(runId)}/handoff/barcode-basecall`, {});

export const startOntRunIntent = (runId: string, payload: { confirm_start: boolean; intent_generation: number }) =>
    api.post<OntInstrumentRun>(`/api/ont/runs/${encodeURIComponent(runId)}/start`, payload);

export const stopOntInstrumentRun = (runId: string, dataAction?: OntStopDataAction) =>
    api.post<OntInstrumentRun>(
        `/api/ont/runs/${encodeURIComponent(runId)}/stop`,
        dataAction && dataAction !== 'default'
            ? { confirm_stop: true, data_action: dataAction }
            : { confirm_stop: true },
    );

export const pauseOntInstrumentRun = (runId: string) =>
    api.post<OntInstrumentRun>(`/api/ont/runs/${encodeURIComponent(runId)}/pause`, { confirm_pause: true });

export const resumeOntInstrumentRun = (runId: string) =>
    api.post<OntInstrumentRun>(`/api/ont/runs/${encodeURIComponent(runId)}/resume`, { confirm_resume: true });

export const triggerOntRunMuxScan = (runId: string) =>
    api.post<{ run_id?: string; triggered?: boolean; detail?: string }>(
        `/api/ont/runs/${encodeURIComponent(runId)}/mux-scan`,
        { confirm_mux_scan: true },
    );

export const fetchOntRunUntil = (runId: string) =>
    api.get<OntRunUntilState>(`/api/ont/runs/${encodeURIComponent(runId)}/run-until`);

export const updateOntRunUntil = (runId: string, payload: OntRunUntilPayload) =>
    api.post<OntRunUntilState>(`/api/ont/runs/${encodeURIComponent(runId)}/run-until`, payload);

export const pauseOntPositionActiveRun = (position: string) =>
    api.post<{ detail?: string }>(`/api/ont/positions/${encodeURIComponent(position)}/active-run/pause`, { confirm_pause: true });

export const resumeOntPositionActiveRun = (position: string) =>
    api.post<{ detail?: string }>(`/api/ont/positions/${encodeURIComponent(position)}/active-run/resume`, { confirm_resume: true });

export const triggerOntPositionActiveRunMuxScan = (position: string) =>
    api.post<{ detail?: string }>(`/api/ont/positions/${encodeURIComponent(position)}/active-run/mux-scan`, { confirm_mux_scan: true });

export const stopOntPositionActiveRun = (position: string, dataAction?: OntStopDataAction) =>
    api.post<{ detail?: string }>(
        `/api/ont/positions/${encodeURIComponent(position)}/active-run/stop`,
        dataAction && dataAction !== 'default'
            ? { confirm_stop: true, data_action: dataAction }
            : { confirm_stop: true },
    );

export const fetchOntPositionActiveRunUntil = (position: string) =>
    api.get<OntRunUntilState>(`/api/ont/positions/${encodeURIComponent(position)}/active-run/run-until`);

export const updateOntPositionActiveRunUntil = (position: string, payload: OntRunUntilPayload) =>
    api.post<OntRunUntilState>(`/api/ont/positions/${encodeURIComponent(position)}/active-run/run-until`, payload);

export const fetchOntPositionMinknowRuns = (position: string) =>
    api.get<OntPositionMinknowRunsResponse>(`/api/ont/positions/${encodeURIComponent(position)}/minknow-runs`);

export const adoptOntPositionRun = (
    position: string,
    payload: { minknow_run_id: string; experiment_group?: string; sample_id?: string },
) => api.post<OntInstrumentRun>(`/api/ont/positions/${encodeURIComponent(position)}/adopt-run`, payload);

export const fetchOntInstrumentRunLive = (runId: string, options?: { includeChannels?: boolean }) =>
    api.get<OntRunLive>(
        `/api/ont/runs/${encodeURIComponent(runId)}/live`,
        options?.includeChannels ? { params: { include_channels: 1 } } : undefined,
    );

export const fetchOntPositionActiveRunLive = (position: string, options?: { includeChannels?: boolean }) =>
    api.get<OntRunLive>(
        `/api/ont/positions/${encodeURIComponent(position)}/active-run/live`,
        options?.includeChannels ? { params: { include_channels: 1 } } : undefined,
    );

export const fetchOntInstrumentRun = (runId: string) =>
    api.get<OntInstrumentRun>(`/api/ont/runs/${encodeURIComponent(runId)}`);

export const fetchOntRunReport = (runId: string, format: 'html' | 'json' = 'html') =>
    api.get<OntRunReportResponse>(`/api/ont/runs/${encodeURIComponent(runId)}/report`, {
        params: { format },
    });

export const fetchOntPositionMinknowRunReport = (
    position: string,
    minknowRunId: string,
    format: 'html' | 'json' = 'html',
) => api.get<OntRunReportResponse>(
    `/api/ont/positions/${encodeURIComponent(position)}/minknow-runs/${encodeURIComponent(minknowRunId)}/report`,
    { params: { format } },
);

export const fetchOntNotifications = () =>
    api.get<OntNotificationsResponse>('/api/ont/notifications');

export const markOntNotificationsRead = (ids: string[]) =>
    api.post<{ marked?: number; detail?: string }>('/api/ont/notifications/mark-read', { ids });

export const fetchOntPositionOutputDirectories = (position: string) =>
    api.get<OntPositionOutputDirectoriesResponse>(`/api/ont/positions/${encodeURIComponent(position)}/output-directories`);

export const setOntPositionReadsDirectory = (position: string, path: string) =>
    api.post<OntSetReadsDirectoryResponse>(`/api/ont/positions/${encodeURIComponent(position)}/reads-directory`, { path });

export const clearOntPositionHistory = (position: string, payload: OntClearHistoryPayload) =>
    api.post<OntClearHistoryResponse>(`/api/ont/positions/${encodeURIComponent(position)}/clear-history`, payload);

export const sendOntPositionLogNote = (position: string, payload: OntLogNotePayload) =>
    api.post<OntLogNoteResponse>(`/api/ont/positions/${encodeURIComponent(position)}/log-note`, payload);

export const dumpOntPositionState = (position: string) =>
    api.post<OntDumpStateResponse>(`/api/ont/positions/${encodeURIComponent(position)}/dump-state`, {});

export const setOntPositionBiasVoltage = (position: string, bias_voltage: number) =>
    api.post<OntBiasVoltageResponse>(`/api/ont/positions/${encodeURIComponent(position)}/bias-voltage`, { bias_voltage });

export const setOntPositionSampleRate = (position: string, sample_rate: number) =>
    api.post<OntSampleRateResponse>(`/api/ont/positions/${encodeURIComponent(position)}/sample-rate`, { sample_rate });

export const resetOntPositionDeviceSettings = (position: string) =>
    api.post<OntResetDeviceSettingsResponse>(`/api/ont/positions/${encodeURIComponent(position)}/reset-settings`, { confirm: true });

export const fetchOntPositionAnalysisState = (position: string) =>
    api.get<OntAnalysisStateResponse>(`/api/ont/positions/${encodeURIComponent(position)}/analysis-state`);

export const setOntPositionAnalysisState = (position: string, enable: boolean) =>
    api.post<OntAnalysisStateResponse>(`/api/ont/positions/${encodeURIComponent(position)}/analysis-state`, { enable });

export const restartOntDeviceAdminService = () =>
    api.post<OntRestartAdminServiceResponse>('/api/ont/devices/restart-admin', { confirm: true });

export const manageOntSimulatedFlowCell = (position: string, payload: OntSimulatedFlowCellPayload) =>
    api.post<OntSimulatedFlowCellResponse>(
        `/api/ont/positions/${encodeURIComponent(position)}/simulated-flow-cell`,
        payload,
    );

export const fetchOntRunOutputFiles = (runId: string, options?: { subpath?: string; limit?: number }) =>
    api.get<OntRunOutputFilesResponse>(`/api/ont/runs/${encodeURIComponent(runId)}/output-files`, {
        params: options ? { subpath: options.subpath || undefined, limit: options.limit } : undefined,
    });

export const fetchOntPositionActiveRunOutputFiles = (position: string, options?: { subpath?: string; limit?: number }) =>
    api.get<OntRunOutputFilesResponse>(`/api/ont/positions/${encodeURIComponent(position)}/active-run/output-files`, {
        params: options ? { subpath: options.subpath || undefined, limit: options.limit } : undefined,
    });

export const configureOntRunAutoHandoff = (runId: string, payload: OntRunAutoHandoffConfig) =>
    api.post<OntInstrumentRun>(`/api/ont/runs/${encodeURIComponent(runId)}/auto-handoff`, payload);

export const fetchOntBasecallerIntrospection = () =>
    api.get<OntBasecallerIntrospectionResponse>('/api/ont/basecaller');

export const fetchOntAnalysisWorkflowsIntrospection = () =>
    api.get<OntAnalysisWorkflowsResponse>('/api/ont/analysis-workflows');

export const fetchOntPositionCalibration = (position: string) =>
    api.get<OntPositionCalibrationResponse>(`/api/ont/positions/${encodeURIComponent(position)}/calibration`);
