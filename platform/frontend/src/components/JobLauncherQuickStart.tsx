import { useDeferredValue, useMemo, useState } from 'react';
import { useQuery } from '@tanstack/react-query';
import { api, type Job, type UserTemplate } from '../lib/api';

const NON_LAUNCHER_MODELS = new Set([
    'nanopore',
    'family_msa_protein',
    'family_msa_nucleotide',
    'alignment',
    'bioxp',
]);

function formatShortDate(value: string | null | undefined): string {
    if (!value) return '—';
    const parsed = new Date(value);
    if (Number.isNaN(parsed.getTime())) return value.slice(0, 10);
    return parsed.toLocaleDateString(undefined, { year: 'numeric', month: 'short', day: 'numeric' });
}

export function useLauncherSavedTemplates(enabled: boolean) {
    return useQuery({
        queryKey: ['user-templates', 'launcher-quick-start'],
        enabled,
        staleTime: 30_000,
        queryFn: async () => {
            if (!api || typeof api.get !== 'function') return [] as UserTemplate[];
            const response = await api.get<UserTemplate[]>('/api/user-templates', {
                params: { exclude_mode: 'bioxp_workflow' },
            });
            const rows = Array.isArray(response?.data) ? response.data : [];
            return rows.filter(
                item => item.mode !== 'bioxp_workflow' && item.mode !== 'golden_gate_design',
            );
        },
    });
}

export function JobLauncherSavedTemplatesRail({
    templates,
    isLoading,
    onSelectTemplate,
    onOpenTemplateManager,
}: {
    templates: UserTemplate[];
    isLoading: boolean;
    onSelectTemplate: (template: UserTemplate) => void;
    onOpenTemplateManager: () => void;
}) {
    const [query, setQuery] = useState('');
    const deferredQuery = useDeferredValue(query);

    const filtered = useMemo(() => {
        const needle = deferredQuery.trim().toLowerCase();
        if (!needle) return templates;
        return templates.filter(item =>
            item.name.toLowerCase().includes(needle)
            || (item.model_id ?? '').toLowerCase().includes(needle)
            || (item.base_template_id ?? '').toLowerCase().includes(needle)
            || (item.description ?? '').toLowerCase().includes(needle),
        );
    }, [deferredQuery, templates]);

    const shown = filtered.slice(0, 6);

    return (
        <aside aria-label="Saved templates" className="flex min-w-0 flex-col">
            <section className="flex flex-1 flex-col rounded-xl border border-[var(--border-primary)] bg-[var(--card-bg)] p-3.5 shadow-[var(--shadow-card)]">
                <div className="mb-2.5 flex items-center justify-between gap-2">
                    <h2 className="text-[13px] font-bold text-[var(--text-primary)]">Saved Templates</h2>
                    <span className="text-[11px] font-semibold tabular-nums text-[var(--text-muted)]">
                        {isLoading ? 'Loading…' : `${filtered.length} saved`}
                    </span>
                </div>
                <input
                    type="search"
                    aria-label="Filter saved launcher templates"
                    value={query}
                    onChange={event => setQuery(event.target.value)}
                    placeholder="Filter saved launcher templates…"
                    className="mb-2.5 w-full rounded-lg border border-[var(--border-primary)] bg-[var(--bg-primary)] px-2.5 py-1.5 text-xs text-[var(--text-primary)] placeholder:text-[var(--text-muted)] focus:border-[var(--accent-primary)] focus:outline-none"
                />
                {isLoading ? (
                    <p className="py-4 text-center text-xs text-[var(--text-muted)]">Loading saved templates…</p>
                ) : shown.length === 0 ? (
                    <p className="py-4 text-center text-xs text-[var(--text-muted)]">
                        {deferredQuery.trim() ? 'No matching saved templates.' : 'No saved launcher templates yet.'}
                    </p>
                ) : (
                    <div className="flex flex-col gap-1.5">
                        {shown.map(template => {
                            const modelLabel = template.model_id || template.base_template_id || 'workflow';
                            return (
                                <div
                                    key={template.id}
                                    className="flex min-w-0 items-center justify-between gap-2 rounded-lg border border-[var(--border-primary)]/75 bg-[var(--bg-primary)]/50 px-2.5 py-2"
                                >
                                    <div className="min-w-0 flex-1">
                                        <div className="truncate text-xs font-semibold text-[var(--text-primary)]" title={template.name}>
                                            {template.name}
                                        </div>
                                        <div className="mt-1 flex items-center gap-1.5 text-[11px] text-[var(--text-muted)]">
                                            <span className="whitespace-nowrap rounded bg-[var(--accent-primary)]/14 px-1.5 py-0.5 font-mono text-[10.5px] text-[#a9c2ff]">
                                                {modelLabel}
                                            </span>
                                            <span className="whitespace-nowrap tabular-nums">
                                                {formatShortDate(template.updated_at || template.created_at)}
                                            </span>
                                        </div>
                                    </div>
                                    <button
                                        type="button"
                                        onClick={() => onSelectTemplate(template)}
                                        className="shrink-0 whitespace-nowrap rounded-md border border-[var(--border-secondary)] bg-[var(--bg-tertiary)] px-2.5 py-1 text-[11px] font-semibold text-[var(--text-primary)] transition-colors hover:border-[var(--accent-primary)] hover:text-[#b8cbff]"
                                    >
                                        Load
                                    </button>
                                </div>
                            );
                        })}
                    </div>
                )}
                <button
                    type="button"
                    onClick={onOpenTemplateManager}
                    className="mt-auto pt-2.5 text-left text-xs font-semibold text-[var(--accent-primary)] hover:underline"
                >
                    <span className="block border-t border-[var(--border-primary)]/60 pt-2.5">
                        Open Template Manager ({templates.length} total) &rarr;
                    </span>
                </button>
            </section>
        </aside>
    );
}

