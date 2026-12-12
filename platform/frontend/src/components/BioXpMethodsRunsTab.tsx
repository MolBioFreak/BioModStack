import type { MethodCompile, MethodValue } from '../lib/bioxpMethods';
import { download, reportProvenance, when } from '../lib/bioxpMethodWorkspaceHelpers';
import { BioXpBetaRunsSplit, type BioXpBetaRunsSplitProps } from './BioXpBetaRunsSplit';
import { BioXpCopyId } from './BioXpCopyId';
import { MethodFields, object } from './BioXpMethodFields';
import { occurrenceSteps } from './BioXpMethodPlanSummary';
import { BioXpMethodApplicationFields, BioXpMethodProgress } from './BioXpMethodPreview';
import { BioXpWorkflowJobMonitor } from './BioXpWorkflowJobMonitor';

export interface BioXpMethodsRunsTabProps {
    isBeta: boolean;
    hidden: boolean;
    betaProps: BioXpBetaRunsSplitProps;
    runContextMethodNull: boolean;
    report: MethodValue | null;
}

export function BioXpMethodsRunsTab({
    isBeta,
    hidden,
    betaProps,
    runContextMethodNull,
    report,
}: BioXpMethodsRunsTabProps) {
    const {
        history, robotJobs, runsSearch, runsOffset, onRunsSearchChange, onRunsOffsetChange, onRefreshRuns,
        discoveryError, run, runTitle, runPending, runMessage, runContext, runContextError,
        liveObservation, accepted, visibleReport, occurrence, nativeAction, recoveryInitialState, recoveryEvidence,
        onOccurrenceChange, onNativeActionChange, onRecoveryInitialStateChange,
        onSelectHistory, onSelectRobotJob, onClone, onLoadReport, onCreateRecovery, onHeld, onObserved,
        jobDisplayName, generation, connected, controlsEnabled, visible, busy, storageBusy, busyRef, onBusyChange,
        holderTargets,
    } = betaProps;
    return (
        <div role="tabpanel" id="method-runs-panel" aria-labelledby="method-tab-2" hidden={hidden}>
            {isBeta ? (
                <BioXpBetaRunsSplit {...betaProps} />
            ) : <>
                <h3>Runs</h3>
                <section aria-label="Run history"><h4>Started from this browser</h4>{history.length === 0 && <p>No runs started here yet.</p>}<ul>{history.map(entry => <li key={entry.jobId}><button type="button" aria-pressed={run?.jobId === entry.jobId} onClick={() => onSelectHistory(entry)}>{entry.name} · {when(entry.startedAt)}{entry.refused ? ' · not started' : ''}</button></li>)}</ul></section>
                <details><summary>Recent robot jobs</summary><label>Search recent jobs<input aria-label="Run search" value={runsSearch} onChange={e => { onRunsSearchChange(e.target.value); onRunsOffsetChange(0); }} /></label><button type="button" disabled={runsOffset === 0} onClick={() => onRunsOffsetChange(Math.max(0, runsOffset - 25))}>Previous run page</button><button type="button" disabled={runsOffset >= 75 || robotJobs.length < 25} onClick={() => onRunsOffsetChange(Math.min(75, runsOffset + 25))}>Next run page</button><button type="button" onClick={onRefreshRuns}>Refresh runs</button>
                <ul>{robotJobs.map(job => <li key={job.job_id}><button type="button" onClick={() => onSelectRobotJob(job)}>{jobDisplayName(job)} · {when(job.created_at)} · {job.status}</button></li>)}</ul><small>Latest jobs window from the robot, not complete history.</small></details>
                {discoveryError && <p role="status">Robot run discovery unavailable: {discoveryError}</p>}
                {run && <section aria-label="Immutable method run"><h3>{runTitle}</h3><p>Started {when(run.startedAt)}{run.saved ? ` · saved revision ${run.saved.revision}` : Object.keys(run.snapshot).length ? ' · unsaved draft' : ' · robot run'} <BioXpCopyId label="job ID" value={run.jobId} /> <BioXpCopyId label="request key" value={run.key} /></p>{runMessage && <p role="status">{runMessage}</p>}<p>{runContextMethodNull ? 'No authored method snapshot was recorded for this robot job.' : 'An exact copy of this method is kept with the run; later edits never change it.'}</p>{runContextError && <p role="status">Original method context unavailable; native progress remains visible.</p>}
                    {run.refused ? <p>Definite pre-admission refusal; nothing started for this submission. No nonexistent-job polling.</p> : <BioXpWorkflowJobMonitor onHeld={onHeld} recoveryReport={visibleReport} onObserved={onObserved} methodsFacade visible={visible} jobId={run.jobId} generation={generation} connected={connected} controlsEnabled={controlsEnabled} busyRef={busyRef} onBusyChange={onBusyChange} submitting={busy} pending={runPending} acceptedJob={accepted} />}
                    {object(liveObservation).job_id === run.jobId && <BioXpMethodProgress report={object(object(object(liveObservation).execution).runtime_state)} context={runContext} holderTargets={holderTargets} />}
                    <button type="button" disabled={storageBusy} onClick={onClone}>Clone original method</button>
                    <button type="button" disabled={storageBusy} onClick={onLoadReport}>Load method report</button>
                    {visibleReport && <><h4>Report</h4><BioXpMethodProgress report={visibleReport} context={runContext} holderTargets={holderTargets} /><BioXpMethodApplicationFields value={report} /><button type="button" onClick={() => download(report, `${String(report!.job_id)}-report.json`)}>Export report</button>
                        <label>Exact recovery occurrence<select aria-label="Exact recovery occurrence" value={occurrence} onChange={e => { onOccurrenceChange(e.target.value); onNativeActionChange(''); }}><option value="">Select original occurrence…</option>{reportProvenance(report).map((p: unknown, index: number) => <option key={String(object(p).occurrence_id)} value={String(object(p).occurrence_id)}>Step {index + 1}: {occurrenceSteps({ provenance: reportProvenance(report) } as MethodCompile, object(object(report?.method_snapshot).method)).get(String(object(p).occurrence_id))?.label ?? String(object(p).step_id ?? 'step')}</option>)}</select></label>
                        <label>Exact native action<select aria-label="Recovery native action" value={nativeAction} onChange={e => onNativeActionChange(e.target.value)}><option value="">Whole authored occurrence (review partial children)</option>{reportProvenance(report).filter(p => p.occurrence_id === occurrence).flatMap(p => Array.isArray(p.native_action_ids) ? p.native_action_ids : []).map((action, index) => <option key={String(action)} value={String(action)}>Robot action {index + 1}</option>)}</select></label>
                        <p>Unspecified recovery assumptions retain the original snapshot. Select null or edit explicitly to override; current next-draft assumptions are separate.</p><MethodFields label="Recovery initial assumptions" value={recoveryInitialState} onChange={onRecoveryInitialStateChange} />{recoveryEvidence && <p role="status">Recovery draft prepared from the original run.</p>}<button type="button" disabled={storageBusy || !occurrence} onClick={onCreateRecovery}>Create recovery draft</button><p>Whole original method for editing, not a runnable suffix or a physical inventory. New draft only, never Continue-as-retry. Review partial effects, generated setup and excluded actions explicitly; no automatic lift, load or aspiration replay.</p></>}
                </section>}
            </>}
        </div>
    );
}
