import { useState } from 'react';
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { useNavigate } from 'react-router-dom';

import {
    fetchMolBioSequenceRevisions,
    issueMolBioNgsReceipt,
    prepareExecutionPlacement,
    preparePooledReferenceAssignment,
    submitPooledReferenceAssignment,
    type MolBioSequenceRevision,
    type NucleotideSequenceListItem,
    type PooledReferenceAssignmentSubmitRequest,
} from '../../../lib/api';
import { type ExecutionPolicy } from '../../../lib/executionPolicy';
import { useOntDomainSubmission } from '../../../components/ngs/useOntDomainSubmission';
import {
    coerceIntegerInput,
    createPooledTarget,
    extractApiErrorMessage,
    formatPathDisplay,
    isIntegerInRange,
    newIdempotencyKey,
    revisionLabel,
} from './helpers';
import { type PooledTargetDraft } from './types';

interface PooledTargetRowProps {
    target: PooledTargetDraft;
    sequences: NucleotideSequenceListItem[];
    onChange: (target: PooledTargetDraft) => void;
}

function PooledTargetRow({ target, sequences, onChange }: PooledTargetRowProps) {
    const revisionsQuery = useQuery<MolBioSequenceRevision[]>({
        queryKey: ['pooled-reference-revisions', target.id, target.sequenceId],
        queryFn: async () => (await fetchMolBioSequenceRevisions(target.sequenceId)).data,
        enabled: Boolean(target.sequenceId),
        retry: false,
    });
    const revisions = revisionsQuery.data || [];
    const selectedRevision = revisions.find((revision) => revision.id === target.revisionId);

    return (
        <tr>
            <td className="px-2 py-2 align-top"><input value={target.targetId} onChange={(event) => onChange({ ...target, targetId: event.target.value })} className="w-full min-w-[8rem] rounded border border-[var(--border-primary)] bg-[var(--bg-secondary)] px-2 py-1.5 font-mono text-xs text-[var(--text-primary)]" aria-label="Stable target ID" /></td>
            <td className="px-2 py-2 align-top"><input value={target.label} onChange={(event) => onChange({ ...target, label: event.target.value })} className="w-full min-w-[10rem] rounded border border-[var(--border-primary)] bg-[var(--bg-secondary)] px-2 py-1.5 text-xs text-[var(--text-primary)]" aria-label="Target label" /></td>
            <td className="px-2 py-2 align-top"><input value={target.indistinguishableGroup} onChange={(event) => onChange({ ...target, indistinguishableGroup: event.target.value })} placeholder="Optional" className="w-full min-w-[9rem] rounded border border-[var(--border-primary)] bg-[var(--bg-secondary)] px-2 py-1.5 text-xs text-[var(--text-primary)]" aria-label="Indistinguishable group" /></td>
            <td className="px-2 py-2 align-top">
                <div className="space-y-1.5">
                    <select value={target.sequenceId} onChange={(event) => onChange({ ...target, sequenceId: event.target.value, revisionId: '' })} className="w-full min-w-[14rem] rounded border border-[var(--border-primary)] bg-[var(--bg-secondary)] px-2 py-1.5 text-xs text-[var(--text-primary)]" aria-label="Pooled saved sequence">
                        <option value="">Select saved sequence…</option>
                        {sequences.map((sequence) => <option key={sequence.id} value={sequence.id}>{sequence.name}</option>)}
                    </select>
                    <select value={target.revisionId} onChange={(event) => onChange({ ...target, revisionId: event.target.value })} disabled={!target.sequenceId || revisionsQuery.isLoading} className="w-full min-w-[14rem] rounded border border-[var(--border-primary)] bg-[var(--bg-secondary)] px-2 py-1.5 text-xs text-[var(--text-primary)] disabled:opacity-50" aria-label="Pooled exact revision">
                        <option value="">Select exact revision…</option>
                        {revisions.map((revision) => <option key={revision.id} value={revision.id}>{revisionLabel(revision)}</option>)}
                    </select>
                </div>
            </td>
            <td className="px-2 py-2 align-top font-mono text-[10px] text-[var(--text-secondary)] break-all">{selectedRevision ? selectedRevision.content_sha256 : '—'}</td>
            <td className="px-2 py-2 align-top"><button type="button" onClick={() => onChange({ ...target, targetId: '', label: '', indistinguishableGroup: '', sequenceId: '', revisionId: '' })} className="rounded border border-[var(--border-primary)] px-2 py-1 text-xs text-[var(--text-secondary)]">Clear</button></td>
        </tr>
    );
}

