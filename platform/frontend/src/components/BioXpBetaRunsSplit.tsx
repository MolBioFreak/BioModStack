import type { RefObject } from 'react';
import type { BioXpWorkflowJob } from '../lib/bioxpClient';
import type { MethodCompile, MethodRun, MethodValue } from '../lib/bioxpMethods';
import type { HolderTarget } from '../lib/bioxpWorkflowDeck';
import { BioXpCopyId } from './BioXpCopyId';
import { MethodFields, object } from './BioXpMethodFields';
import { occurrenceSteps } from './BioXpMethodPlanSummary';
import { BioXpMethodApplicationFields, BioXpMethodProgress } from './BioXpMethodPreview';
import { BioXpWorkflowJobMonitor } from './BioXpWorkflowJobMonitor';

export interface BetaRunEntry {
    jobId: string;
    key: string;
    generation: number;
    snapshot: MethodValue;
    refused?: boolean;
    name: string;
    startedAt: string;
    saved?: { id: string; revision: number } | null;
}

export type BetaRobotJob = MethodRun & {
    method_name?: string | null;
    created_at?: string;
};

export interface BioXpBetaRunsSplitProps {
    history: BetaRunEntry[];
    robotJobs: BetaRobotJob[];
    runsLoading: boolean;
    runsSearch: string;
    runsOffset: number;
    onRunsSearchChange: (search: string) => void;
    onRunsOffsetChange: (offset: number) => void;
    onRefreshRuns: () => void;
    discoveryError: string | null;
    run: BetaRunEntry | null;
    runTitle: string;
    runStatus: string;
    runPhase: string | null;
    runIsTerminal: boolean;
    runPending: boolean;
    runMessage: string | null;
    runContext: MethodValue | undefined;
    runContextError: boolean;
    liveObservation: unknown;
    accepted: MethodRun | null;
    visibleReport: MethodValue | null;
    provenance: MethodValue[];
    occurrence: string;
    nativeAction: string;
    recoveryInitialState: unknown;
    recoveryEvidence: MethodValue | null;
    onOccurrenceChange: (value: string) => void;
    onNativeActionChange: (value: string) => void;
    onRecoveryInitialStateChange: (value: unknown) => void;
    onSelectHistory: (entry: BetaRunEntry) => void;
    onSelectRobotJob: (job: BetaRobotJob) => void;
    onClone: () => void;
    onLoadReport: () => void;
    onExportJson: () => void;
    onCreateRecovery: () => void;
    onHeld: () => void;
    onObserved: (job: unknown) => void;
    jobDisplayName: (job: BetaRobotJob) => string;
    formatWhen: (iso: unknown) => string;
    generation: number;
    connected: boolean;
    controlsEnabled: boolean;
    visible: boolean;
    busy: boolean;
    storageBusy: boolean;
    busyRef: RefObject<boolean>;
    onBusyChange: (busy: boolean) => void;
    holderTargets?: HolderTarget[];
}

export function runStatusTone(status: string, phase?: string | null): 'running' | 'hold' | 'completed' | 'failed' | 'interrupted' | 'neutral' {
    const s = status.toLowerCase();
    const p = (phase ?? '').toLowerCase();
    if (p === 'waiting' || s === 'waiting' || s === 'paused' || s === 'hold') return 'hold';
    if (s === 'completed' || s === 'succeeded') return 'completed';
    if (s === 'failed' || s === 'error' || s === 'not started' || s === 'refused') return 'failed';
    if (s === 'interrupted' || s === 'aborted' || s === 'stopped' || s === 'cancelled') return 'interrupted';
    if (s === 'running' || s === 'dispatched' || s === 'queued' || s === 'issued_pending' || s === 'interrupting') return 'running';
    return 'neutral';
}

