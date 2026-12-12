import { useState } from 'react';
import { useMutation, useQueryClient } from '@tanstack/react-query';
import {
    startOntFlowCellCheck,
    startOntHardwareCheck,
    type OntInstrumentRun,
    type OntLiveDevice,
} from '../../lib/api';
import type { OntReportModalTarget } from './OntRunReportModal';
import {
    deviceStateLabel,
    deviceTypeBadge,
    errorDetail,
    formatPhase,
} from './ontPositionHelpers';
import OntPositionDiagnosticsAndRuns from './OntPositionDiagnosticsAndRuns';
import OntPositionDeviceTray, { OntPositionSimulatedDevices } from './OntPositionDeviceTray';

export interface OntPositionControlsProps {
    devices: OntLiveDevice[];
    selectedDevice?: OntLiveDevice;
    onSelectPosition: (position: string) => void;
    minknowReachable: boolean;
    statusMessage?: string;
    onRefreshDevices: () => void;
    trackedActivePositions: Set<string>;
    exactDomainExperimentId: string | null;
    selectedSampleId: string | null;
    onRunAdopted: (run: OntInstrumentRun) => void;
    onOpenReport: (target: OntReportModalTarget) => void;
}

export default function OntPositionControls({
    devices,
    selectedDevice,
    onSelectPosition,
    minknowReachable,
    statusMessage,
    onRefreshDevices,
    trackedActivePositions,
    exactDomainExperimentId,
    selectedSampleId,
    onRunAdopted,
    onOpenReport,
}: OntPositionControlsProps) {
    const queryClient = useQueryClient();
    const pos = selectedDevice?.position ?? '';

    const [feedback, setFeedback] = useState('');
    const [showFccHistory, setShowFccHistory] = useState(false);
    const [showHwChecks, setShowHwChecks] = useState(false);
    const [startedHwCheckId, setStartedHwCheckId] = useState<string | null>(null);

    const startFccMutation = useMutation({
        mutationFn: async () => (await startOntFlowCellCheck(pos)).data,
        onSuccess: (res) => {
            setFeedback(`Flow Cell Check started on ${pos} (run ${res.run_id}).`);
            setShowFccHistory(true);
            onRefreshDevices();
            void queryClient.invalidateQueries({ queryKey: ['ont-flow-cell-checks', pos] });
        },
        onError: (err) => setFeedback(errorDetail(err, 'Could not start Flow Cell Check.')),
    });

    const startHwCheckMutation = useMutation({
        mutationFn: async () => (await startOntHardwareCheck(pos)).data,
        onSuccess: (res) => {
            setStartedHwCheckId(res.hardware_check_id);
            setShowHwChecks(true);
            setFeedback(`Hardware Check started on ${pos} (${res.hardware_check_id}).`);
            onRefreshDevices();
            void queryClient.invalidateQueries({ queryKey: ['ont-hardware-checks', pos] });
        },
        onError: (err) => setFeedback(errorDetail(err, 'Could not start Hardware Check.')),
    });

    const simulatedDevices = devices.filter((d) => d.is_simulated);

    return (
        <div className="space-y-4">
            <div className="space-y-3 rounded-xl border border-[var(--border-primary)] bg-[var(--bg-primary)] p-4">
                <div className="flex items-center justify-between gap-3">
                    <div>
                        <h3 className="text-sm font-semibold uppercase tracking-wide text-[var(--text-secondary)]">
                            Instrument positions
                        </h3>
                        <p className="text-xs text-[var(--text-secondary)]">
                            ONT sequencing positions reported by MinKNOW.
                        </p>
                    </div>
                    <button
                        type="button"
                        onClick={onRefreshDevices}
                        className="text-sm text-[var(--text-action)] hover:underline"
                    >
                        Refresh
                    </button>
                </div>

                {statusMessage ? (
                    <p className="rounded-lg bg-[var(--bg-secondary)] p-2 text-xs text-[var(--text-secondary)]">
                        {statusMessage}
                    </p>
                ) : null}

                <div className="grid gap-3 md:grid-cols-2">
                    {devices.length === 0 && !statusMessage ? (
                        <div className="rounded-lg border border-dashed border-[var(--border-primary)] bg-[var(--bg-secondary)] p-4 text-sm text-[var(--text-secondary)] md:col-span-2">
                            {minknowReachable
                                ? 'No Mk1D positions found. Check the device is plugged in, then Refresh.'
                                : 'MinKNOW is not reachable. Use Reconnect Mk1D, then Refresh.'}
                        </div>
                    ) : (
                        devices.map((device) => {
                            const badge = deviceTypeBadge(device.device_type);
                            const fc = device.flow_cell;
                            const fcId = fc.user_specified_flow_cell_id || fc.flow_cell_id;
                            const prodCode = fc.user_specified_product_code || fc.product_code;
                            const temp = device.temperature;
                            const proto = device.current_protocol;
                            const lastFcc = device.last_flow_cell_check;
                            const lastHw = device.last_hardware_check;
                            const isSelected = selectedDevice?.position === device.position;

                            return (
                                <button
                                    key={device.position}
                                    type="button"
                                    onClick={() => onSelectPosition(device.position)}
                                    className={`rounded-xl border p-4 text-left transition ${
                                        isSelected
                                            ? 'border-[var(--accent-primary)] bg-[color-mix(in_srgb,var(--accent-primary)_10%,transparent)]'
                                            : 'border-[var(--border-primary)] bg-[var(--bg-secondary)] hover:border-[color-mix(in_srgb,var(--accent-primary)_50%,transparent)]'
                                    }`}
                                >
                                    <div className="flex flex-wrap items-center justify-between gap-1.5">
                                        <div className="text-base font-semibold text-[var(--text-primary)]">
                                            {device.position}
                                        </div>
                                        <div className="flex flex-wrap items-center gap-1">
                                            <span
                                                className={`rounded-full border px-2 py-0.5 text-[10px] font-semibold uppercase tracking-wide ${
                                                    badge.primary
                                                        ? 'border-[color-mix(in_srgb,var(--accent-primary)_40%,transparent)] bg-[color-mix(in_srgb,var(--accent-primary)_12%,transparent)] text-[var(--accent-primary)]'
                                                        : 'border-[var(--border-primary)] bg-[var(--bg-primary)] text-[var(--text-secondary)]'
                                                }`}
                                            >
                                                {badge.label}
                                            </span>
                                            {device.is_simulated ? (
                                                <span className="rounded-full border border-[color-mix(in_srgb,var(--warning)_45%,transparent)] bg-[color-mix(in_srgb,var(--warning)_12%,transparent)] px-2 py-0.5 text-[10px] font-semibold uppercase tracking-wide text-[var(--warning)]">
                                                    Simulated
                                                </span>
                                            ) : null}
                                            {fc.is_ctc ? (
                                                <span className="rounded-full border border-[color-mix(in_srgb,var(--warning)_45%,transparent)] bg-[color-mix(in_srgb,var(--warning)_10%,transparent)] px-2 py-0.5 text-[10px] font-semibold uppercase tracking-wide text-[var(--warning)]">
                                                    CTC
                                                </span>
                                            ) : null}
                                        </div>
                                    </div>

                                    <div className="mt-0.5 text-xs text-[var(--text-secondary)]">
                                        {badge.label} · {deviceStateLabel(device)}
                                    </div>

                                    <div className="mt-2.5 space-y-1 text-xs text-[var(--text-secondary)]">
                                        <div>
                                            Flow cell: <strong className="text-[var(--text-primary)]">{fc.present ? (fcId || 'present') : 'absent'}</strong>
                                            {fc.present && prodCode ? <span className="ml-1 font-mono text-[11px]">({prodCode})</span> : null}
                                            {' · '}Running: <strong className="text-[var(--text-primary)]">{device.running ? 'yes' : 'no'}</strong>
                                        </div>

                                        {fc.present && (fc.channel_count || fc.has_adapter || (fc.use_count ?? 0) > 0) ? (
                                            <div className="flex flex-wrap gap-x-2.5 gap-y-0.5 text-[11px]">
                                                {fc.channel_count ? (
                                                    <span>{fc.channel_count} ch{fc.wells_per_channel ? ` × ${fc.wells_per_channel}` : ''}</span>
                                                ) : null}
                                                {fc.has_adapter ? (
                                                    <span>Flongle adapter{fc.adapter_id ? `: ${fc.adapter_id}` : ''}</span>
                                                ) : null}
                                                {(fc.use_count ?? 0) > 0 ? (
                                                    <span>Wash uses: {fc.use_count}{fc.use_count_limit ? `/${fc.use_count_limit}` : ''}</span>
                                                ) : null}
                                            </div>
                                        ) : null}

                                        {(temp?.current != null || device.bias_voltage != null || device.firmware_version?.length) ? (
                                            <div className="flex flex-wrap gap-x-2.5 gap-y-0.5 text-[11px]">
                                                {temp?.current != null ? (
                                                    <span>
                                                        Temp: <strong className="text-[var(--text-primary)]">{temp.current.toFixed(1)}°C</strong>
                                                        {temp.target != null ? ` / ${temp.target.toFixed(1)}°C` : ''}
                                                        {temp.fan_speed != null ? ` · ${Math.round(temp.fan_speed)} RPM` : ''}
                                                    </span>
                                                ) : null}
                                                {device.bias_voltage != null ? (
                                                    <span>Bias: <strong className="text-[var(--text-primary)]">{device.bias_voltage.toFixed(0)} mV</strong></span>
                                                ) : null}
                                                {device.firmware_version?.length ? (
                                                    <span title={device.firmware_version.map((f) => `${f.component}: ${f.version}`).join(', ')}>
                                                        FW: {device.firmware_version[0].component} {device.firmware_version[0].version}
                                                    </span>
                                                ) : null}
                                            </div>
                                        ) : null}

                                        {proto ? (
                                            <div className="mt-1.5 rounded-md border border-[color-mix(in_srgb,var(--accent-primary)_35%,transparent)] bg-[color-mix(in_srgb,var(--accent-primary)_8%,transparent)] px-2 py-1 text-[11px] text-[var(--text-primary)]">
                                                Active: <strong>{proto.purpose || (proto.platform_qc_like ? 'Flow Cell Check' : proto.hardware_check_like ? 'Hardware Check' : 'Sequencing')}</strong>
                                                {proto.phase ? ` · ${formatPhase(proto.phase)}` : ''}
                                                {proto.sample_id ? ` · ${proto.sample_id}` : ''}
                                            </div>
                                        ) : null}

                                        {(lastFcc || lastHw) ? (
                                            <div className="mt-1.5 flex flex-wrap gap-1.5 text-[10px]">
                                                {lastFcc ? (
                                                    <span className={`rounded-full border px-2 py-0.5 font-medium ${
                                                        lastFcc.passed
                                                            ? 'border-[#2e7d32]/40 bg-[#2e7d32]/10 text-[#4ade80]'
                                                            : 'border-[color-mix(in_srgb,var(--warning)_45%,transparent)] bg-[color-mix(in_srgb,var(--warning)_10%,transparent)] text-[var(--warning)]'
                                                    }`}>
                                                        Flow Cell Check: {lastFcc.total_pore_count.toLocaleString('en-US')} pores ({lastFcc.passed ? 'Pass' : 'Low'})
                                                    </span>
                                                ) : null}
                                                {lastHw ? (
                                                    <span className={`rounded-full border px-2 py-0.5 font-medium ${
                                                        lastHw.overall_result === false
                                                            ? 'border-[color-mix(in_srgb,var(--error)_45%,transparent)] bg-[color-mix(in_srgb,var(--error)_10%,transparent)] text-[var(--error)]'
                                                            : 'border-[var(--border-primary)] bg-[var(--bg-primary)] text-[var(--text-primary)]'
                                                    }`}>
                                                        HW Check: {lastHw.overall_result === true ? 'Pass' : lastHw.overall_result === false ? 'Fail' : lastHw.status}
                                                    </span>
                                                ) : null}
                                            </div>
                                        ) : null}
                                    </div>
                                </button>
                            );
                        })
                    )}
                </div>
            </div>

            {selectedDevice ? (
                <div className="space-y-3 rounded-xl border border-[var(--border-primary)] bg-[var(--bg-primary)] p-4 text-xs text-[var(--text-secondary)]">
                    <div className="flex flex-wrap items-center justify-between gap-2">
                        <div>
                            <h3 className="text-sm font-semibold uppercase tracking-wide text-[var(--text-primary)]">
                                Position Cockpit · {selectedDevice.position}
                            </h3>
                            <p className="text-[11px] text-[var(--text-secondary)]">
                                Pre-run diagnostics and position maintenance work immediately without choosing a Project or Experiment.
                            </p>
                        </div>
                        <div className="flex flex-wrap items-center gap-1.5">
                            <button
                                type="button"
                                disabled={!selectedDevice.flow_cell.present || selectedDevice.running || startFccMutation.isPending}
                                onClick={() => {
                                    if (window.confirm(`Start a Flow Cell Check (Platform QC) on ${selectedDevice.position}?`)) {
                                        startFccMutation.mutate();
                                    }
                                }}
                                className="rounded-lg border border-[color-mix(in_srgb,var(--accent-primary)_40%,transparent)] bg-[color-mix(in_srgb,var(--accent-primary)_10%,transparent)] px-3 py-1.5 text-xs font-semibold text-[var(--accent-primary)] hover:bg-[color-mix(in_srgb,var(--accent-primary)_18%,transparent)] disabled:cursor-not-allowed disabled:opacity-50"
                            >
                                {startFccMutation.isPending ? 'Starting Flow Cell Check…' : 'Flow Cell Check'}
                            </button>
                            <button
                                type="button"
                                disabled={selectedDevice.running || startHwCheckMutation.isPending}
                                onClick={() => {
                                    if (window.confirm(`Start a MinKNOW Hardware Check on ${selectedDevice.position}? Ensure a Configuration Test Cell (CTC) is inserted.`)) {
                                        startHwCheckMutation.mutate();
                                    }
                                }}
                                className="rounded-lg border border-[var(--border-primary)] bg-[var(--bg-secondary)] px-3 py-1.5 text-xs font-semibold text-[var(--text-primary)] hover:bg-[var(--bg-tertiary)] disabled:cursor-not-allowed disabled:opacity-50"
                            >
                                {startHwCheckMutation.isPending ? 'Starting Hardware Check…' : 'Hardware Check'}
                            </button>
                        </div>
                    </div>

                    {feedback ? (
                        <div className="flex items-center justify-between gap-2 rounded-lg border border-[var(--border-primary)] bg-[var(--bg-secondary)] px-3 py-2 text-xs text-[var(--text-primary)]">
                            <span>{feedback}</span>
                            <button type="button" onClick={() => setFeedback('')} className="text-[11px] text-[var(--text-secondary)] hover:text-[var(--text-primary)]">
                                Dismiss
                            </button>
                        </div>
                    ) : null}

                    <OntPositionDiagnosticsAndRuns
                        selectedDevice={selectedDevice}
                        showFccHistory={showFccHistory}
                        onToggleFccHistory={() => setShowFccHistory((v) => !v)}
                        showHwChecks={showHwChecks}
                        onToggleHwChecks={() => setShowHwChecks((v) => !v)}
                        startedHwCheckId={startedHwCheckId}
                        trackedActivePositions={trackedActivePositions}
                        exactDomainExperimentId={exactDomainExperimentId}
                        selectedSampleId={selectedSampleId}
                        onFeedback={setFeedback}
                        onRefreshDevices={onRefreshDevices}
                        onRunAdopted={onRunAdopted}
                        onOpenReport={onOpenReport}
                    />

                    <OntPositionDeviceTray
                        selectedDevice={selectedDevice}
                        onFeedback={setFeedback}
                        onRefreshDevices={onRefreshDevices}
                    />
                </div>
            ) : null}

            {minknowReachable ? (
                <OntPositionSimulatedDevices
                    simulatedDevices={simulatedDevices}
                    onFeedback={setFeedback}
                    onRefreshDevices={onRefreshDevices}
                />
            ) : null}
        </div>
    );
}
