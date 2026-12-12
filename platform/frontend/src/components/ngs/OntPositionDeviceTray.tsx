import { useEffect, useState } from 'react';
import { useMutation, useQueryClient } from '@tanstack/react-query';
import {
    addOntSimulatedDevice,
    incrementOntFlowCellWash,
    removeOntSimulatedDevice,
    requestOntPositionRefresh,
    requestOntPositionReset,
    setOntFlowCellIdentity,
    setOntPositionTemperature,
    type OntLiveDevice,
} from '../../lib/api';
import { deviceTypeBadge, errorDetail } from './ontPositionHelpers';
import OntPositionAdvancedControls from './OntPositionAdvancedControls';

export interface OntPositionDeviceTrayProps {
    selectedDevice: OntLiveDevice;
    onFeedback: (message: string) => void;
    onRefreshDevices: () => void;
}

export default function OntPositionDeviceTray({
    selectedDevice,
    onFeedback,
    onRefreshDevices,
}: OntPositionDeviceTrayProps) {
    const queryClient = useQueryClient();
    const pos = selectedDevice.position;

    const [forceReset, setForceReset] = useState(false);
    const [targetTemp, setTargetTemp] = useState('35');
    const [manualFlowCellId, setManualFlowCellId] = useState('');
    const [manualProductCode, setManualProductCode] = useState('');

    useEffect(() => {
        if (selectedDevice.temperature?.target != null) {
            setTargetTemp(String(selectedDevice.temperature.target));
        }
        setManualFlowCellId(selectedDevice.flow_cell.user_specified_flow_cell_id ?? '');
        setManualProductCode(selectedDevice.flow_cell.user_specified_product_code ?? '');
    }, [
        selectedDevice.position,
        selectedDevice.temperature?.target,
        selectedDevice.flow_cell.user_specified_flow_cell_id,
        selectedDevice.flow_cell.user_specified_product_code,
    ]);

    const refreshPosMutation = useMutation({
        mutationFn: async () => (await requestOntPositionRefresh(pos)).data,
        onSuccess: (res) => {
            onFeedback(res.detail || `Refreshed position ${pos}.`);
            onRefreshDevices();
        },
        onError: (err) => onFeedback(errorDetail(err, `Could not refresh position ${pos}.`)),
    });

    const resetPosMutation = useMutation({
        mutationFn: async () => (await requestOntPositionReset(pos, { force: forceReset })).data,
        onSuccess: (res) => {
            onFeedback(res.detail || `Reset requested for position ${pos}.`);
            onRefreshDevices();
        },
        onError: (err) => onFeedback(errorDetail(err, `Could not reset position ${pos}.`)),
    });

    const setTempMutation = useMutation({
        mutationFn: async (temp: number) => (await setOntPositionTemperature(pos, temp)).data,
        onSuccess: (res) => {
            onFeedback(res.detail || `Target temperature updated to ${targetTemp} °C on ${pos}.`);
            onRefreshDevices();
        },
        onError: (err) => onFeedback(errorDetail(err, 'Could not update target temperature.')),
    });

    const setIdentityMutation = useMutation({
        mutationFn: async () => (await setOntFlowCellIdentity(pos, {
            ...(manualFlowCellId.trim() ? { flow_cell_id: manualFlowCellId.trim() } : {}),
            ...(manualProductCode.trim() ? { product_code: manualProductCode.trim() } : {}),
        })).data,
        onSuccess: (res) => {
            onFeedback(res.detail || `Flow cell identity updated on ${pos}.`);
            onRefreshDevices();
            void queryClient.invalidateQueries({ queryKey: ['ont-protocol-options', pos] });
        },
        onError: (err) => onFeedback(errorDetail(err, 'Could not update manual flow cell identity.')),
    });

    const washMutation = useMutation({
        mutationFn: async () => (await incrementOntFlowCellWash(pos)).data,
        onSuccess: (res) => {
            onFeedback(res.detail || `Recorded flow cell wash on ${pos}.`);
            onRefreshDevices();
        },
        onError: (err) => onFeedback(errorDetail(err, 'Could not record flow cell wash.')),
    });

    const parsedTemp = Number(targetTemp);
    const tempValid = targetTemp.trim() !== '' && Number.isFinite(parsedTemp) && parsedTemp >= 15 && parsedTemp <= 45;

    return (
        <details className="rounded-lg border border-[var(--border-primary)] bg-[var(--bg-secondary)] p-3">
            <summary className="cursor-pointer font-semibold text-[var(--text-primary)]">
                Device Controls & Maintenance ({selectedDevice.position})
            </summary>
            <div className="mt-3 space-y-3">
                {/* Refresh & Reset */}
                <div className="flex flex-wrap items-center gap-2 border-b border-[var(--border-primary)] pb-3">
                    <button
                        type="button"
                        disabled={refreshPosMutation.isPending}
                        onClick={() => refreshPosMutation.mutate()}
                        className="rounded-md border border-[var(--border-primary)] bg-[var(--bg-primary)] px-2.5 py-1.5 text-xs font-medium text-[var(--text-primary)] hover:bg-[var(--bg-tertiary)] disabled:opacity-50"
                    >
                        {refreshPosMutation.isPending ? 'Refreshing…' : 'Refresh Position'}
                    </button>
                    <button
                        type="button"
                        disabled={resetPosMutation.isPending}
                        onClick={() => {
                            if (window.confirm(`Reset MinKNOW software for position ${selectedDevice.position}${forceReset ? ' (FORCED)' : ''}? Any active run on this position may be interrupted.`)) {
                                resetPosMutation.mutate();
                            }
                        }}
                        className="rounded-md border border-[color-mix(in_srgb,var(--warning)_45%,transparent)] px-2.5 py-1.5 text-xs font-semibold text-[var(--warning)] hover:bg-[color-mix(in_srgb,var(--warning)_10%,transparent)] disabled:opacity-50"
                    >
                        {resetPosMutation.isPending ? 'Resetting…' : 'Reset Position Software'}
                    </button>
                    <label className="flex items-center gap-1.5 text-[11px]">
                        <input
                            type="checkbox"
                            checked={forceReset}
                            onChange={(e) => setForceReset(e.target.checked)}
                        />
                        Force reset
                    </label>
                </div>

                {/* Target Temperature */}
                {selectedDevice.temperature?.can_set_temperature !== false ? (
                    <div className="flex flex-wrap items-end gap-2 border-b border-[var(--border-primary)] pb-3">
                        <label className="block">
                            <span className="font-semibold text-[var(--text-primary)]">Target temperature (15–45 °C)</span>
                            <input
                                aria-label="Target temperature in Celsius"
                                type="number"
                                min={15}
                                max={45}
                                step={0.5}
                                value={targetTemp}
                                onChange={(e) => setTargetTemp(e.target.value)}
                                className="mt-1 block w-28 rounded-md border border-[var(--border-primary)] bg-[var(--bg-primary)] px-2.5 py-1 text-xs text-[var(--text-primary)]"
                            />
                        </label>
                        <button
                            type="button"
                            disabled={!tempValid || setTempMutation.isPending}
                            onClick={() => setTempMutation.mutate(parsedTemp)}
                            className="rounded-md bg-[var(--accent-primary)] px-3 py-1.5 text-xs font-semibold text-[var(--text-on-accent)] disabled:opacity-50"
                        >
                            {setTempMutation.isPending ? 'Applying…' : 'Set Temperature'}
                        </button>
                        {selectedDevice.temperature?.heatsink != null || selectedDevice.temperature?.asic != null ? (
                            <span className="text-[11px]">
                                {selectedDevice.temperature.heatsink != null ? `Heatsink: ${selectedDevice.temperature.heatsink.toFixed(1)}°C ` : ''}
                                {selectedDevice.temperature.asic != null ? `· ASIC: ${selectedDevice.temperature.asic.toFixed(1)}°C` : ''}
                            </span>
                        ) : null}
                    </div>
                ) : null}

                {/* EEPROM-less Flow Cell Identity Override */}
                <div className="space-y-2 border-b border-[var(--border-primary)] pb-3">
                    <div className="font-semibold text-[var(--text-primary)]">
                        Manual Flow Cell ID / Product Code (EEPROM-less flow cells)
                    </div>
                    <div className="flex flex-wrap items-end gap-2">
                        <label className="block">
                            Flow Cell ID
                            <input
                                aria-label="Manual flow cell ID"
                                type="text"
                                placeholder="e.g. FAX12345"
                                value={manualFlowCellId}
                                onChange={(e) => setManualFlowCellId(e.target.value)}
                                className="mt-1 block w-36 rounded-md border border-[var(--border-primary)] bg-[var(--bg-primary)] px-2.5 py-1 font-mono text-xs text-[var(--text-primary)]"
                            />
                        </label>
                        <label className="block">
                            Product Code
                            <input
                                aria-label="Manual product code"
                                type="text"
                                placeholder="e.g. FLO-MIN114"
                                value={manualProductCode}
                                onChange={(e) => setManualProductCode(e.target.value)}
                                className="mt-1 block w-36 rounded-md border border-[var(--border-primary)] bg-[var(--bg-primary)] px-2.5 py-1 font-mono text-xs text-[var(--text-primary)]"
                            />
                        </label>
                        <button
                            type="button"
                            disabled={(!manualFlowCellId.trim() && !manualProductCode.trim()) || setIdentityMutation.isPending}
                            onClick={() => setIdentityMutation.mutate()}
                            className="rounded-md border border-[var(--border-primary)] bg-[var(--bg-primary)] px-3 py-1.5 text-xs font-semibold text-[var(--text-primary)] hover:bg-[var(--bg-tertiary)] disabled:opacity-50"
                        >
                            {setIdentityMutation.isPending ? 'Saving…' : 'Apply Identity'}
                        </button>
                    </div>
                </div>

                {/* Wash Use Count */}
                <div className="flex flex-wrap items-center justify-between gap-2">
                    <div>
                        <div className="font-semibold text-[var(--text-primary)]">Flow cell wash tracking</div>
                        <div className="text-[11px]">
                            Current use count: {selectedDevice.flow_cell.use_count ?? 0}
                            {selectedDevice.flow_cell.use_count_limit ? ` / ${selectedDevice.flow_cell.use_count_limit}` : ''}
                        </div>
                    </div>
                    <button
                        type="button"
                        disabled={!selectedDevice.flow_cell.present || washMutation.isPending}
                        onClick={() => {
                            if (window.confirm(`Increment flow cell wash use count on ${selectedDevice.position}?`)) {
                                washMutation.mutate();
                            }
                        }}
                        className="rounded-md border border-[var(--border-primary)] bg-[var(--bg-primary)] px-3 py-1.5 text-xs font-medium text-[var(--text-primary)] hover:bg-[var(--bg-tertiary)] disabled:opacity-50"
                    >
                        {washMutation.isPending ? 'Recording…' : 'Record Wash / Increment Use Count'}
                    </button>
                </div>

                {/* Firmware & Hardware Specs */}
                {selectedDevice.firmware_version?.length || selectedDevice.flow_cell_connector || selectedDevice.flow_cell.asic_version ? (
                    <div className="rounded-md border border-[var(--border-primary)] bg-[var(--bg-primary)] p-2 text-[11px]">
                        <div className="flex flex-wrap gap-x-4 gap-y-1">
                            {selectedDevice.flow_cell_connector ? <span>Connector: <strong className="text-[var(--text-primary)]">{selectedDevice.flow_cell_connector}</strong></span> : null}
                            {selectedDevice.flow_cell.asic_version ? <span>ASIC: <strong className="text-[var(--text-primary)]">{selectedDevice.flow_cell.asic_version}</strong></span> : null}
                            {selectedDevice.flow_cell.sample_rate ? <span>Sample rate: <strong className="text-[var(--text-primary)]">{selectedDevice.flow_cell.sample_rate} Hz</strong></span> : null}
                        </div>
                        {selectedDevice.firmware_version?.length ? (
                            <div className="mt-1 flex flex-wrap gap-2">
                                {selectedDevice.firmware_version.map((fw) => (
                                    <span key={`${fw.component}-${fw.version}`} className="font-mono">
                                        {fw.component}: {fw.version}
                                    </span>
                                ))}
                            </div>
                        ) : null}
                    </div>
                ) : null}

                <OntPositionAdvancedControls
                    selectedDevice={selectedDevice}
                    onFeedback={onFeedback}
                    onRefreshDevices={onRefreshDevices}
                />
            </div>
        </details>
    );
}

