import { BioXpRecoveryDecision } from './BioXpRecoveryDecision';
import type { MethodValue } from '../lib/bioxpMethods';
import { BioXpMeasurementReview } from './BioXpMeasurementReview';
import { BioXpCopyId } from './BioXpCopyId';
import { definiteMethodRefusal } from '../lib/bioxpMethods';
import { useBioXpDocumentVisible } from './BioXpObservationVisibility';
import { useEffect, useRef, useState, type RefObject } from 'react';
import { bioXpErrorText, useBioXpWorkflowJobObservation, useControlBioXpWorkflow, useReviewBioXpWorkflow,
    type BioXpWorkflowAction, type BioXpWorkflowJob, type BioXpWorkflowReviewRequest } from '../lib/bioxpClient';
const objectGate = (report: MethodValue) => (report.workflow as { gate_id?: unknown } | null)?.gate_id;
const buttonClass = 'rounded bg-cyan-700 px-3 py-2 text-sm disabled:opacity-35';

/** One native readback/control owner for both prepared and saved submissions. */
export function BioXpWorkflowJobMonitor({ jobId, generation, connected, controlsEnabled, visible = true,
    onHeld, recoveryReport, acceptedJob = null, submitting = false, pending = false, discoveryError = false, methodsFacade = false, onObserved, busyRef, onBusyChange }: {
    jobId: string | null; generation: number; connected: boolean; controlsEnabled: boolean; visible?: boolean;
    onHeld?: () => void; recoveryReport?: MethodValue | null; busyRef: RefObject<boolean>; onBusyChange: (busy: boolean) => void;
    onObserved?: (job: unknown) => void; methodsFacade?: boolean; acceptedJob?: BioXpWorkflowJob | null; submitting?: boolean; pending?: boolean; discoveryError?: boolean;
}) {
    const [abortConfirmed, setAbortConfirmed] = useState(false);
    const [reviewer, setReviewer] = useState('');
    const [note, setNote] = useState('');
    const [measurementDrafts, setMeasurementDrafts] = useState<Record<string, Record<string, string[]>>>({});
    const [localError, setLocalError] = useState<string | null>(null);
    const reviewAttempts = useRef<Record<string, BioXpWorkflowReviewRequest>>({});
    const identity = useRef({ jobId, generation });
    identity.current = { jobId, generation };
    // Selection resets presentation, never the shared in-flight operation.
    useEffect(() => {
        setAbortConfirmed(false); setReviewer(''); setNote(''); setLocalError(null);
    }, [jobId, generation]);
    const control = useControlBioXpWorkflow(methodsFacade);
    const review = useReviewBioXpWorkflow(methodsFacade);
    const documentVisible = useBioXpDocumentVisible();
    const [settledJob, setSettledJob] = useState<string | null>(null);
    const [activeObservation, setActiveObservation] = useState<{ jobId: string; generation: number } | null>(null);
    const observationId = jobId;
    const retainedActive = activeObservation?.jobId === jobId && activeObservation?.generation === generation;
    const observeJob = documentVisible && (visible || retainedActive) && settledJob !== observationId;
    const query = useBioXpWorkflowJobObservation(observationId, generation, connected && observeJob, methodsFacade);
    useEffect(() => {
        if (query.data?.command?.terminal && query.data.execution?.runtime_state.workflow?.phase === 'terminal' && query.data.job_id === observationId) setSettledJob(observationId);
    }, [query.data, observationId]);
    const job = query.data?.job_id === jobId ? query.data : acceptedJob?.job_id === jobId ? acceptedJob : null;
    useEffect(() => {
        if (job?.command && job.job_id === jobId) setActiveObservation(job.command.terminal ? null : { jobId: job.job_id, generation });
    }, [job, jobId, generation]);
    useEffect(() => { if (job) onObserved?.(job); }, [job, onObserved]);
    // Last canonical command identity seen for this job. A failed or non-canonical
    // read must never hide or disable Pause/Abort; the robot verifies identity.
    const knownCommand = useRef<{ jobId: string; command: NonNullable<typeof job>['command'] } | null>(null);
    if (job?.command && job.job_id === jobId && job.command.command_id === jobId) knownCommand.current = { jobId, command: job.command };
    const command = job?.command;
    const runtime = job?.execution?.runtime_state;
    const workflow = runtime?.workflow;
    const pendingReview = job?.operator?.pending_review;
    const reviewIdentity = JSON.stringify([generation, jobId, pendingReview?.stage_id, pendingReview?.action_id, pendingReview?.source_occurrence_id]);
    const measurements = measurementDrafts[reviewIdentity] ?? {};
    const canonical = !!command && !!workflow && command.command_id === jobId && workflow.command_id === jobId && job?.execution?.dry_run === false;
    const busy = submitting || control.isPending || review.isPending;
    const mutable = connected && controlsEnabled && !busy && canonical && !command.terminal
        && workflow.phase !== 'reconciling';
    const pendingControl = workflow?.requested_control != null && workflow.last_control_id !== workflow.reached_control_id;
    // The reached pause owns gate_id. Completed wake reaches a distinct control
    // while retaining that gate; only then is the separate Continue eligible.
    const wakeReached = workflow?.gate === 'deferred_pause' && workflow.requested_control === null
        && workflow.reached_control_id != null && workflow.reached_control_id !== workflow.gate_id
        && workflow.reached_control_id === workflow.last_control_id;
    const recoveryKeys = useRef(new Map<string, { key: string; body: string; pending: boolean }>());
    async function send(action: BioXpWorkflowAction, always = false) {
        const owner = command ?? (knownCommand.current?.jobId === jobId ? knownCommand.current.command : null);
        if (!jobId || busyRef.current || !always && (!mutable || !command)) return;
        busyRef.current = true; onBusyChange(true);
        setLocalError(null);
        setAbortConfirmed(false);
        const recoveryIdentity = action.action === 'recover' ? JSON.stringify([generation, owner?.ownership_generation, jobId, action.gate_id]) : null;
        const bodyJson = recoveryIdentity ? JSON.stringify(action) : '';
        let dispatchedRecoveryKey: string | null = null;
        try {
            // Without any readback the canonical command is the job itself; the
            // robot checks ownership and reports a mismatch rather than acting.
            const frozen = recoveryIdentity ? recoveryKeys.current.get(recoveryIdentity) : undefined;
            if (frozen && frozen.pending && frozen.body !== bodyJson) throw new Error('A decision is already pending reconciliation for this hold.');
            const key: string = frozen && frozen.body === bodyJson ? frozen.key : crypto.randomUUID();
            if (recoveryIdentity) {
                recoveryKeys.current.set(recoveryIdentity, { key, body: bodyJson, pending: true });
                dispatchedRecoveryKey = key;
            }
            const receipt = await control.mutateAsync({ jobId, request: { ...action, command_id: owner?.command_id ?? jobId,
                expected_ownership_generation: owner?.ownership_generation ?? 0,
                expected_connection_generation: generation, idempotency_key: key } });
            if (recoveryIdentity && receipt.accepted === false && receipt.idempotency_key === key && receipt.command_id === jobId && receipt.ownership_generation === owner?.ownership_generation) recoveryKeys.current.delete(recoveryIdentity);
            void query.refetch();
        } catch (error) {
            if (recoveryIdentity && dispatchedRecoveryKey) {
                const status = (error as { response?: { status?: unknown } })?.response?.status;
                const definitePreDispatchRejection =
                    definiteMethodRefusal(error)
                    || (typeof status === 'number' && status >= 400 && status < 500 && status !== 408 && status !== 429);
                if (definitePreDispatchRejection) {
                    recoveryKeys.current.delete(recoveryIdentity);
                } else {
                    recoveryKeys.current.set(recoveryIdentity, { key: dispatchedRecoveryKey, body: bodyJson, pending: true });
                }
            }
            if (identity.current.jobId === jobId && identity.current.generation === generation) setLocalError(bioXpErrorText(error));
        }
        finally { busyRef.current = false; onBusyChange(false); }
    }

    async function acknowledgeReview() {
        const stageId = job?.operator?.pending_review?.stage_id;
        const actionId = job?.operator?.pending_review?.action_id ?? null;
        if (!mutable || !command || !jobId || workflow?.gate !== 'review' || !stageId || !reviewer.trim() || busyRef.current) return;
        busyRef.current = true; onBusyChange(true);
        setLocalError(null);
        try {
            const request = reviewAttempts.current[reviewIdentity] ?? { command_id: command.command_id,
                expected_ownership_generation: command.ownership_generation,
                expected_connection_generation: generation, idempotency_key: crypto.randomUUID(),
                stage_id: stageId, action_id: actionId, reviewer: reviewer.trim(), note: note || null,
                ...(pendingReview?.measurement_form ? { source_occurrence_id: pendingReview.source_occurrence_id,
                    measurements: Object.fromEntries(pendingReview.measurement_form.fields.map(field => [field.field_id,
                        Array.from({ length: field.repetitions ?? 1 }, (_, index) => measurements[field.field_id]?.[index] ?? '')])) } : {}) };
            reviewAttempts.current[reviewIdentity] = request;
            await review.mutateAsync({ jobId, request });
            delete reviewAttempts.current[reviewIdentity];
            void query.refetch();
        } catch (error) {
            const detail = (error as { response?: { data?: { detail?: { error?: string; control?: { accepted?: boolean; command_id?: string; ownership_generation?: number; idempotency_key?: string } } } } })?.response?.data?.detail;
            const attempted = reviewAttempts.current[reviewIdentity];
            const rejected = detail?.error === 'workflow_review_rejected' && detail.control?.accepted === false
                && detail.control.command_id === attempted?.command_id
                && detail.control.ownership_generation === attempted?.expected_ownership_generation
                && detail.control.idempotency_key === attempted?.idempotency_key;
            // ProtocolReviewRequest.native_measurements rejects this exact body
            // before the review route runs. Status alone (including 422) is not proof.
            const validation = (error as { response?: { status?: number; data?: { detail?: unknown } } })?.response;
            const issues = validation?.data?.detail;
            const invalidMeasurements = validation?.status === 422 && attempted?.measurements != null
                && Array.isArray(issues) && issues.length > 0 && issues.every(issue => issue?.type === 'value_error'
                    && Array.isArray(issue.loc) && issue.loc.length === 2
                    && issue.loc[0] === 'body' && issue.loc[1] === 'measurements'
                    && JSON.stringify(issue.input) === JSON.stringify(attempted.measurements));
            const notSubmitted = invalidMeasurements || definiteMethodRefusal(error);
            // Only explicit nondelivery/validation or matched canonical rejection
            // settles this attempt. Uncertainty retains both frozen response and key.
            if (rejected || notSubmitted) delete reviewAttempts.current[reviewIdentity];
            if (identity.current.jobId === jobId && identity.current.generation === generation) setLocalError(`${bioXpErrorText(error)} ${notSubmitted ? 'Response not submitted. A deliberate resubmission will use the edited response and a fresh host-response key for this same occurrence.' : rejected ? 'Response rejected. A deliberate resubmission will use a fresh host-response key for this same occurrence.' : 'Response outcome uncertain. A deliberate retry retains the original response and key; it does not replay the job.'}`);
        }
        finally { busyRef.current = false; onBusyChange(false); }
    }

    const gate = workflow?.gate;
    const gateId = workflow?.gate_id;
    return <>
        {jobId && <p className="text-sm">Status: {job?.command?.status ?? job?.status ?? (query.isError ? 'not readable right now' : 'checking…')}{workflow?.phase ? ` · ${workflow.phase.replaceAll('_', ' ')}` : ''} <BioXpCopyId label="job ID" value={jobId} /></p>}
        {jobId && <div className="flex flex-wrap gap-2" aria-label="Run controls">
            <button className={buttonClass} disabled={busy || !connected || Boolean(command?.terminal)} onClick={() => void send({ action: 'pause', mode: 'ordinary' }, true)}>Pause workflow</button>
            <label className="text-sm"><input type="checkbox" checked={abortConfirmed} onChange={event => setAbortConfirmed(event.target.checked)} /> Confirm Abort</label>
            <button className={buttonClass} disabled={!abortConfirmed || busy || !connected || Boolean(command?.terminal)} onClick={() => void send({ action: 'abort' }, true)}>Abort workflow</button>
        </div>}
        {(query.isError || discoveryError) && <p role="status">Workflow readback unavailable; checking again. Do not resubmit uncertain work.</p>}
        {pending && !job && <p role="status">Submission outcome not yet reconciled. Checking the original job; no automatic retry.</p>}
        {!controlsEnabled && connected && <p className="text-sm">Workflow controls unavailable until current connection status recovers; passive readback continues.</p>}
        {canonical && <>
            {gate && <p role="status">Waiting at: {gate.replaceAll('_', ' ')}</p>}
            {workflow.native_action_id && <p>Native action: {workflow.native_action_id}{workflow.attempt != null && ` · Attempt ${workflow.attempt}`}</p>}
            {workflow.held_reason && <p className="text-amber-200">Held reason: {workflow.held_reason}</p>}
            {workflow.requested_control && <p>Requested control: {workflow.requested_control.action} — acceptance is not a reached boundary.</p>}
            <details className="text-xs"><summary>Run identifiers</summary><BioXpCopyId label="step reference" value={workflow.source_occurrence_id} /> <BioXpCopyId label="reached control" value={workflow.reached_control_id} /> State version {command.state_version}</details>
            <p className="text-xs">Pause does not establish physical quiescence. Cooperative Abort is not addressed motor Stop. Native evidence remains in the existing receipt history.</p>
            <div className="flex flex-wrap gap-2">
                <button className={buttonClass} disabled={!mutable || pendingControl || workflow.phase !== 'executing'} onClick={() => void send({ action: 'pause', mode: 'deferred' })}>Request deferred pause</button>
                {gate === 'deferred_pause' && gateId && <button className={buttonClass} disabled={!mutable || pendingControl || wakeReached || workflow.phase !== 'waiting'} onClick={() => void send({ action: 'wake', gate_id: gateId })}>Wake workflow</button>}
                {(gate === 'ordinary_pause' || gate === 'deferred_pause' || gate === 'delaypoint') && gateId && <button className={buttonClass} disabled={!mutable || pendingControl || workflow.phase !== 'waiting' || gate === 'deferred_pause' && !wakeReached} onClick={() => void send({ action: 'continue', gate, gate_id: gateId })}>{gate === 'delaypoint' ? 'Start now' : 'Continue workflow'}</button>}
                <button className={buttonClass} disabled={!mutable} onClick={() => void send({ action: 'safe_stop' })}>Request safe-state stop</button>
            </div>
            {methodsFacade && !command.terminal && workflow.phase === 'waiting' && gateId && (gate === 'error_hold' || gate === 'ordinary_pause') && <BioXpRecoveryDecision
                key={JSON.stringify([generation, jobId, command.ownership_generation, gateId, workflow.native_action_id, workflow.source_occurrence_id, workflow.attempt])} jobId={job.job_id} gateId={gateId} generation={generation}
                onHeld={onHeld} held={connected && gate === 'error_hold' && workflow.native_action_id && workflow.source_occurrence_id && workflow.attempt
                    ? { actionId: workflow.native_action_id, occurrence: workflow.source_occurrence_id, attempt: workflow.attempt } : undefined}
                disabled={!mutable || pendingControl || query.isError} report={recoveryReport?.job_id === jobId && objectGate(recoveryReport) === gateId ? recoveryReport : null} send={send} />}
            {gate === 'review' && <div className="space-y-2">
                <p>{pendingReview?.reason}</p>
                {pendingReview?.measurement_form && <BioXpMeasurementReview form={pendingReview.measurement_form} values={measurements} onChange={values => setMeasurementDrafts(previous => ({ ...previous, [reviewIdentity]: values }))} />}
                <label className="block">Reviewer <input value={reviewer} maxLength={120} onChange={event => setReviewer(event.target.value)} /></label>
                <label className="block">Review note <input value={note} maxLength={4000} onChange={event => setNote(event.target.value)} /></label>
                <button className={buttonClass} disabled={!mutable || !reviewer.trim() || !job?.operator?.pending_review?.stage_id} onClick={() => void acknowledgeReview()}>Acknowledge protocol review</button>
            </div>}
        </>}
        {job && !canonical && <p>Historical or nonphysical job; Pause and Abort are still sent to the robot, which decides.</p>}
        {control.data && control.variables?.request.expected_connection_generation === generation && control.data.command_id === jobId && <p>Control request {control.data.accepted ? 'accepted' : 'not accepted'} · {control.data.reached ? 'reached' : 'not yet reached'}</p>}
        {localError && <p role="alert">{localError} No automatic submission or control retry; reconcile robot state before further action.</p>}
    </>;
}
