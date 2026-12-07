import { useEffect, useState } from 'react';
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import {
    dumpOntPositionState,
    fetchOntPositionAnalysisState,
    fetchOntPositionOutputDirectories,
    resetOntPositionDeviceSettings,
    restartOntDeviceAdminService,
    sendOntPositionLogNote,
    setOntPositionAnalysisState,
    setOntPositionBiasVoltage,
    setOntPositionReadsDirectory,
    setOntPositionSampleRate,
    type OntLiveDevice,
    type OntLogNoteSeverity,
} from '../../lib/api';
import { errorDetail } from './ontPositionHelpers';

export interface OntPositionAdvancedControlsProps {
    selectedDevice: OntLiveDevice;
    onFeedback: (message: string) => void;
    onRefreshDevices: () => void;
}

export default function OntPositionAdvancedControls({
    selectedDevice,
    onFeedback,
    onRefreshDevices,
}: OntPositionAdvancedControlsProps) {
    const queryClient = useQueryClient();
    const pos = selectedDevice.position;

    const [isOpen, setIsOpen] = useState(false);
    const [readsDir, setReadsDir] = useState('');
    const [noteSeverity, setNoteSeverity] = useState<OntLogNoteSeverity>('info');
    const [noteMessage, setNoteMessage] = useState('');
    const [biasVoltage, setBiasVoltage] = useState('');
    const [sampleRate, setSampleRate] = useState('');

    useEffect(() => {
        setBiasVoltage(selectedDevice.bias_voltage != null ? String(selectedDevice.bias_voltage) : '');
        setSampleRate(selectedDevice.flow_cell.sample_rate != null ? String(selectedDevice.flow_cell.sample_rate) : '');
    }, [selectedDevice.position, selectedDevice.bias_voltage, selectedDevice.flow_cell.sample_rate]);

    const outputDirsQuery = useQuery({
        queryKey: ['ont-position-output-directories', pos],
        queryFn: async () => (await fetchOntPositionOutputDirectories(pos)).data,
        enabled: isOpen && Boolean(pos) && typeof fetchOntPositionOutputDirectories === 'function',
        retry: false,
    });

    const analysisStateQuery = useQuery({
        queryKey: ['ont-position-analysis-state', pos],
        queryFn: async () => (await fetchOntPositionAnalysisState(pos)).data,
        enabled: isOpen && Boolean(pos) && typeof fetchOntPositionAnalysisState === 'function',
        retry: false,
    });

    useEffect(() => {
        if (outputDirsQuery.data?.reads) {
            setReadsDir(outputDirsQuery.data.reads);
        }
    }, [pos, outputDirsQuery.data?.reads]);

    const setReadsDirMutation = useMutation({
        mutationFn: async (path: string) => (await setOntPositionReadsDirectory(pos, path)).data,
        onSuccess: (res) => {
            onFeedback(res.detail || `Updated reads directory on ${pos}.`);
            void queryClient.invalidateQueries({ queryKey: ['ont-position-output-directories', pos] });
        },
        onError: (err) => onFeedback(errorDetail(err, 'Could not update reads directory.')),
    });

    const sendLogNoteMutation = useMutation({
        mutationFn: async () => (await sendOntPositionLogNote(pos, {
            message: noteMessage.trim(),
            severity: noteSeverity,
        })).data,
        onSuccess: (res) => {
            setNoteMessage('');
            onFeedback(res.detail || `Sent ${noteSeverity} log note to ${pos}.`);
        },
        onError: (err) => onFeedback(errorDetail(err, 'Could not send operator log note.')),
    });

    const dumpStateMutation = useMutation({
        mutationFn: async () => (await dumpOntPositionState(pos)).data,
        onSuccess: (res) => {
            const ref = res.path || res.dump_id || res.id;
            onFeedback(res.detail || (ref ? `Dumped device state for ${pos} (${ref}).` : `Dumped device state for ${pos}.`));
        },
        onError: (err) => onFeedback(errorDetail(err, 'Could not dump device state.')),
    });

    const setBiasVoltageMutation = useMutation({
        mutationFn: async (voltage: number) => (await setOntPositionBiasVoltage(pos, voltage)).data,
        onSuccess: (res) => {
            onFeedback(res.detail || `Updated bias voltage to ${biasVoltage} mV on ${pos}.`);
            onRefreshDevices();
        },
        onError: (err) => onFeedback(errorDetail(err, 'Could not update bias voltage.')),
    });

    const setSampleRateMutation = useMutation({
        mutationFn: async (rate: number) => (await setOntPositionSampleRate(pos, rate)).data,
        onSuccess: (res) => {
            onFeedback(res.detail || `Updated sample rate to ${sampleRate} Hz on ${pos}.`);
            onRefreshDevices();
        },
        onError: (err) => onFeedback(errorDetail(err, 'Could not update sample rate.')),
    });

    const setAnalysisStateMutation = useMutation({
        mutationFn: async (enable: boolean) => (await setOntPositionAnalysisState(pos, enable)).data,
        onSuccess: (res, enable) => {
            onFeedback(res.detail || `Analysis pipeline ${enable ? 'enabled' : 'disabled'} on ${pos}.`);
            void queryClient.invalidateQueries({ queryKey: ['ont-position-analysis-state', pos] });
        },
        onError: (err) => onFeedback(errorDetail(err, 'Could not update analysis pipeline state.')),
    });

    const resetSettingsMutation = useMutation({
        mutationFn: async () => (await resetOntPositionDeviceSettings(pos)).data,
        onSuccess: (res) => {
            onFeedback(res.detail || `Reset device settings on ${pos}.`);
            onRefreshDevices();
        },
        onError: (err) => onFeedback(errorDetail(err, 'Could not reset device settings.')),
    });

    const restartAdminMutation = useMutation({
        mutationFn: async () => (await restartOntDeviceAdminService()).data,
        onSuccess: (res) => {
            onFeedback(res.detail || 'Requested MinKNOW device admin service restart.');
            onRefreshDevices();
        },
        onError: (err) => onFeedback(errorDetail(err, 'Could not restart device admin service.')),
    });

    const parsedVoltage = Number(biasVoltage);
    const voltageValid = biasVoltage.trim() !== '' && Number.isFinite(parsedVoltage);
    const parsedRate = Number(sampleRate);
    const rateValid = sampleRate.trim() !== '' && Number.isFinite(parsedRate) && parsedRate > 0;
    const analysisEnabled = analysisStateQuery.data?.enabled ?? analysisStateQuery.data?.enable;
    const dirs = outputDirsQuery.data;

    return (
        <details
            open={isOpen}
            onToggle={(e) => setIsOpen(e.currentTarget.open)}
            className="rounded-md border border-[var(--border-primary)] bg-[var(--bg-primary)] p-2.5"
        >
            <summary className="cursor-pointer font-semibold text-[var(--text-primary)]">
                Advanced Instrument &amp; Admin Controls ({pos})
            </summary>
            <div className="mt-3 space-y-3">
                {/* Output / Reads Directory */}
                <div className="space-y-1.5 border-b border-[var(--border-primary)] pb-3">
                    <div className="flex items-center justify-between">
                        <span className="font-semibold text-[var(--text-primary)]">Output &amp; Reads Directory</span>
                        <button type="button" onClick={() => void outputDirsQuery.refetch()} className="text-[11px] text-[var(--text-action)] hover:underline">
                            Refresh
                        </button>
                    </div>
                    {dirs ? (
                        <div className="space-y-0.5 text-[11px] font-mono">
                            {dirs.output ? <div>Output: <span className="text-[var(--text-primary)]">{dirs.output}</span></div> : null}
                            {dirs.reads ? <div>Reads: <span className="text-[var(--text-primary)]">{dirs.reads}</span></div> : null}
                            {dirs.logs ? <div>Logs: <span className="text-[var(--text-primary)]">{dirs.logs}</span></div> : null}
                        </div>
                    ) : outputDirsQuery.isLoading ? (
                        <p className="text-[11px]">Loading output directories…</p>
                    ) : null}
                    <div className="flex flex-wrap items-end gap-2">
                        <label className="block flex-1 min-w-[200px]">
                            Reads directory
                            <input
                                aria-label="Reads output directory"
                                type="text"
                                placeholder="/var/lib/minknow/data"
                                value={readsDir}
                                onChange={(e) => setReadsDir(e.target.value)}
                                className="mt-1 block w-full rounded-md border border-[var(--border-primary)] bg-[var(--bg-secondary)] px-2.5 py-1 font-mono text-xs text-[var(--text-primary)]"
                            />
                        </label>
                        <button
                            type="button"
                            disabled={!readsDir.trim() || setReadsDirMutation.isPending}
                            onClick={() => setReadsDirMutation.mutate(readsDir.trim())}
                            className="rounded-md border border-[var(--border-primary)] bg-[var(--bg-secondary)] px-2.5 py-1.5 text-xs font-medium text-[var(--text-primary)] hover:bg-[var(--bg-tertiary)] disabled:opacity-50"
                        >
                            {setReadsDirMutation.isPending ? 'Updating…' : 'Update Reads Directory'}
                        </button>
                    </div>
                </div>

                {/* Operator Log Note */}
                <div className="space-y-1.5 border-b border-[var(--border-primary)] pb-3">
                    <div className="font-semibold text-[var(--text-primary)]">Operator Log Note</div>
                    <div className="flex flex-wrap items-end gap-2">
                        <label className="block">
                            Severity
                            <select
                                aria-label="Log note severity"
                                value={noteSeverity}
                                onChange={(e) => setNoteSeverity(e.target.value as OntLogNoteSeverity)}
                                className="mt-1 block rounded-md border border-[var(--border-primary)] bg-[var(--bg-secondary)] px-2 py-1 text-xs text-[var(--text-primary)]"
                            >
                                <option value="info">Info</option>
                                <option value="warning">Warning</option>
                                <option value="error">Error</option>
                            </select>
                        </label>
                        <label className="block flex-1 min-w-[200px]">
                            Message
                            <input
                                aria-label="Operator log note message"
                                type="text"
                                placeholder="Enter note to record in MinKNOW log"
                                value={noteMessage}
                                onChange={(e) => setNoteMessage(e.target.value)}
                                className="mt-1 block w-full rounded-md border border-[var(--border-primary)] bg-[var(--bg-secondary)] px-2.5 py-1 text-xs text-[var(--text-primary)]"
                            />
                        </label>
                        <button
                            type="button"
                            disabled={!noteMessage.trim() || sendLogNoteMutation.isPending}
                            onClick={() => sendLogNoteMutation.mutate()}
                            className="rounded-md bg-[var(--accent-primary)] px-3 py-1.5 text-xs font-semibold text-[var(--text-on-accent)] disabled:opacity-50"
                        >
                            {sendLogNoteMutation.isPending ? 'Sending…' : 'Send Log Note'}
                        </button>
                    </div>
                </div>

                {/* Manual Bias Voltage & Sample Rate Overrides */}
                <div className="flex flex-wrap items-end gap-3 border-b border-[var(--border-primary)] pb-3">
                    <div className="flex items-end gap-2">
                        <label className="block">
                            Bias voltage (mV)
                            <input
                                aria-label="Manual bias voltage (mV)"
                                type="number"
                                step={5}
                                value={biasVoltage}
                                onChange={(e) => setBiasVoltage(e.target.value)}
                                className="mt-1 block w-28 rounded-md border border-[var(--border-primary)] bg-[var(--bg-secondary)] px-2.5 py-1 text-xs text-[var(--text-primary)]"
                            />
                        </label>
                        <button
                            type="button"
                            disabled={!voltageValid || setBiasVoltageMutation.isPending}
                            onClick={() => setBiasVoltageMutation.mutate(parsedVoltage)}
                            className="rounded-md border border-[var(--border-primary)] bg-[var(--bg-secondary)] px-2.5 py-1.5 text-xs font-medium text-[var(--text-primary)] hover:bg-[var(--bg-tertiary)] disabled:opacity-50"
                        >
                            {setBiasVoltageMutation.isPending ? 'Applying…' : 'Set Bias Voltage'}
                        </button>
                    </div>
                    <div className="flex items-end gap-2">
                        <label className="block">
                            Sample rate (Hz)
                            <input
                                aria-label="Manual sample rate (Hz)"
                                type="number"
                                min={1000}
                                step={100}
                                value={sampleRate}
                                onChange={(e) => setSampleRate(e.target.value)}
                                className="mt-1 block w-28 rounded-md border border-[var(--border-primary)] bg-[var(--bg-secondary)] px-2.5 py-1 text-xs text-[var(--text-primary)]"
                            />
                        </label>
                        <button
                            type="button"
                            disabled={!rateValid || setSampleRateMutation.isPending}
                            onClick={() => setSampleRateMutation.mutate(parsedRate)}
                            className="rounded-md border border-[var(--border-primary)] bg-[var(--bg-secondary)] px-2.5 py-1.5 text-xs font-medium text-[var(--text-primary)] hover:bg-[var(--bg-tertiary)] disabled:opacity-50"
                        >
                            {setSampleRateMutation.isPending ? 'Applying…' : 'Set Sample Rate'}
                        </button>
                    </div>
                </div>

                {/* Analysis Pipeline & State Dump */}
                <div className="flex flex-wrap items-center justify-between gap-2 border-b border-[var(--border-primary)] pb-3">
                    <div className="flex flex-wrap items-center gap-2">
                        <span className="font-semibold text-[var(--text-primary)]">
                            Analysis pipeline: {analysisEnabled === true ? 'Enabled' : analysisEnabled === false ? 'Disabled' : 'Unknown'}
                        </span>
                        <button
                            type="button"
                            disabled={setAnalysisStateMutation.isPending}
                            onClick={() => setAnalysisStateMutation.mutate(!(analysisEnabled ?? false))}
                            className="rounded-md border border-[var(--border-primary)] bg-[var(--bg-secondary)] px-2.5 py-1 text-xs font-medium text-[var(--text-primary)] hover:bg-[var(--bg-tertiary)] disabled:opacity-50"
                        >
                            {setAnalysisStateMutation.isPending
                                ? 'Updating…'
                                : analysisEnabled
                                    ? 'Disable Analysis Pipeline'
                                    : 'Enable Analysis Pipeline'}
                        </button>
                    </div>
                    <button
                        type="button"
                        disabled={dumpStateMutation.isPending}
                        onClick={() => dumpStateMutation.mutate()}
                        className="rounded-md border border-[var(--border-primary)] bg-[var(--bg-secondary)] px-2.5 py-1 text-xs font-medium text-[var(--text-primary)] hover:bg-[var(--bg-tertiary)] disabled:opacity-50"
                    >
                        {dumpStateMutation.isPending ? 'Dumping…' : 'Dump Device State'}
                    </button>
                </div>

                {/* Destructive / Admin Actions */}
                <div className="flex flex-wrap items-center gap-2">
                    <button
                        type="button"
                        disabled={resetSettingsMutation.isPending}
                        onClick={() => {
                            if (window.confirm(`Reset MinKNOW device settings to defaults on ${pos}?`)) {
                                resetSettingsMutation.mutate();
                            }
                        }}
                        className="rounded-md border border-[color-mix(in_srgb,var(--warning)_45%,transparent)] px-2.5 py-1.5 text-xs font-semibold text-[var(--warning)] hover:bg-[color-mix(in_srgb,var(--warning)_10%,transparent)] disabled:opacity-50"
                    >
                        {resetSettingsMutation.isPending ? 'Resetting…' : 'Reset Device Settings'}
                    </button>
                    <button
                        type="button"
                        disabled={restartAdminMutation.isPending}
                        onClick={() => {
                            if (window.confirm('Restart the MinKNOW device admin service? Active device connections may briefly interrupt.')) {
                                restartAdminMutation.mutate();
                            }
                        }}
                        className="rounded-md border border-[color-mix(in_srgb,var(--error)_45%,transparent)] px-2.5 py-1.5 text-xs font-semibold text-[var(--error)] hover:bg-[color-mix(in_srgb,var(--error)_10%,transparent)] disabled:opacity-50"
                    >
                        {restartAdminMutation.isPending ? 'Restarting…' : 'Restart Device Admin Service'}
                    </button>
                </div>
            </div>
        </details>
    );
}
