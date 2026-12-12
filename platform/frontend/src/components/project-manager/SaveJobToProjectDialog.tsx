import { useEffect, useMemo, useState } from 'react';
import { Link } from 'react-router-dom';
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { listProjects, projectManagerErrorMessage } from '../../lib/projectManager';
import {
    saveJobAsProjectCard,
    type ProjectJobCard,
    type ProjectJobCardState,
} from '../../lib/api/projectJobCards';
import type { Job } from '../../lib/api/typesJobs';

export function isInternalChildJob(
    job: Pick<Job, 'parent_job_id' | 'model_id' | 'mode'>,
): boolean {
    if (job.parent_job_id) return true;
    const modelId = (job.model_id ?? '').trim().toLowerCase();
    const mode = (job.mode ?? '').trim().toLowerCase();
    if (modelId.endsWith('_child') || mode.endsWith('_child')) return true;
    if ((modelId === 'molecular_dynamics' || modelId === 'md') && mode === 'replica') return true;
    return false;
}

export interface SaveJobToProjectDialogProps {
    open: boolean;
    job: Pick<Job, 'id' | 'name' | 'model_id' | 'mode'> | null;
    onClose: () => void;
    onSaved?: (card: ProjectJobCard) => void;
}

const CARD_STATE_OPTIONS: Array<{ value: ProjectJobCardState; label: string; hint: string }> = [
    { value: 'draft', label: 'Draft', hint: 'Save for later editing before staging.' },
    { value: 'staged', label: 'Staged', hint: 'Ready to queue in the Project Hub.' },
    { value: 'template', label: 'Template', hint: 'Reusable starting point for new cards.' },
];

function extractSaveErrorMessage(error: unknown): string {
    if (error && typeof error === 'object' && 'response' in error) {
        const detail = (error as { response?: { data?: { detail?: unknown } } }).response?.data?.detail;
        if (typeof detail === 'string' && detail.trim()) return detail;
        if (detail && typeof detail === 'object') {
            const record = detail as Record<string, unknown>;
            if (typeof record.detail === 'string' && record.detail.trim()) return record.detail;
            if (typeof record.message === 'string' && record.message.trim()) return record.message;
        }
    }
    return projectManagerErrorMessage(error);
}

