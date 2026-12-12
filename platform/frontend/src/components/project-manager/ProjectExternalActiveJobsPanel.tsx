import { useMemo, useState } from 'react';
import { Link } from 'react-router-dom';
import { ArrowDownToLine, BookmarkPlus, ChevronDown, ChevronRight, ExternalLink } from 'lucide-react';
import type { ProjectExternalActiveJob } from '../../lib/api/projectJobCards';

interface ProjectExternalActiveJobsPanelProps {
    jobs: readonly ProjectExternalActiveJob[];
    busy: boolean;
    onAdoptAll: (recallToStaged: boolean, jobIds?: string[]) => void;
}

function stateBadge(state: ProjectExternalActiveJob['effective_state']): { label: string; className: string } {
    switch (state) {
        case 'running':
            return { label: 'Running', className: 'border-accent/50 bg-accent/15 text-accent' };
        case 'preparing':
            return { label: 'Preparing', className: 'border-accent/40 bg-accent/10 text-accent' };
        case 'awaiting_input':
            return { label: 'Awaiting Input', className: 'border-warning/60 bg-warning/15 text-warning' };
        case 'queued':
        default:
            return { label: 'Queued (Live GPU Queue)', className: 'border-warning/50 bg-warning/10 text-warning' };
    }
}

export function ProjectExternalActiveJobsPanel({
    jobs,
    busy,
    onAdoptAll,
}: ProjectExternalActiveJobsPanelProps) {
    const [confirmRecallGroup, setConfirmRecallGroup] = useState<string | null>(null);
    const [collapsedGroups, setCollapsedGroups] = useState<Record<string, boolean>>({});
    const [limitByGroup, setLimitByGroup] = useState<Record<string, number>>({});

    const recallableAll = useMemo(() => jobs.filter((j) => j.can_recall_to_staged), [jobs]);
    const grouped = useMemo(() => {
        const map = new Map<string, { key: string; title: string; items: ProjectExternalActiveJob[] }>();
        for (const job of jobs) {
            const title = job.batch_name || job.experiment_name || job.type_label || 'Active Project Jobs';
            const existing = map.get(title);
            if (existing) existing.items.push(job);
            else map.set(title, { key: title, title, items: [job] });
        }
        return [...map.values()];
    }, [jobs]);

    if (jobs.length === 0) return null;

    return (
        <div className="space-y-3 rounded-xl border border-warning/40 bg-warning/5 p-3.5">
            <div className="flex flex-wrap items-start justify-between gap-3">
                <div className="min-w-0 flex-1 space-y-0.5">
                    <div className="flex flex-wrap items-center gap-2">
                        <h3 className="text-sm font-semibold text-content-primary">
                            Active &amp; Queued Project Jobs Submitted Directly ({jobs.length})
                        </h3>
                        <span className="rounded-full border border-warning/50 bg-warning/10 px-2 py-0.5 font-mono text-[11px] font-semibold text-warning">
                            {recallableAll.length} queued · {jobs.length - recallableAll.length} running/preparing
                        </span>
                    </div>
                    <p className="text-xs text-content-muted">
                        These jobs are attached to this project via workflow setups / launch contexts and are already in the live scheduler queue (not yet wrapped as Project Job Cards). Track them as cards without changing the queue, or move unstarted queued jobs back into this project&apos;s Staged queue.
                    </p>
                </div>

                <div className="flex shrink-0 flex-wrap items-center gap-2">
                    <button
                        type="button"
                        disabled={busy}
                        onClick={() => onAdoptAll(false)}
                        className="inline-flex items-center gap-1.5 rounded-lg border border-accent/60 bg-accent/15 px-3 py-1.5 text-xs font-semibold text-accent hover:bg-accent/25 disabled:opacity-50"
                    >
                        <BookmarkPlus className="h-3.5 w-3.5" />
                        {busy ? 'Working…' : `Track All as Job Cards (${jobs.length})`}
                    </button>
                    {recallableAll.length > 0 && (
                        confirmRecallGroup === '__all__' ? (
                            <div className="flex items-center gap-1.5 rounded-lg border border-warning/50 bg-surface px-2.5 py-1 text-xs">
                                <span className="text-warning">Move {recallableAll.length} queued jobs to Staged?</span>
                                <button
                                    type="button"
                                    disabled={busy}
                                    onClick={() => {
                                        setConfirmRecallGroup(null);
                                        onAdoptAll(true, recallableAll.map((j) => j.job_id));
                                    }}
                                    className="rounded bg-warning px-2 py-0.5 font-semibold text-black hover:opacity-90 disabled:opacity-50"
                                >
                                    Confirm
                                </button>
                                <button
                                    type="button"
                                    onClick={() => setConfirmRecallGroup(null)}
                                    className="rounded border border-border-primary px-2 py-0.5 text-content-muted hover:text-content-primary"
                                >
                                    Cancel
                                </button>
                            </div>
                        ) : (
                            <button
                                type="button"
                                disabled={busy}
                                onClick={() => setConfirmRecallGroup('__all__')}
                                className="inline-flex items-center gap-1.5 rounded-lg border border-warning/60 bg-warning/10 px-3 py-1.5 text-xs font-semibold text-warning hover:bg-warning/20 disabled:opacity-50"
                            >
                                <ArrowDownToLine className="h-3.5 w-3.5" />
                                Move Queued → Project Queue ({recallableAll.length})
                            </button>
                        )
                    )}
                </div>
            </div>

            <div className="space-y-2">
                {grouped.map((group) => {
                    const isCollapsed = Boolean(collapsedGroups[group.key]);
                    const limit = limitByGroup[group.key] ?? 12;
                    const recallableInGroup = group.items.filter((j) => j.can_recall_to_staged);
                    const visible = group.items.slice(0, limit);

                    return (
                        <div key={group.key} className="overflow-hidden rounded-lg border border-border-primary bg-surface">
                            <div className="flex flex-wrap items-center justify-between gap-2 bg-surface-secondary px-3 py-2 text-xs">
                                <button
                                    type="button"
                                    onClick={() => setCollapsedGroups((prev) => ({ ...prev, [group.key]: !prev[group.key] }))}
                                    className="flex min-w-0 flex-1 items-center gap-1.5 text-left font-semibold text-content-primary"
                                >
                                    {isCollapsed ? <ChevronRight className="h-3.5 w-3.5 shrink-0 text-content-muted" /> : <ChevronDown className="h-3.5 w-3.5 shrink-0 text-content-muted" />}
                                    <span className="truncate">{group.title}</span>
                                    <span className="rounded-full border border-border-primary bg-surface px-2 py-0.2 font-mono text-[11px] text-content-muted">
                                        {group.items.length}
                                    </span>
                                </button>
                                <div className="flex shrink-0 items-center gap-1.5">
                                    <button
                                        type="button"
                                        disabled={busy}
                                        onClick={() => onAdoptAll(false, group.items.map((j) => j.job_id))}
                                        className="rounded border border-border-primary bg-surface px-2 py-0.5 text-[11px] font-medium text-content-primary hover:bg-surface-tertiary disabled:opacity-50"
                                    >
                                        Track group
                                    </button>
                                    {recallableInGroup.length > 0 && (
                                        confirmRecallGroup === group.key ? (
                                            <button
                                                type="button"
                                                disabled={busy}
                                                onClick={() => {
                                                    setConfirmRecallGroup(null);
                                                    onAdoptAll(true, recallableInGroup.map((j) => j.job_id));
                                                }}
                                                className="rounded bg-warning px-2 py-0.5 text-[11px] font-semibold text-black"
                                            >
                                                Confirm recall ({recallableInGroup.length})
                                            </button>
                                        ) : (
                                            <button
                                                type="button"
                                                disabled={busy}
                                                onClick={() => setConfirmRecallGroup(group.key)}
                                                className="rounded border border-warning/50 bg-warning/10 px-2 py-0.5 text-[11px] font-medium text-warning hover:bg-warning/20 disabled:opacity-50"
                                            >
                                                Recall to Staged ({recallableInGroup.length})
                                            </button>
                                        )
                                    )}
                                </div>
                            </div>

                            {!isCollapsed && (
                                <div className="divide-y divide-border-primary">
                                    {visible.map((job) => {
                                        const badge = stateBadge(job.effective_state);
                                        return (
                                            <div key={job.job_id} className="flex flex-wrap items-center justify-between gap-2 px-3 py-2 text-xs">
                                                <div className="min-w-0 flex-1 space-y-1">
                                                    <div className="flex flex-wrap items-center gap-1.5">
                                                        <span className="truncate font-semibold text-content-primary" title={job.name}>
                                                            {job.name}
                                                        </span>
                                                        <span className={`rounded-full border px-2 py-0.5 text-[10px] font-semibold ${badge.className}`}>
                                                            {badge.label}
                                                        </span>
                                                        <span className="rounded border border-border-primary bg-surface-secondary px-1.5 py-0.5 text-[10px] text-content-muted">
                                                            {job.type_label}
                                                        </span>
                                                        <span className="rounded border border-border-primary bg-surface-secondary px-1.5 py-0.5 text-[10px] text-content-muted">
                                                            {job.execution_target_label}
                                                        </span>
                                                    </div>
                                                    {job.settings_summary.length > 0 && (
                                                        <div className="flex flex-wrap gap-1.5 text-[11px] text-content-muted">
                                                            {job.settings_summary.slice(0, 3).map((field) => (
                                                                <span key={field.key} className="rounded bg-surface-secondary px-1.5 py-0.5">
                                                                    <strong className="font-medium text-content-secondary">{field.label}:</strong> {field.value}
                                                                </span>
                                                            ))}
                                                        </div>
                                                    )}
                                                </div>
                                                <div className="flex shrink-0 items-center gap-1.5">
                                                    <Link
                                                        to={job.open_href}
                                                        className="inline-flex items-center gap-1 rounded border border-accent/50 bg-accent/10 px-2 py-1 font-semibold text-accent hover:bg-accent/20"
                                                    >
                                                        Open Job <ExternalLink className="h-3 w-3" />
                                                    </Link>
                                                </div>
                                            </div>
                                        );
                                    })}
                                    {group.items.length > limit && (
                                        <div className="px-3 py-2 text-center">
                                            <button
                                                type="button"
                                                onClick={() => setLimitByGroup((prev) => ({ ...prev, [group.key]: limit + 25 }))}
                                                className="text-xs font-semibold text-accent hover:underline"
                                            >
                                                Show more ({group.items.length - limit} remaining)
                                            </button>
                                        </div>
                                    )}
                                </div>
                            )}
                        </div>
                    );
                })}
            </div>
        </div>
    );
}