export function BioXpBetaRunsSplit({
    history,
    robotJobs,
    runsLoading,
    runsSearch,
    runsOffset,
    onRunsSearchChange,
    onRunsOffsetChange,
    onRefreshRuns,
    discoveryError,
    run,
    runTitle,
    runStatus,
    runPhase,
    runIsTerminal,
    runPending,
    runMessage,
    runContext,
    runContextError,
    liveObservation,
    accepted,
    visibleReport,
    provenance,
    occurrence,
    nativeAction,
    recoveryInitialState,
    recoveryEvidence,
    onOccurrenceChange,
    onNativeActionChange,
    onRecoveryInitialStateChange,
    onSelectHistory,
    onSelectRobotJob,
    onClone,
    onLoadReport,
    onExportJson,
    onCreateRecovery,
    onHeld,
    onObserved,
    jobDisplayName,
    formatWhen,
    generation,
    connected,
    controlsEnabled,
    visible,
    busy,
    storageBusy,
    busyRef,
    onBusyChange,
    holderTargets,
}: BioXpBetaRunsSplitProps) {
    const historyById = new Map(history.map(entry => [entry.jobId, entry]));
    const robotIds = new Set(robotJobs.map(job => job.job_id));
    const searchLower = runsSearch.trim().toLowerCase();

    // Browser-started runs that aren't currently in the robot page (e.g., refused or newly submitted)
    const browserOnly = history.filter(entry =>
        !robotIds.has(entry.jobId)
        && (!searchLower || entry.name.toLowerCase().includes(searchLower) || entry.jobId.toLowerCase().includes(searchLower)),
    );

    const statusBadgeText = run?.refused
        ? 'not started'
        : runPhase === 'waiting'
            ? 'hold'
            : runStatus || 'checking';
    const headerTone = runStatusTone(statusBadgeText, runPhase);
    const liveMatchesRun = object(liveObservation).job_id === run?.jobId;

    return (
        <div className="bx-beta-runs-split" data-testid="beta-runs-split">
            <aside className="bx-beta-runs-master" aria-label="Recent robot jobs">
                <header className="bx-beta-runs-master-head">
                    <div>
                        <h3>Recent robot jobs</h3>
                        <small>{robotJobs.length + browserOnly.length} shown</small>
                    </div>
                    <button type="button" disabled={!connected || runsLoading} onClick={onRefreshRuns}>
                        {runsLoading ? 'Refreshing…' : 'Refresh'}
                    </button>
                </header>

                <div className="bx-beta-runs-search">
                    <input
                        aria-label="Run search"
                        type="search"
                        placeholder="Search runs by method or ID…"
                        value={runsSearch}
                        onChange={e => {
                            onRunsSearchChange(e.target.value);
                            onRunsOffsetChange(0);
                        }}
                    />
                </div>

                {discoveryError && (
                    <p role="status" className="bx-beta-runs-alert">
                        Discovery unavailable: {discoveryError}
                    </p>
                )}

                <div className="bx-beta-runs-list" role="list">
                    {browserOnly.map(entry => {
                        const status = entry.refused ? 'not started' : 'submitted';
                        const tone = runStatusTone(status);
                        const selected = run?.jobId === entry.jobId;
                        return (
                            <button
                                key={`local-${entry.jobId}`}
                                type="button"
                                role="listitem"
                                className={`bx-beta-run-row${selected ? ' is-selected' : ''}`}
                                aria-pressed={selected}
                                onClick={() => onSelectHistory(entry)}
                            >
                                <div className="bx-beta-run-row-top">
                                    <strong>{entry.name}</strong>
                                    <span className={`bx-beta-status-pill is-${tone}`}>{status}</span>
                                </div>
                                <div className="bx-beta-run-row-meta">
                                    <span>{formatWhen(entry.startedAt)}</span>
                                    <span className="bx-beta-origin-tag">This browser</span>
                                </div>
                            </button>
                        );
                    })}

                    {robotJobs.map(job => {
                        const local = historyById.get(job.job_id);
                        const title = jobDisplayName(job);
                        const phase = String(object(object(object(job.execution).runtime_state).workflow).phase ?? '');
                        const pillText = phase === 'waiting' ? 'waiting' : String(job.status || 'unknown');
                        const tone = runStatusTone(pillText, phase);
                        const selected = run?.jobId === job.job_id;
                        return (
                            <button
                                key={job.job_id}
                                type="button"
                                role="listitem"
                                className={`bx-beta-run-row${selected ? ' is-selected' : ''}`}
                                aria-pressed={selected}
                                onClick={() => onSelectRobotJob(job)}
                            >
                                <div className="bx-beta-run-row-top">
                                    <strong>{title}</strong>
                                    <span className={`bx-beta-status-pill is-${tone}`}>{pillText}</span>
                                </div>
                                <div className="bx-beta-run-row-meta">
                                    <span>{formatWhen(job.created_at ?? local?.startedAt)}</span>
                                    {local && <span className="bx-beta-origin-tag">This browser</span>}
                                </div>
                            </button>
                        );
                    })}

                    {browserOnly.length === 0 && robotJobs.length === 0 && (
                        <p className="bx-beta-runs-empty">
                            {connected ? 'No matching runs found.' : 'Connect to the robot to load recent jobs.'}
                        </p>
                    )}
                </div>

                <footer className="bx-beta-runs-pager">
                    <button
                        type="button"
                        disabled={runsOffset === 0}
                        onClick={() => onRunsOffsetChange(Math.max(0, runsOffset - 25))}
                    >
                        Previous
                    </button>
                    <span>Page {Math.floor(runsOffset / 25) + 1}</span>
                    <button
                        type="button"
                        disabled={runsOffset >= 75 || robotJobs.length < 25}
                        onClick={() => onRunsOffsetChange(Math.min(75, runsOffset + 25))}
                    >
                        Next
                    </button>
                </footer>
            </aside>

            <section className="bx-beta-runs-detail" aria-label={run ? 'Immutable method run' : 'Run details'}>
                {!run ? (
                    <div className="bx-beta-runs-empty-detail">
                        <h3>Select a run</h3>
                        <p>Choose a recent robot job or browser-started run from the list to inspect status, step progress, and reports.</p>
                    </div>
                ) : (
                    <>
                        <header className="bx-beta-run-detail-head">
                            <div className="bx-beta-run-detail-title">
                                <div className="bx-beta-run-detail-heading">
                                    <h3>{runTitle}</h3>
                                    <span className={`bx-beta-status-pill is-${headerTone}`}>{statusBadgeText}</span>
                                </div>
                                <div className="bx-beta-run-detail-sub">
                                    <span>Started {formatWhen(run.startedAt)}</span>
                                    <span>·</span>
                                    <span>{run.saved ? `saved revision ${run.saved.revision}` : Object.keys(run.snapshot).length ? 'unsaved draft' : 'robot run'}</span>
                                    <BioXpCopyId label="job ID" value={run.jobId} />
                                    {run.key && <BioXpCopyId label="request key" value={run.key} />}
                                </div>
                            </div>

                            <div className="bx-beta-run-detail-actions">
                                <button type="button" disabled={storageBusy} onClick={onClone}>
                                    Clone to draft
                                </button>
                                {!run.refused && (
                                    <button type="button" disabled={storageBusy} onClick={onLoadReport}>
                                        {visibleReport ? 'Reload report' : 'Load method report'}
                                    </button>
                                )}
                                <button
                                    type="button"
                                    disabled={!visibleReport && !Object.keys(run.snapshot).length}
                                    onClick={onExportJson}
                                >
                                    Export JSON
                                </button>
                            </div>
                        </header>

                        {runMessage && <p role="status" className="bx-beta-runs-notice">{runMessage}</p>}
                        {runContextError && <p role="status" className="bx-beta-runs-notice">Original method context unavailable; native progress remains visible.</p>}

                        <div className="bx-beta-run-detail-body">
                            {run.refused ? (
                                <p className="bx-beta-refused-banner">
                                    Definite pre-admission refusal; nothing started for this submission. No nonexistent-job polling.
                                </p>
                            ) : (
                                <div className="bx-beta-monitor" data-terminal={runIsTerminal ? 'true' : 'false'}>
                                    <BioXpWorkflowJobMonitor
                                        onHeld={onHeld}
                                        recoveryReport={visibleReport}
                                        onObserved={onObserved}
                                        methodsFacade
                                        visible={visible}
                                        jobId={run.jobId}
                                        generation={generation}
                                        connected={connected}
                                        controlsEnabled={controlsEnabled}
                                        busyRef={busyRef}
                                        onBusyChange={onBusyChange}
                                        submitting={busy}
                                        pending={runPending}
                                        acceptedJob={accepted as BioXpWorkflowJob | null}
                                    />
                                </div>
                            )}

                            {liveMatchesRun && !visibleReport && (
                                <BioXpMethodProgress
                                    report={object(object(object(liveObservation).execution).runtime_state)}
                                    context={runContext}
                                    holderTargets={holderTargets}
                                />
                            )}

                            {visibleReport && (
                                <div className="bx-beta-report-section">
                                    <BioXpMethodProgress report={visibleReport} context={runContext} holderTargets={holderTargets} />
                                    <BioXpMethodApplicationFields value={visibleReport} />

                                    <section className="bx-beta-recovery-card" aria-label="Create recovery draft">
                                            <h4>Create recovery draft</h4>
                                            <div className="bx-beta-recovery-fields">
                                                <label>
                                                    <span>Exact recovery occurrence</span>
                                                    <select
                                                        aria-label="Exact recovery occurrence"
                                                        value={occurrence}
                                                        onChange={e => {
                                                            onOccurrenceChange(e.target.value);
                                                            onNativeActionChange('');
                                                        }}
                                                    >
                                                        <option value="">Select original occurrence…</option>
                                                        {provenance.map((p, index) => (
                                                            <option key={String(object(p).occurrence_id)} value={String(object(p).occurrence_id)}>
                                                                Step {index + 1}: {occurrenceSteps({ provenance } as MethodCompile, object(object(visibleReport.method_snapshot).method)).get(String(object(p).occurrence_id))?.label ?? String(object(p).step_id ?? 'step')}
                                                            </option>
                                                        ))}
                                                    </select>
                                                </label>
                                                <label>
                                                    <span>Exact native action</span>
                                                    <select
                                                        aria-label="Recovery native action"
                                                        value={nativeAction}
                                                        onChange={e => onNativeActionChange(e.target.value)}
                                                    >
                                                        <option value="">Whole authored occurrence</option>
                                                        {provenance
                                                            .filter(p => p.occurrence_id === occurrence)
                                                            .flatMap(p => Array.isArray(p.native_action_ids) ? p.native_action_ids : [])
                                                            .map((action, index) => (
                                                                <option key={String(action)} value={String(action)}>
                                                                    Robot action {index + 1}
                                                                </option>
                                                            ))}
                                                    </select>
                                                </label>
                                                <button
                                                    type="button"
                                                    className="primary"
                                                    disabled={storageBusy || !occurrence}
                                                    onClick={onCreateRecovery}
                                                >
                                                    Create recovery draft
                                                </button>
                                            </div>
                                            <details className="bx-beta-recovery-assumptions">
                                                <summary>Override initial assumptions</summary>
                                                <MethodFields
                                                    label="Recovery initial assumptions"
                                                    value={recoveryInitialState}
                                                    onChange={onRecoveryInitialStateChange}
                                                />
                                            </details>
                                            {recoveryEvidence && <p role="status">Recovery draft prepared from the original run.</p>}
                                        </section>
                                </div>
                            )}
                        </div>
                    </>
                )}
            </section>
        </div>
    );
}
