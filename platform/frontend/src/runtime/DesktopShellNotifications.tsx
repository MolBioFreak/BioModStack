import { useEffect } from 'react';
import { useQueryClient, type QueryKey } from '@tanstack/react-query';
import { isTauriDesktopShell, notifyDesktopIfAvailable } from './desktopShell';

const ACTIVE_JOB_STATUSES = new Set(['running', 'queued', 'pending', 'submitted']);
const TERMINAL_SUCCESS_STATUSES = new Set(['completed']);
const TERMINAL_FAILURE_STATUSES = new Set(['failed', 'error']);
const TERMINAL_BIOXP_STATUSES = new Set([
    'completed',
    'failed',
    'aborted',
    'stopped',
    'cancelled',
    'cleared',
    'interrupted',
]);

interface JobSnapshot {
    id: string;
    status: string;
    name?: string;
    modelId?: string;
    error?: string;
}

interface BioXpWorkflowSnapshot {
    jobId: string;
    gate: string | null;
    gateId: string | null;
    phase: string | null;
    heldReason?: string;
    nativeActionId?: string;
    runLabel?: string;
    hasWorkflow: boolean;
    terminal: boolean;
}

function asRecord(value: unknown): Record<string, unknown> | null {
    if (!value || typeof value !== 'object' || Array.isArray(value)) {
        return null;
    }
    return value as Record<string, unknown>;
}

function readTrimmedString(value: unknown): string | undefined {
    if (typeof value !== 'string') {
        return undefined;
    }
    const trimmed = value.trim();
    return trimmed.length > 0 ? trimmed : undefined;
}

function normalizeStatus(value: unknown): string | undefined {
    const trimmed = readTrimmedString(value);
    return trimmed ? trimmed.toLowerCase() : undefined;
}

function unwrapAxiosData(value: unknown): unknown {
    const record = asRecord(value);
    if (!record) {
        return value;
    }
    if (
        'data' in record
        && record.data !== undefined
        && !('id' in record)
        && !('job_id' in record)
        && !('jobs' in record)
        && !('workflow' in record)
    ) {
        return record.data;
    }
    return value;
}

function toJobSnapshot(value: unknown): JobSnapshot | null {
    const record = asRecord(value);
    if (!record) {
        return null;
    }
    const id = readTrimmedString(record.id);
    const status = normalizeStatus(record.status);
    if (!id || !status) {
        return null;
    }
    const error = readTrimmedString(record.error) ?? readTrimmedString(record.error_message);
    return {
        id,
        status,
        name: readTrimmedString(record.name),
        modelId: readTrimmedString(record.model_id),
        error,
    };
}

function extractJobSnapshots(queryKey: QueryKey, rawData: unknown): JobSnapshot[] {
    if (!Array.isArray(queryKey) || queryKey.length === 0) {
        return [];
    }
    const rootKey = queryKey[0];
    if (rootKey !== 'jobs' && rootKey !== 'job') {
        return [];
    }
    if (rootKey === 'jobs' && queryKey[1] === 'comparison') {
        return [];
    }

    const unwrapped = unwrapAxiosData(rawData);
    if (Array.isArray(unwrapped)) {
        return unwrapped.map(toJobSnapshot).filter((item): item is JobSnapshot => item !== null);
    }

    const record = asRecord(unwrapped);
    if (!record) {
        return [];
    }
    if (Array.isArray(record.jobs)) {
        return record.jobs.map(toJobSnapshot).filter((item): item is JobSnapshot => item !== null);
    }
    if (Array.isArray(record.items)) {
        return record.items.map(toJobSnapshot).filter((item): item is JobSnapshot => item !== null);
    }

    const single = toJobSnapshot(record);
    return single ? [single] : [];
}

function toBioXpWorkflowSnapshot(value: unknown): BioXpWorkflowSnapshot | null {
    const record = asRecord(value);
    if (!record) {
        return null;
    }
    const execution = asRecord(record.execution);
    const runtimeState = asRecord(execution?.runtime_state);
    const nestedWorkflow = asRecord(runtimeState?.workflow) ?? asRecord(record.workflow);
    const hasFlatGate = 'gate' in record || 'gate_id' in record;
    const workflow = nestedWorkflow ?? (hasFlatGate ? record : null);
    const command = asRecord(record.command);

    const jobId = readTrimmedString(record.job_id)
        ?? (workflow ? readTrimmedString(record.id) : undefined);
    if (!jobId) {
        return null;
    }
    if (!workflow && !command) {
        return null;
    }

    const gate = normalizeStatus(workflow?.gate) ?? null;
    const gateId = readTrimmedString(workflow?.gate_id) ?? null;
    const phase = normalizeStatus(workflow?.phase) ?? null;
    const commandStatus = normalizeStatus(command?.status);
    const jobStatus = normalizeStatus(record.status);
    const terminal = command?.terminal === true
        || phase === 'terminal'
        || (commandStatus !== undefined && TERMINAL_BIOXP_STATUSES.has(commandStatus))
        || (jobStatus !== undefined && TERMINAL_BIOXP_STATUSES.has(jobStatus));

    const methodSnapshot = asRecord(record.method_snapshot);
    const methodRecord = asRecord(methodSnapshot?.method);
    const runLabel = readTrimmedString(record.method_name)
        ?? readTrimmedString(methodRecord?.name)
        ?? readTrimmedString(record.protocol_id);

    return {
        jobId,
        gate,
        gateId,
        phase,
        heldReason: readTrimmedString(workflow?.held_reason) ?? readTrimmedString(record.held_reason),
        nativeActionId: readTrimmedString(workflow?.native_action_id),
        runLabel,
        hasWorkflow: workflow !== null,
        terminal,
    };
}