export interface PooledReferenceAssignmentPanelProps {
    executionTargetId: string | null;
    executionPolicy?: ExecutionPolicy;
    fastqPath: string;
    sequences: NucleotideSequenceListItem[];
    onFastqBrowse: () => void;
}

export function PooledReferenceAssignmentPanel({
    fastqPath,
    sequences,
    onFastqBrowse,
    executionTargetId,
    executionPolicy,
}: PooledReferenceAssignmentPanelProps) {
    const navigate = useNavigate();
    const queryClient = useQueryClient();
    const [targets, setTargets] = useState<PooledTargetDraft[]>(() => [createPooledTarget(0), createPooledTarget(1)]);
    const [minMapq, setMinMapq] = useState(20);
    const [minAlignmentScoreMargin, setMinAlignmentScoreMargin] = useState(5);
    const [message, setMessage] = useState('');
    const submission = useOntDomainSubmission<PooledReferenceAssignmentSubmitRequest>(JSON.stringify([fastqPath, targets, minMapq, minAlignmentScoreMargin, executionTargetId, executionPolicy]));

    const submitMutation = useMutation({
        mutationFn: () => submission.submit(async () => {
            if (!fastqPath.trim()) throw new Error('Select a FASTQ input before submitting pooled assignment.');
            if (targets.length < 2 || targets.length > 96) throw new Error('Pooled assignment requires 2-96 targets.');
            const targetIds = targets.map((target) => target.targetId.trim());
            if (targetIds.some((targetId) => !targetId) || new Set(targetIds).size !== targetIds.length) {
                throw new Error('Stable target IDs must be present and unique.');
            }
            if (targets.some((target) => !target.label.trim() || !target.sequenceId || !target.revisionId)) {
                throw new Error('Every pooled target needs a label, saved sequence, and exact immutable revision.');
            }
            if (!isIntegerInRange(minMapq, 0, 60) || !isIntegerInRange(minAlignmentScoreMargin, 0, 1000)) {
                throw new Error('Pooled alignment thresholds are invalid.');
            }

            const receiptTargets = await Promise.all(targets.map(async (target) => {
                const receiptResponse = await issueMolBioNgsReceipt(target.sequenceId, { revision_id: target.revisionId });
                const receiptId = receiptResponse.data.receipt_id.trim();
                if (!receiptId) throw new Error(`No receipt was returned for ${target.targetId}.`);
                return {
                    target_id: target.targetId.trim(),
                    label: target.label.trim(),
                    ...(target.indistinguishableGroup.trim() ? { indistinguishable_group: target.indistinguishableGroup.trim() } : {}),
                    molbio_ngs_receipt_id: receiptId,
                };
            }));

            const payload: PooledReferenceAssignmentSubmitRequest = {
                idempotency_key: newIdempotencyKey('pooled-reference-assignment'),
                fastq_path: fastqPath.trim(),
                targets: receiptTargets,
                min_mapq: minMapq,
                min_alignment_score_margin: minAlignmentScoreMargin,
                ...prepareExecutionPlacement({ execution_target_id: executionTargetId, execution_policy: executionPolicy }),
            };
            return payload;
        }, async (request) => {
            const prepared = (await preparePooledReferenceAssignment(request)).data;
            return { request: prepared.request, previews: { assignment: prepared.preview } };
        }, (request, approvals) => submitPooledReferenceAssignment({ ...request, ...(request.execution_target_id ? { execution_plan_approval: approvals.assignment } : {}) })),
        onSuccess: (response) => {
            if (!response) return;
            setMessage(`Submitted pooled assignment ${response.data.assignment_job_id}.`);
            const search = new URLSearchParams(window.location.search);
            search.set('section', 'analyses');
            search.set('job_id', response.data.assignment_job_id);
            navigate(`/ngs?${search}`);
            queryClient.invalidateQueries({ queryKey: ['jobs'] });
        },
        onError: (error: unknown) => setMessage(extractApiErrorMessage(error)),
    });

    return (
        <section className="space-y-3 rounded-lg border border-[var(--accent-secondary)] bg-[var(--bg-secondary)] p-4 xl:col-span-12" data-testid="pooled-reference-assignment-panel">
            {submission.review}
            <div>
                <h2 className="text-base font-semibold text-[var(--text-primary)]">Pooled FASTQ reference assignment</h2>
                <p className="mt-1 text-xs text-[var(--text-secondary)]">Select 2-96 exact saved MolBio revisions. The job stops at REVIEW and requires explicit target release before consensus.</p>
            </div>
            <div className="flex flex-wrap items-center gap-2 rounded border border-[var(--border-primary)] bg-[var(--bg-tertiary)]/50 p-2 text-xs text-[var(--text-secondary)]">
                <span className="font-medium text-[var(--text-primary)]">FASTQ input</span>
                <span className="font-mono">{fastqPath ? formatPathDisplay(fastqPath) : 'Not selected'}</span>
                <button type="button" onClick={onFastqBrowse} className="rounded border border-[var(--border-primary)] px-2 py-1 text-[var(--text-primary)]">Browse FASTQ</button>
                <span className="ml-auto">{targets.length}/96 targets</span>
            </div>
            <div className="grid grid-cols-1 gap-2 md:grid-cols-2">
                <label className="text-xs text-[var(--text-secondary)]">Minimum MAPQ
                    <input type="number" min={0} max={60} value={minMapq} onChange={(event) => setMinMapq(coerceIntegerInput(event.target.value, 20, 0, 60))} className="mt-1 w-full rounded border border-[var(--border-primary)] bg-[var(--bg-tertiary)] px-2 py-1.5 text-sm text-[var(--text-primary)]" />
                </label>
                <label className="text-xs text-[var(--text-secondary)]">Minimum alignment score margin
                    <input type="number" min={0} max={1000} step={1} value={minAlignmentScoreMargin} onChange={(event) => setMinAlignmentScoreMargin(coerceIntegerInput(event.target.value, 5, 0, 1000))} className="mt-1 w-full rounded border border-[var(--border-primary)] bg-[var(--bg-tertiary)] px-2 py-1.5 text-sm text-[var(--text-primary)]" />
                </label>
            </div>
            <div className="overflow-x-auto rounded border border-[var(--border-primary)]">
                <table className="w-full min-w-[1000px] text-left text-xs">
                    <thead className="bg-[var(--bg-tertiary)] uppercase tracking-wide text-[var(--text-secondary)]"><tr><th className="px-2 py-2">Stable target ID</th><th className="px-2 py-2">Label</th><th className="px-2 py-2">Indistinguishable group</th><th className="px-2 py-2">Exact saved revision</th><th className="px-2 py-2">Digest</th><th className="px-2 py-2">Row</th></tr></thead>
                    <tbody className="divide-y divide-[var(--border-primary)]">
                        {targets.map((target) => (
                            <PooledTargetRow key={target.id} target={target} sequences={sequences} onChange={(next) => setTargets((previous) => previous.map((candidate) => candidate.id === target.id ? next : candidate))} />
                        ))}
                    </tbody>
                </table>
            </div>
            <div className="flex flex-wrap items-center gap-2">
                <button type="button" onClick={() => setTargets((previous) => previous.length < 96 ? [...previous, createPooledTarget(previous.length)] : previous)} disabled={targets.length >= 96} className="rounded border border-[var(--border-primary)] px-3 py-1.5 text-xs text-[var(--text-primary)] disabled:opacity-40">Add target</button>
                <button type="button" onClick={() => setTargets((previous) => previous.length > 2 ? previous.slice(0, -1) : previous)} disabled={targets.length <= 2} className="rounded border border-[var(--border-primary)] px-3 py-1.5 text-xs text-[var(--text-secondary)] disabled:opacity-40">Remove last target</button>
                <button type="button" onClick={() => submitMutation.mutate()} disabled={submitMutation.isPending} className="rounded bg-[var(--accent-primary)] px-3 py-1.5 text-xs text-[var(--text-on-accent)] disabled:cursor-not-allowed disabled:opacity-40">{submitMutation.isPending ? 'Submitting pooled assignment…' : 'Submit pooled assignment'}</button>
                {message && <span className="text-xs text-[var(--text-secondary)]">{message}</span>}
            </div>
        </section>
    );
}
