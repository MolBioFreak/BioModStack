import { useState } from 'react';
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import {
    adoptOntPositionRun,
    clearOntPositionHistory,
    fetchOntFlowCellChecks,
    fetchOntHardwareChecks,
    fetchOntPositionMinknowRuns,
    stopOntHardwareCheck,
    type OntInstrumentRun,
    type OntLiveDevice,
} from '../../lib/api';
import OntRunLiveStats from './OntRunLiveStats';
import type { OntReportModalTarget } from './OntRunReportModal';
import { errorDetail, formatDuration, formatEpoch } from './ontPositionHelpers';

export interface OntPositionDiagnosticsAndRunsProps {
    selectedDevice: OntLiveDevice;
    showFccHistory: boolean;
    onToggleFccHistory: () => void;
    showHwChecks: boolean;
    onToggleHwChecks: () => void;
    startedHwCheckId: string | null;
    trackedActivePositions: Set<string>;
    exactDomainExperimentId: string | null;
    selectedSampleId: string | null;
    onFeedback: (message: string) => void;
    onRefreshDevices: () => void;
    onRunAdopted: (run: OntInstrumentRun) => void;
    onOpenReport: (target: OntReportModalTarget) => void;
}

export default function OntPositionDiagnosticsAndRuns({
    selectedDevice,
    showFccHistory,
    onToggleFccHistory,
    showHwChecks,
    onToggleHwChecks,
    startedHwCheckId,
    trackedActivePositions,
    exactDomainExperimentId,
    selectedSampleId,
    onFeedback,
    onRefreshDevices,
    onRunAdopted,
    onOpenReport,
}: OntPositionDiagnosticsAndRunsProps) {
    const queryClient = useQueryClient();
    const pos = selectedDevice.position;
    const [showMinknowRuns, setShowMinknowRuns] = useState(false);

    const fccHistoryQuery = useQuery({
        queryKey: ['ont-flow-cell-checks', pos],
        queryFn: async () => (await fetchOntFlowCellChecks(pos)).data,
        enabled: Boolean(pos) && showFccHistory && typeof fetchOntFlowCellChecks === 'function',
        retry: false,
    });

    const shouldLoadHwChecks = Boolean(pos)
        && typeof fetchOntHardwareChecks === 'function'
        && (
            showHwChecks
            || Boolean(startedHwCheckId)
            || Boolean(selectedDevice.current_protocol?.hardware_check_like)
            || Boolean(selectedDevice.last_hardware_check)
        );

    const hwChecksQuery = useQuery({
        queryKey: ['ont-hardware-checks', pos],
        queryFn: async () => (await fetchOntHardwareChecks(pos)).data,
        enabled: shouldLoadHwChecks,
        retry: false,
        refetchInterval: (query) => {
            const list = query.state.data?.hardware_checks ?? [];
            const active = list.some((item) => !['completed', 'stopped', 'failed', 'finished'].includes(item.state.toLowerCase()));
            return active || Boolean(selectedDevice.current_protocol?.hardware_check_like) ? 3000 : false;
        },
    });

    const minknowRunsQuery = useQuery({
        queryKey: ['ont-position-minknow-runs', pos],
        queryFn: async () => (await fetchOntPositionMinknowRuns(pos)).data,
        enabled: Boolean(pos) && showMinknowRuns && typeof fetchOntPositionMinknowRuns === 'function',
        retry: false,
    });

    const stopHwCheckMutation = useMutation({
        mutationFn: async (checkId: string) => (await stopOntHardwareCheck(checkId)).data,
        onSuccess: () => {
            onFeedback('Stop sent for Hardware Check.');
            onRefreshDevices();
            void queryClient.invalidateQueries({ queryKey: ['ont-hardware-checks', pos] });
        },
        onError: (err) => onFeedback(errorDetail(err, 'Could not stop Hardware Check.')),
    });

    const adoptRunMutation = useMutation({
        mutationFn: async (minknowRunId: string) => (await adoptOntPositionRun(pos, {
            minknow_run_id: minknowRunId,
            ...(exactDomainExperimentId ? { experiment_group: exactDomainExperimentId } : {}),
            ...(selectedSampleId ? { sample_id: selectedSampleId } : {}),
        })).data,
        onSuccess: (run) => {
            onFeedback(`Attached MinKNOW run to BMS (${run.id}).`);
            onRunAdopted(run);
            void queryClient.invalidateQueries({ queryKey: ['ont-position-minknow-runs', pos] });
        },
        onError: (err) => onFeedback(errorDetail(err, 'Could not attach MinKNOW run to BMS.')),
    });

    const clearHistoryMutation = useMutation({
        mutationFn: async () => (await clearOntPositionHistory(pos, { clear_all: true })).data,
        onSuccess: (res) => {
            onFeedback(
                res.detail
                    ? `${res.detail} (Only MinKNOW history metadata was cleared; POD5/FASTQ files were not deleted.)`
                    : `Cleared MinKNOW run history on ${pos}. Only MinKNOW history metadata was cleared; POD5/FASTQ files were not deleted.`,
            );
            void queryClient.invalidateQueries({ queryKey: ['ont-position-minknow-runs', pos] });
        },
        onError: (err) => onFeedback(errorDetail(err, 'Could not clear MinKNOW run history.')),
    });

    const hwChecks = hwChecksQuery.data?.hardware_checks ?? [];
    const activeHwCheck = hwChecks.find((c) => !['completed', 'stopped', 'failed', 'finished'].includes(c.state.toLowerCase()));

    const activeProtocol = selectedDevice.current_protocol ?? null;
    const hasUntrackedActiveRun = Boolean(
        activeProtocol
        && !activeProtocol.hardware_check_like
        && !activeProtocol.platform_qc_like
        && !trackedActivePositions.has(selectedDevice.position),
    );

    return (
        <>
            {activeHwCheck ? (
                <div className="space-y-2 rounded-lg border border-[color-mix(in_srgb,var(--accent-primary)_40%,transparent)] bg-[color-mix(in_srgb,var(--accent-primary)_8%,transparent)] p-3">
                    <div className="flex flex-wrap items-center justify-between gap-2">
                        <span className="font-semibold text-[var(--text-primary)]">
                            Hardware Check Running · {activeHwCheck.progress_percent}%
                        </span>
                        <div className="flex items-center gap-2">
                            <span>ETA: {formatDuration(activeHwCheck.progress_eta_seconds)}</span>
                            <button
                                type="button"
                                disabled={stopHwCheckMutation.isPending}
                                onClick={() => {
                                    if (window.confirm('Stop the active Hardware Check?')) {
                                        stopHwCheckMutation.mutate(activeHwCheck.hardware_check_id);
                                    }
                                }}
                                className="rounded-md border border-[color-mix(in_srgb,var(--error)_45%,transparent)] px-2 py-0.5 text-[11px] font-semibold text-[var(--error)] hover:bg-[color-mix(in_srgb,var(--error)_10%,transparent)]"
                            >
                                {stopHwCheckMutation.isPending ? 'Stopping…' : 'Stop Check'}
                            </button>
                        </div>
                    </div>
                    <div className="h-2 w-full overflow-hidden rounded-full bg-[var(--bg-primary)]">
                        <div
                            className="h-full bg-[var(--accent-primary)] transition-all"
                            style={{ width: `${Math.min(100, Math.max(0, activeHwCheck.progress_percent))}%` }}
                        />
                    </div>
                </div>
            ) : null}

            {/* Diagnostics History Toggle Row */}
            <div className="flex flex-wrap gap-2">
                <button
                    type="button"
                    onClick={onToggleFccHistory}
                    className="rounded-md border border-[var(--border-primary)] bg-[var(--bg-secondary)] px-2.5 py-1 text-[11px] font-medium text-[var(--text-primary)] hover:bg-[var(--bg-tertiary)]"
                >
                    {showFccHistory ? 'Hide Flow Cell Check History' : 'Flow Cell Check History'}
                </button>
                <button
                    type="button"
                    onClick={onToggleHwChecks}
                    className="rounded-md border border-[var(--border-primary)] bg-[var(--bg-secondary)] px-2.5 py-1 text-[11px] font-medium text-[var(--text-primary)] hover:bg-[var(--bg-tertiary)]"
                >
                    {showHwChecks ? 'Hide Hardware Check Results' : 'Hardware Check Results'}
                </button>
                <button
                    type="button"
                    onClick={() => setShowMinknowRuns((v) => !v)}
                    className="rounded-md border border-[var(--border-primary)] bg-[var(--bg-secondary)] px-2.5 py-1 text-[11px] font-medium text-[var(--text-primary)] hover:bg-[var(--bg-tertiary)]"
                >
                    {showMinknowRuns ? 'Hide MinKNOW Runs on Position' : 'MinKNOW Runs on Position'}
                </button>
            </div>

            {showFccHistory ? (
                <div className="space-y-2 rounded-lg border border-[var(--border-primary)] bg-[var(--bg-secondary)] p-3">
                    <div className="flex items-center justify-between">
                        <span className="font-semibold text-[var(--text-primary)]">Flow Cell Check History</span>
                        <button type="button" onClick={() => void fccHistoryQuery.refetch()} className="text-[11px] text-[var(--text-action)] hover:underline">
                            Refresh
                        </button>
                    </div>
                    {fccHistoryQuery.isLoading ? (
                        <p>Loading Flow Cell Check history…</p>
                    ) : fccHistoryQuery.isError ? (
                        <p className="text-[var(--warning)]">{errorDetail(fccHistoryQuery.error, 'Could not load Flow Cell Checks.')}</p>
                    ) : !(fccHistoryQuery.data?.checks?.length) ? (
                        <p>No Flow Cell Checks recorded on this position.</p>
                    ) : (
                        <div className="overflow-x-auto">
                            <table aria-label="Flow cell check history" className="w-full border-collapse text-left">
                                <thead>
                                    <tr className="border-b border-[var(--border-primary)]">
                                        <th className="px-2 py-1">Flow Cell</th>
                                        <th className="px-2 py-1">Product</th>
                                        <th className="px-2 py-1 text-right">Pores</th>
                                        <th className="px-2 py-1">Result</th>
                                        <th className="px-2 py-1">State</th>
                                        <th className="px-2 py-1">Completed</th>
                                    </tr>
                                </thead>
                                <tbody>
                                    {fccHistoryQuery.data.checks.map((chk) => (
                                        <tr key={chk.run_id} className="border-b border-[var(--border-primary)] text-[var(--text-primary)]">
                                            <td className="px-2 py-1 font-mono">{chk.flow_cell_id ?? '—'}</td>
                                            <td className="px-2 py-1 font-mono">{chk.product_code ?? '—'}</td>
                                            <td className="px-2 py-1 text-right font-semibold tabular-nums">{chk.total_pore_count.toLocaleString('en-US')}</td>
                                            <td className="px-2 py-1">
                                                <span className={chk.passed ? 'font-semibold text-[#4ade80]' : 'font-semibold text-[var(--warning)]'}>
                                                    {chk.passed ? 'Passed' : 'Failed'}
                                                </span>
                                            </td>
                                            <td className="px-2 py-1">{chk.state}</td>
                                            <td className="px-2 py-1 text-[11px] text-[var(--text-secondary)]">{formatEpoch(chk.completed_at ?? chk.started_at)}</td>
                                        </tr>
                                    ))}
                                </tbody>
                            </table>
                        </div>
                    )}
                </div>
            ) : null}

            {showHwChecks ? (
                <div className="space-y-2 rounded-lg border border-[var(--border-primary)] bg-[var(--bg-secondary)] p-3">
                    <div className="flex items-center justify-between">
                        <span className="font-semibold text-[var(--text-primary)]">Hardware Check Results</span>
                        <button type="button" onClick={() => void hwChecksQuery.refetch()} className="text-[11px] text-[var(--text-action)] hover:underline">
                            Refresh
                        </button>
                    </div>
                    {hwChecksQuery.isLoading ? (
                        <p>Loading Hardware Checks…</p>
                    ) : hwChecksQuery.isError ? (
                        <p className="text-[var(--warning)]">{errorDetail(hwChecksQuery.error, 'Could not load Hardware Checks.')}</p>
                    ) : !hwChecks.length ? (
                        <p>No Hardware Checks recorded for this position.</p>
                    ) : (
                        <div className="space-y-2">
                            {hwChecks.map((check) => {
                                const isRunning = !['completed', 'stopped', 'failed', 'finished'].includes(check.state.toLowerCase());
                                return (
                                    <div key={check.hardware_check_id} className="rounded-lg border border-[var(--border-primary)] bg-[var(--bg-primary)] p-2.5">
                                        <div className="flex flex-wrap items-center justify-between gap-2">
                                            <div className="flex flex-wrap items-center gap-2">
                                                <span className="font-mono font-semibold text-[var(--text-primary)]">{check.hardware_check_id}</span>
                                                <span className={`rounded-full border px-2 py-0.5 text-[10px] font-semibold uppercase ${
                                                    check.overall_result === true
                                                        ? 'border-[#2e7d32]/40 bg-[#2e7d32]/10 text-[#4ade80]'
                                                        : check.overall_result === false
                                                            ? 'border-[color-mix(in_srgb,var(--error)_45%,transparent)] bg-[color-mix(in_srgb,var(--error)_10%,transparent)] text-[var(--error)]'
                                                            : 'border-[var(--border-primary)] bg-[var(--bg-secondary)] text-[var(--text-secondary)]'
                                                }`}>
                                                    {check.overall_result === true ? 'PASS' : check.overall_result === false ? 'FAIL' : check.state}
                                                </span>
                                                {isRunning ? <span>{check.progress_percent}% · ETA {formatDuration(check.progress_eta_seconds)}</span> : null}
                                            </div>
                                            <div className="flex items-center gap-1.5">
                                                {isRunning ? (
                                                    <button
                                                        type="button"
                                                        disabled={stopHwCheckMutation.isPending}
                                                        onClick={() => stopHwCheckMutation.mutate(check.hardware_check_id)}
                                                        className="rounded border border-[color-mix(in_srgb,var(--error)_45%,transparent)] px-2 py-0.5 text-[11px] font-semibold text-[var(--error)]"
                                                    >
                                                        Stop
                                                    </button>
                                                ) : null}
                                                <button
                                                    type="button"
                                                    onClick={() => onOpenReport({
                                                        kind: 'hardware_check',
                                                        checkId: check.hardware_check_id,
                                                        title: `Hardware Check Report · ${check.hardware_check_id}`,
                                                    })}
                                                    className="rounded border border-[var(--border-primary)] bg-[var(--bg-secondary)] px-2 py-0.5 text-[11px] font-medium text-[var(--text-primary)] hover:bg-[var(--bg-tertiary)]"
                                                >
                                                    View Hardware Report
                                                </button>
                                            </div>
                                        </div>
                                        {check.positions.length ? (
                                            <div className="mt-1.5 flex flex-wrap gap-2 text-[11px]">
                                                {check.positions.map((p) => (
                                                    <span key={p.position_id} className="rounded bg-[var(--bg-secondary)] px-2 py-0.5">
                                                        <strong className="text-[var(--text-primary)]">{p.position_id}</strong>: {p.status}
                                                        {p.failure_reason ? ` (${p.failure_reason})` : ''}
                                                    </span>
                                                ))}
                                            </div>
                                        ) : null}
                                        <div className="mt-1 text-[10px] text-[var(--text-secondary)]">
                                            Started: {formatEpoch(check.started_at)} · Completed: {formatEpoch(check.completed_at)}
                                        </div>
                                    </div>
                                );
                            })}
                        </div>
                    )}
                </div>
            ) : null}

            {/* External Active MinKNOW Run Detection */}
            {hasUntrackedActiveRun && activeProtocol ? (
                <div className="space-y-2 rounded-xl border border-[color-mix(in_srgb,var(--accent-primary)_45%,transparent)] bg-[color-mix(in_srgb,var(--accent-primary)_6%,transparent)] p-3">
                    <div className="flex flex-wrap items-center justify-between gap-2">
                        <div>
                            <div className="text-xs font-semibold uppercase tracking-wide text-[var(--accent-primary)]">
                                External Active MinKNOW Run on {selectedDevice.position}
                            </div>
                            <p className="text-[11px] text-[var(--text-secondary)]">
                                Run <span className="font-mono text-[var(--text-primary)]">{activeProtocol.run_id}</span> was started outside BMS. Monitor live telemetry, control the run, or attach it to your BMS Project.
                            </p>
                        </div>
                    </div>
                    <OntRunLiveStats
                        position={selectedDevice.position}
                        mode="external"
                        title={`External MinKNOW Run · ${activeProtocol.run_id}`}
                        runStatus={activeProtocol.state ?? undefined}
                        onRunMutated={onRefreshDevices}
                        onOpenReport={() => onOpenReport({
                            kind: 'minknow',
                            position: selectedDevice.position,
                            minknowRunId: activeProtocol.run_id,
                        })}
                        onAdoptRun={() => adoptRunMutation.mutate(activeProtocol.run_id)}
                        adoptingRun={adoptRunMutation.isPending}
                    />
                </div>
            ) : null}

            {/* Recent MinKNOW Runs on Position */}
            {showMinknowRuns ? (
                <div className="space-y-2 rounded-lg border border-[var(--border-primary)] bg-[var(--bg-secondary)] p-3">
                    <div className="flex items-center justify-between gap-2">
                        <span className="font-semibold text-[var(--text-primary)]">
                            Recent MinKNOW Runs on {selectedDevice.position}
                        </span>
                        <div className="flex items-center gap-2">
                            <button
                                type="button"
                                disabled={clearHistoryMutation.isPending}
                                onClick={() => {
                                    if (window.confirm(`Clear MinKNOW run history on ${selectedDevice.position}? This only clears MinKNOW history metadata; POD5/FASTQ output files on disk are not deleted.`)) {
                                        clearHistoryMutation.mutate();
                                    }
                                }}
                                className="rounded border border-[color-mix(in_srgb,var(--warning)_45%,transparent)] px-2 py-0.5 text-[11px] font-medium text-[var(--warning)] hover:bg-[color-mix(in_srgb,var(--warning)_10%,transparent)] disabled:opacity-50"
                            >
                                {clearHistoryMutation.isPending ? 'Clearing…' : 'Clear History'}
                            </button>
                            <button type="button" onClick={() => void minknowRunsQuery.refetch()} className="text-[11px] text-[var(--text-action)] hover:underline">
                                Refresh
                            </button>
                        </div>
                    </div>
                    {minknowRunsQuery.isLoading ? (
                        <p>Loading MinKNOW run history…</p>
                    ) : minknowRunsQuery.isError ? (
                        <p className="text-[var(--warning)]">{errorDetail(minknowRunsQuery.error, 'Could not load MinKNOW runs on this position.')}</p>
                    ) : !(minknowRunsQuery.data?.runs?.length) ? (
                        <p>No MinKNOW protocol runs found on this position.</p>
                    ) : (
                        <div className="space-y-2">
                            {minknowRunsQuery.data.runs.map((run) => (
                                <div key={run.minknow_run_id} className="flex flex-wrap items-center justify-between gap-2 rounded-lg border border-[var(--border-primary)] bg-[var(--bg-primary)] p-2.5">
                                    <div className="space-y-0.5">
                                        <div className="flex flex-wrap items-center gap-1.5">
                                            <span className="font-mono font-semibold text-[var(--text-primary)]">{run.minknow_run_id}</span>
                                            {run.purpose ? <span className="rounded bg-[var(--bg-secondary)] px-1.5 py-0.5 text-[10px]">{run.purpose}</span> : null}
                                            {run.state ? <span className="text-[11px]">{run.state}</span> : null}
                                            {run.already_tracked_bms_run_id ? (
                                                <span className="rounded-full border border-[#2e7d32]/40 bg-[#2e7d32]/10 px-2 py-0.5 text-[10px] font-semibold text-[#4ade80]">
                                                    Tracked in BMS ({run.already_tracked_bms_run_id})
                                                </span>
                                            ) : null}
                                        </div>
                                        <div className="text-[11px] text-[var(--text-secondary)]">
                                            {run.flow_cell_id ? `Flow cell ${run.flow_cell_id}` : ''}
                                            {run.product_code ? ` (${run.product_code})` : ''}
                                            {run.sample_id ? ` · Sample: ${run.sample_id}` : ''}
                                            {run.pqc_result ? ` · ${run.pqc_result.total_pore_count.toLocaleString('en-US')} pores (${run.pqc_result.passed ? 'Pass' : 'Fail'})` : ''}
                                            {' · '}Started: {formatEpoch(run.started_at)}
                                        </div>
                                    </div>
                                    <div className="flex flex-wrap items-center gap-1.5">
                                        <button
                                            type="button"
                                            onClick={() => onOpenReport({
                                                kind: 'minknow',
                                                position: selectedDevice.position,
                                                minknowRunId: run.minknow_run_id,
                                            })}
                                            className="rounded border border-[var(--border-primary)] bg-[var(--bg-secondary)] px-2 py-1 text-[11px] font-medium text-[var(--text-primary)] hover:bg-[var(--bg-tertiary)]"
                                        >
                                            View Report
                                        </button>
                                        {!run.already_tracked_bms_run_id ? (
                                            <button
                                                type="button"
                                                disabled={adoptRunMutation.isPending}
                                                onClick={() => adoptRunMutation.mutate(run.minknow_run_id)}
                                                className="rounded bg-[var(--accent-primary)] px-2.5 py-1 text-[11px] font-semibold text-[var(--text-on-accent)] disabled:opacity-50"
                                            >
                                                {adoptRunMutation.isPending ? 'Attaching…' : 'Attach to BMS Project'}
                                            </button>
                                        ) : null}
                                    </div>
                                </div>
                            ))}
                        </div>
                    )}
                </div>
            ) : null}
        </>
    );
}