function extractBioXpSnapshots(queryKey: QueryKey, rawData: unknown): BioXpWorkflowSnapshot[] {
    if (!Array.isArray(queryKey) || queryKey[0] !== 'bioxp') {
        return [];
    }
    const unwrapped = unwrapAxiosData(rawData);
    if (Array.isArray(unwrapped)) {
        return unwrapped
            .map(toBioXpWorkflowSnapshot)
            .filter((item): item is BioXpWorkflowSnapshot => item !== null);
    }

    const record = asRecord(unwrapped);
    if (!record) {
        return [];
    }
    const collection = Array.isArray(record.rows)
        ? record.rows
        : Array.isArray(record.items)
            ? record.items
            : Array.isArray(record.runs)
                ? record.runs
                : null;
    if (collection) {
        return collection
            .map(toBioXpWorkflowSnapshot)
            .filter((item): item is BioXpWorkflowSnapshot => item !== null);
    }

    const single = toBioXpWorkflowSnapshot(record);
    return single ? [single] : [];
}

function formatJobNotificationBody(job: JobSnapshot, outcome: 'completed' | 'failed'): string {
    const label = job.name ?? job.id;
    const withModel = job.modelId && !label.toLowerCase().includes(job.modelId.toLowerCase())
        ? `${label} (${job.modelId})`
        : label;
    if (outcome === 'completed') {
        return `${withModel} completed successfully.`;
    }
    if (job.error) {
        const clipped = job.error.length > 180 ? `${job.error.slice(0, 177)}…` : job.error;
        return `${withModel} failed: ${clipped}`;
    }
    return `${withModel} failed.`;
}

function formatBioXpHoldBody(snapshot: BioXpWorkflowSnapshot): string {
    const label = snapshot.runLabel ? `${snapshot.runLabel} (${snapshot.jobId})` : snapshot.jobId;
    const detail = snapshot.heldReason ?? snapshot.nativeActionId;
    if (detail) {
        const clipped = detail.length > 180 ? `${detail.slice(0, 177)}…` : detail;
        return `${label} entered error hold: ${clipped}`;
    }
    return `${label} entered error hold and requires operator recovery.`;
}

export function DesktopShellNotifications(): null {
    const queryClient = useQueryClient();

    useEffect(() => {
        if (!isTauriDesktopShell()) {
            return;
        }

        const seenJobStatuses = new Map<string, string>();
        const seenBioXpGates = new Map<string, { gate: string | null; gateId: string | null }>();
        const notifiedBioXpHolds = new Set<string>();

        const processQueryData = (queryKey: QueryKey, data: unknown, seedOnly: boolean) => {
            if (data === undefined || data === null) {
                return;
            }

            const jobs = extractJobSnapshots(queryKey, data);
            for (const job of jobs) {
                const previousStatus = seenJobStatuses.get(job.id);
                seenJobStatuses.set(job.id, job.status);
                if (seedOnly || previousStatus === undefined || !ACTIVE_JOB_STATUSES.has(previousStatus)) {
                    continue;
                }
                if (TERMINAL_SUCCESS_STATUSES.has(job.status)) {
                    void notifyDesktopIfAvailable(
                        'Job Completed',
                        formatJobNotificationBody(job, 'completed'),
                    );
                } else if (TERMINAL_FAILURE_STATUSES.has(job.status)) {
                    void notifyDesktopIfAvailable(
                        'Job Failed',
                        formatJobNotificationBody(job, 'failed'),
                    );
                }
            }

            const bioxpSnapshots = extractBioXpSnapshots(queryKey, data);
            for (const snap of bioxpSnapshots) {
                const previous = seenBioXpGates.get(snap.jobId);
                if (snap.hasWorkflow || previous === undefined) {
                    seenBioXpGates.set(snap.jobId, { gate: snap.gate, gateId: snap.gateId });
                }
                if (snap.terminal || snap.gate !== 'error_hold') {
                    continue;
                }
                const holdKey = `${snap.jobId}::${snap.gateId ?? ''}`;
                if (seedOnly || previous === undefined) {
                    notifiedBioXpHolds.add(holdKey);
                    continue;
                }
                const transitionedIntoHold = previous.gate !== 'error_hold'
                    || (snap.gateId !== null && previous.gateId !== snap.gateId);
                if (transitionedIntoHold && !notifiedBioXpHolds.has(holdKey)) {
                    notifiedBioXpHolds.add(holdKey);
                    void notifyDesktopIfAvailable(
                        'BioXP Error Hold',
                        formatBioXpHoldBody(snap),
                    );
                }
            }
        };

        const queryCache = queryClient.getQueryCache();
        for (const query of queryCache.getAll()) {
            if (query.state.status === 'success' && query.state.data !== undefined) {
                processQueryData(query.queryKey, query.state.data, true);
            }
        }

        const unsubscribe = queryCache.subscribe((event) => {
            if (event.type !== 'updated' || event.action.type !== 'success') {
                return;
            }
            processQueryData(event.query.queryKey, event.query.state.data, false);
        });

        return () => {
            unsubscribe();
        };
    }, [queryClient]);

    return null;
}