export function JobLauncherRecentRunsStrip({
    enabled,
    cloningJobId,
    onCloneJob,
}: {
    enabled: boolean;
    cloningJobId: string | null;
    onCloneJob: (job: Job) => void;
}) {
    const recentJobsQuery = useQuery({
        queryKey: ['launcher-recent-jobs'],
        enabled,
        staleTime: 30_000,
        queryFn: async () => {
            if (!api || typeof api.get !== 'function') return [] as Job[];
            const response = await api.get<{ jobs?: Job[] } | Job[]>('/api/jobs', {
                params: { limit: 12, exclude_ngs: true, exclude_alignments: true, summary: true },
            });
            const raw = response?.data;
            const items = Array.isArray(raw) ? raw : Array.isArray(raw?.jobs) ? raw.jobs : [];
            return items.filter(job => job?.model_id && !NON_LAUNCHER_MODELS.has(job.model_id));
        },
    });

    const jobs = (recentJobsQuery.data ?? []).slice(0, 4);
    if (!recentJobsQuery.isLoading && jobs.length === 0) return null;

    return (
        <section
            aria-label="Clone recent run"
            className="rounded-xl border border-[var(--border-primary)] bg-[var(--card-bg)] px-4 py-3.5 shadow-[var(--shadow-card)]"
        >
            <div className="mb-2.5 flex flex-wrap items-center justify-between gap-2">
                <h2 className="text-[13px] font-bold text-[var(--text-primary)]">Clone Recent Run</h2>
                <span className="text-[11px] font-medium text-[var(--text-muted)]">
                    Re-open a recent launcher job with its saved settings &amp; transfer policy
                </span>
            </div>
            {recentJobsQuery.isLoading ? (
                <p className="text-xs text-[var(--text-muted)]">Loading recent launcher runs…</p>
            ) : (
                <div className="grid grid-cols-1 gap-2.5 sm:grid-cols-2 xl:grid-cols-4">
                    {jobs.map(job => {
                        const isFailed = job.status === 'failed';
                        const isCompleted = job.status === 'completed';
                        const busy = cloningJobId === job.id;
                        return (
                            <div
                                key={job.id}
                                className="flex min-w-0 items-center justify-between gap-2 rounded-lg border border-[var(--border-primary)]/75 bg-[var(--bg-primary)]/50 px-2.5 py-2"
                            >
                                <div className="min-w-0 flex-1">
                                    <div className="truncate text-xs font-semibold text-[var(--text-primary)]" title={job.name}>
                                        {job.name}
                                    </div>
                                    <div className="mt-1 flex items-center gap-1.5 text-[11px] text-[var(--text-muted)]">
                                        <span className="whitespace-nowrap rounded bg-[var(--accent-primary)]/14 px-1.5 py-0.5 font-mono text-[10.5px] text-[#a9c2ff]">
                                            {job.model_id}
                                        </span>
                                        <span
                                            className={`whitespace-nowrap text-[10.5px] font-semibold ${isCompleted
                                                ? 'text-[var(--success)]'
                                                : isFailed
                                                    ? 'text-[var(--error)]'
                                                    : 'text-[var(--text-secondary)]'}`}
                                        >
                                            {job.status}
                                        </span>
                                    </div>
                                </div>
                                <button
                                    type="button"
                                    disabled={busy}
                                    onClick={() => onCloneJob(job)}
                                    className="shrink-0 whitespace-nowrap rounded-md border border-[var(--border-secondary)] bg-[var(--bg-tertiary)] px-2.5 py-1 text-[11px] font-semibold text-[var(--text-primary)] transition-colors hover:border-[var(--accent-primary)] hover:text-[#b8cbff] disabled:opacity-50"
                                >
                                    {busy ? 'Opening…' : 'Clone'}
                                </button>
                            </div>
                        );
                    })}
                </div>
            )}
        </section>
    );
}