export interface OntPositionSimulatedDevicesProps {
    simulatedDevices: OntLiveDevice[];
    onFeedback: (message: string) => void;
    onRefreshDevices: () => void;
}

export function OntPositionSimulatedDevices({
    simulatedDevices,
    onFeedback,
    onRefreshDevices,
}: OntPositionSimulatedDevicesProps) {
    const [simDeviceType, setSimDeviceType] = useState<'minion' | 'promethion' | 'p2'>('minion');
    const [simDeviceName, setSimDeviceName] = useState('');

    const addSimMutation = useMutation({
        mutationFn: async () => (await addOntSimulatedDevice({
            device_type: simDeviceType,
            ...(simDeviceName.trim() ? { name: simDeviceName.trim() } : {}),
        })).data,
        onSuccess: (res) => {
            setSimDeviceName('');
            onFeedback(`Added simulated ${res.device_type ?? simDeviceType} device ${res.name}.`);
            onRefreshDevices();
        },
        onError: (err) => onFeedback(errorDetail(err, 'Could not add simulated device.')),
    });

    const removeSimMutation = useMutation({
        mutationFn: async (name: string) => (await removeOntSimulatedDevice(name)).data,
        onSuccess: (res) => {
            onFeedback(`Removed simulated device ${res.name}.`);
            onRefreshDevices();
        },
        onError: (err) => onFeedback(errorDetail(err, 'Could not remove simulated device.')),
    });

    return (
        <details className="rounded-xl border border-[var(--border-primary)] bg-[var(--bg-primary)] p-4 text-xs text-[var(--text-secondary)]">
            <summary className="cursor-pointer font-semibold text-[var(--text-primary)]">
                Simulated Devices Manager{simulatedDevices.length ? ` (${simulatedDevices.length} active)` : ''}
            </summary>
            <div className="mt-3 space-y-3">
                <div className="flex flex-wrap items-end gap-2">
                    <label className="block">
                        Device type
                        <select
                            aria-label="Simulated device type"
                            value={simDeviceType}
                            onChange={(e) => setSimDeviceType(e.target.value as 'minion' | 'promethion' | 'p2')}
                            className="mt-1 block rounded-md border border-[var(--border-primary)] bg-[var(--bg-secondary)] px-2.5 py-1.5 text-xs text-[var(--text-primary)]"
                        >
                            <option value="minion">MinION</option>
                            <option value="promethion">PromethION</option>
                            <option value="p2">PromethION P2</option>
                        </select>
                    </label>
                    <label className="block">
                        Name (optional)
                        <input
                            aria-label="Simulated device name"
                            type="text"
                            placeholder="e.g. MS00001"
                            value={simDeviceName}
                            onChange={(e) => setSimDeviceName(e.target.value)}
                            className="mt-1 block w-36 rounded-md border border-[var(--border-primary)] bg-[var(--bg-secondary)] px-2.5 py-1.5 font-mono text-xs text-[var(--text-primary)]"
                        />
                    </label>
                    <button
                        type="button"
                        disabled={addSimMutation.isPending}
                        onClick={() => addSimMutation.mutate()}
                        className="rounded-md bg-[var(--accent-primary)] px-3 py-1.5 text-xs font-semibold text-[var(--text-on-accent)] disabled:opacity-50"
                    >
                        {addSimMutation.isPending ? 'Adding…' : 'Add Simulated Position'}
                    </button>
                </div>

                {simulatedDevices.length ? (
                    <div className="space-y-1.5">
                        <div className="font-semibold text-[var(--text-primary)]">Active simulated positions</div>
                        <div className="flex flex-wrap gap-2">
                            {simulatedDevices.map((sim) => (
                                <div key={sim.position} className="flex items-center gap-2 rounded-lg border border-[var(--border-primary)] bg-[var(--bg-secondary)] px-2.5 py-1">
                                    <span className="font-mono font-semibold text-[var(--text-primary)]">{sim.position}</span>
                                    <span>({deviceTypeBadge(sim.device_type).label})</span>
                                    <button
                                        type="button"
                                        disabled={removeSimMutation.isPending}
                                        onClick={() => {
                                            if (window.confirm(`Remove simulated device ${sim.position} from MinKNOW?`)) {
                                                removeSimMutation.mutate(sim.position);
                                            }
                                        }}
                                        className="font-semibold text-[var(--error)] hover:underline disabled:opacity-50"
                                    >
                                        Remove
                                    </button>
                                </div>
                            ))}
                        </div>
                    </div>
                ) : (
                    <p>No simulated devices currently attached in MinKNOW.</p>
                )}
            </div>
        </details>
    );
}