export function SaveJobToProjectDialog({
    open,
    job,
    onClose,
    onSaved,
}: SaveJobToProjectDialogProps) {
    const queryClient = useQueryClient();
    const [projectId, setProjectId] = useState('');
    const [cardName, setCardName] = useState('');
    const [cardState, setCardState] = useState<ProjectJobCardState>('draft');
    const [savedCard, setSavedCard] = useState<ProjectJobCard | null>(null);

    const projectsQuery = useQuery({
        queryKey: ['project-manager', 'save-job-projects'],
        queryFn: ({ signal }) => listProjects(signal),
        enabled: open,
    });

    const eligibleProjects = useMemo(
        () =>
            (projectsQuery.data?.items ?? []).filter(
                (project) =>
                    project.lifecycle_state !== 'archived' &&
                    project.project_scope !== 'ngs_molbio_local',
            ),
        [projectsQuery.data?.items],
    );

    const saveMutation = useMutation({
        mutationFn: async () => {
            if (!job) throw new Error('Job is missing.');
            if (!projectId) throw new Error('Select a project.');
            const trimmedName = cardName.trim();
            if (!trimmedName) throw new Error('Card name is required.');
            return saveJobAsProjectCard(job.id, {
                project_id: projectId,
                name: trimmedName,
                card_state: cardState,
            });
        },
        onSuccess: async (card) => {
            setSavedCard(card);
            await Promise.all([
                queryClient.invalidateQueries({ queryKey: ['project-job-cards', projectId] }),
                queryClient.invalidateQueries({ queryKey: ['project-hub', projectId] }),
                queryClient.invalidateQueries({ queryKey: ['projects-index'] }),
            ]);
            onSaved?.(card);
        },
    });

    useEffect(() => {
        if (!open || !job) return;
        setCardName(job.name || '');
        setCardState('draft');
        setSavedCard(null);
        saveMutation.reset();
        // eslint-disable-next-line react-hooks/exhaustive-deps
    }, [open, job?.id]);

    useEffect(() => {
        if (!open) return;
        if (projectId && eligibleProjects.some((p) => p.id === projectId)) return;
        setProjectId(eligibleProjects[0]?.id ?? '');
    }, [eligibleProjects, open, projectId]);

    if (!open || !job) return null;

    const selectedStateOption =
        CARD_STATE_OPTIONS.find((option) => option.value === cardState) ?? CARD_STATE_OPTIONS[0];
    const canSubmit =
        Boolean(projectId) &&
        Boolean(cardName.trim()) &&
        !projectsQuery.isLoading &&
        !saveMutation.isPending;

    return (
        <div
            className="fixed inset-0 z-[100] grid place-items-center bg-black/70 p-4"
            onMouseDown={(event) => {
                if (event.currentTarget === event.target && !saveMutation.isPending) onClose();
            }}
        >
            <section
                role="dialog"
                aria-modal="true"
                aria-labelledby="save-job-to-project-title"
                className="w-full max-w-lg rounded-2xl border border-slate-700 bg-slate-900 text-slate-100 shadow-2xl"
            >
                <header className="flex items-center justify-between border-b border-slate-700 px-5 py-4">
                    <div>
                        <h2 id="save-job-to-project-title" className="text-lg font-semibold text-slate-100">
                            Save to Project
                        </h2>
                        <p className="mt-0.5 text-xs text-slate-400">
                            {job.model_id} · {job.mode}
                        </p>
                    </div>
                    <button
                        type="button"
                        disabled={saveMutation.isPending}
                        onClick={onClose}
                        className="rounded-lg border border-slate-600 px-3 py-1.5 text-xs font-medium text-slate-200 hover:bg-slate-800"
                    >
                        Close
                    </button>
                </header>

                <form
                    className="space-y-4 p-5"
                    onSubmit={(event) => {
                        event.preventDefault();
                        if (canSubmit) saveMutation.mutate();
                    }}
                >
                    <label className="block text-xs font-semibold text-slate-200">
                        Project
                        <select
                            aria-label="Target project"
                            value={projectId}
                            disabled={projectsQuery.isLoading || saveMutation.isPending || eligibleProjects.length === 0}
                            onChange={(event) => setProjectId(event.target.value)}
                            className="mt-1.5 w-full rounded-lg border border-slate-600 bg-slate-950 px-3 py-2 text-sm text-slate-100 focus:border-cyan-400 focus:outline-none disabled:opacity-60"
                        >
                            {projectsQuery.isLoading ? (
                                <option value="">Loading projects…</option>
                            ) : eligibleProjects.length === 0 ? (
                                <option value="">No eligible projects available</option>
                            ) : (
                                eligibleProjects.map((project) => (
                                    <option key={project.id} value={project.id}>
                                        {project.name}
                                    </option>
                                ))
                            )}
                        </select>
                    </label>

                    <label className="block text-xs font-semibold text-slate-200">
                        Card name
                        <input
                            aria-label="Card name"
                            required
                            maxLength={255}
                            value={cardName}
                            disabled={saveMutation.isPending}
                            onChange={(event) => setCardName(event.target.value)}
                            placeholder="Job card name"
                            className="mt-1.5 w-full rounded-lg border border-slate-600 bg-slate-950 px-3 py-2 text-sm text-slate-100 placeholder:text-slate-400 focus:border-cyan-400 focus:outline-none disabled:opacity-60"
                        />
                    </label>

                    <label className="block text-xs font-semibold text-slate-200">
                        Save as
                        <select
                            aria-label="Card state"
                            value={cardState}
                            disabled={saveMutation.isPending}
                            onChange={(event) => setCardState(event.target.value as ProjectJobCardState)}
                            className="mt-1.5 w-full rounded-lg border border-slate-600 bg-slate-950 px-3 py-2 text-sm text-slate-100 focus:border-cyan-400 focus:outline-none disabled:opacity-60"
                        >
                            {CARD_STATE_OPTIONS.map((option) => (
                                <option key={option.value} value={option.value}>
                                    {option.label}
                                </option>
                            ))}
                        </select>
                        <span className="mt-1 block text-[11px] font-normal text-slate-400">
                            {selectedStateOption.hint}
                        </span>
                    </label>

                    {(projectsQuery.isError || saveMutation.isError) && (
                        <p
                            role="alert"
                            className="rounded-lg border border-red-500/50 bg-red-950/60 px-3 py-2 text-xs text-red-200"
                        >
                            {extractSaveErrorMessage(saveMutation.error ?? projectsQuery.error)}
                        </p>
                    )}

                    {savedCard && (
                        <div
                            role="status"
                            className="flex flex-wrap items-center justify-between gap-2 rounded-lg border border-emerald-500/50 bg-emerald-950/40 px-3 py-2 text-xs text-emerald-200"
                        >
                            <span>Saved "{savedCard.name}" as {savedCard.card_state}.</span>
                            {projectId && (
                                <Link
                                    to={`/projects/${encodeURIComponent(projectId)}`}
                                    onClick={onClose}
                                    className="font-semibold text-cyan-300 hover:underline"
                                >
                                    Open Project
                                </Link>
                            )}
                        </div>
                    )}

                    <div className="flex justify-end gap-2 border-t border-slate-700 pt-4">
                        <button
                            type="button"
                            disabled={saveMutation.isPending}
                            onClick={onClose}
                            className="rounded-lg border border-slate-600 px-4 py-2 text-xs font-semibold text-slate-200 hover:bg-slate-800"
                        >
                            {savedCard ? 'Done' : 'Cancel'}
                        </button>
                        <button
                            type="submit"
                            disabled={!canSubmit}
                            className="rounded-lg bg-cyan-600 px-4 py-2 text-xs font-semibold text-white hover:bg-cyan-500 disabled:opacity-50"
                        >
                            {saveMutation.isPending ? 'Saving…' : 'Save Card'}
                        </button>
                    </div>
                </form>
            </section>
        </div>
    );
}
