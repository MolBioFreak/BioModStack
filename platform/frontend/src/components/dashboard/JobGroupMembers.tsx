import React, { useState } from 'react';
import { useQuery } from '@tanstack/react-query';
import { fetchJobs } from '../../lib/api';
import type { Job, JobGroup } from '../../lib/api';
import { jobPollingInterval } from '../../lib/queryPolling';

export const GROUP_MEMBERS_PER_PAGE = 10;

export interface GroupMemberQuery {
    status?: string;
    q?: string;
    exclude_ngs?: boolean;
    exclude_alignments?: boolean;
}

const STATUS_ORDER: Job['status'][] = ['running', 'queued', 'awaiting_input', 'failed', 'completed', 'cancelled'];
const STATUS_LABEL: Partial<Record<Job['status'], string>> = {
    running: 'running', queued: 'queued', awaiting_input: 'awaiting', failed: 'failed', completed: 'done', cancelled: 'cancelled',
};
const STATUS_CHIP: Partial<Record<Job['status'], string>> = {
    queued: 'bg-slate-500/20 text-slate-300',
    running: 'bg-blue-500/20 text-blue-400',
    awaiting_input: 'bg-amber-500/20 text-amber-400',
    completed: 'bg-green-500/20 text-green-400',
    failed: 'bg-red-500/20 text-red-400',
    cancelled: 'bg-orange-500/20 text-orange-400',
};

/** Per-status member counts for a whole group (not just the visible page). */
export function GroupStatusChips({ counts }: { counts: JobGroup['status_counts'] }) {
    const present = STATUS_ORDER.filter(status => (counts[status] ?? 0) > 0);
    return (
        <span className="flex flex-wrap gap-1">
            {present.map(status => (
                <span key={status} className={`whitespace-nowrap rounded px-2 py-0.5 text-xs font-medium ${STATUS_CHIP[status]}`}>
                    {counts[status]} {STATUS_LABEL[status]}
                </span>
            ))}
        </span>
    );
}

export function groupOutputLabel(group: Pick<JobGroup, 'output_count' | 'output_kind'>): string {
    if (!group.output_count) return '—';
    return `${group.output_count.toLocaleString()} ${group.output_kind}${group.output_count === 1 ? '' : 's'}`;
}

type Tab = 'active' | Job['status'];

/**
 * Members of one expanded batch or name family, read one bounded page at a time.
 * Cancelled members are hidden by default; each status has its own tab.
 */
export function JobGroupMembers({
    group,
    memberQuery,
    variant,
    renderRow,
    colSpan = 6,
}: {
    group: JobGroup;
    memberQuery: GroupMemberQuery;
    variant: 'table' | 'cards';
    renderRow: (job: Job) => React.ReactNode;
    colSpan?: number;
}) {
    const initialTab: Tab = memberQuery.status ? memberQuery.status as Tab : 'active';
    const [tab, setTab] = useState<Tab>(initialTab);
    const [offset, setOffset] = useState(0);
    const [filter, setFilter] = useState('');
    const counts = group.status_counts;
    const cancelled = counts.cancelled ?? 0;
    const activeCount = group.job_count - cancelled;
    const tabs: Array<{ key: Tab; label: string; count: number }> = [
        { key: 'active', label: 'Active + done', count: activeCount },
        ...STATUS_ORDER.filter(status => (counts[status] ?? 0) > 0)
            .map(status => ({ key: status as Tab, label: status === 'completed' ? 'Done' : status === 'awaiting_input' ? 'Awaiting' : status[0].toUpperCase() + status.slice(1), count: counts[status] ?? 0 })),
    ];
    const membersQuery = useQuery({
        queryKey: ['jobs', 'dashboard-group-members', group.key, group.job_ids?.join(',') ?? '', tab, filter,
            memberQuery.q ?? '', memberQuery.exclude_ngs ?? false, memberQuery.exclude_alignments ?? false, offset],
        queryFn: ({ signal }) => fetchJobs({
            ...(group.kind === 'batch' && group.batch_id ? { batch_id: group.batch_id } : { job_ids: group.job_ids ?? [], include_children: true }),
            status: tab === 'active' ? undefined : tab,
            exclude_cancelled: tab === 'active',
            // Search is one literal substring: an in-group filter narrows by its own text.
            q: filter.trim() || memberQuery.q,
            exclude_ngs: memberQuery.exclude_ngs,
            exclude_alignments: memberQuery.exclude_alignments,
            limit: GROUP_MEMBERS_PER_PAGE,
            offset,
            summary: true,
        }, undefined, signal),
        refetchInterval: (query) => jobPollingInterval(5000, query),
        refetchIntervalInBackground: false,
        refetchOnWindowFocus: false,
        placeholderData: previous => previous,
    });
    const jobs = membersQuery.data?.data.jobs ?? [];
    const total = membersQuery.data?.data.total ?? 0;
    const pageLabel = membersQuery.isLoading
        ? 'Loading…'
        : `${total ? offset + 1 : 0}–${offset + jobs.length} of ${total}${tab === 'active' && cancelled ? ' · cancelled hidden' : ''}`;

    const toolbar = (
        <div className="flex flex-wrap items-center justify-between gap-2">
            <div className="flex flex-wrap gap-1.5" role="tablist" aria-label={`${group.name} members by status`}>
                {tabs.map(item => (
                    <button
                        key={item.key}
                        type="button"
                        role="tab"
                        aria-selected={tab === item.key}
                        onClick={event => { event.stopPropagation(); setTab(item.key); setOffset(0); }}
                        className={`whitespace-nowrap rounded-lg border px-2.5 py-1 text-xs font-semibold transition-colors ${tab === item.key
                            ? 'border-accent/60 bg-accent/15 text-white'
                            : 'border-slate-700 text-slate-400 hover:text-slate-200'}`}
                    >
                        {item.label} {item.count}
                    </button>
                ))}
            </div>
            <input
                type="search"
                value={filter}
                aria-label={`Filter ${group.name}`}
                placeholder={group.kind === 'batch' ? 'Filter in this batch' : 'Filter in this group'}
                onClick={event => event.stopPropagation()}
                onChange={event => { setFilter(event.target.value); setOffset(0); }}
                className={`${variant === 'cards' ? 'w-full' : 'w-52'} rounded-lg border border-slate-700 bg-slate-900 px-2.5 py-1 text-xs text-slate-200`}
            />
        </div>
    );
    const pager = (
        <div className="flex items-center justify-between gap-2 text-xs text-slate-400">
            <span>{membersQuery.isError ? 'Members could not be read.' : pageLabel}</span>
            <span className="flex gap-2">
                <button type="button" className="rounded border border-slate-700 px-2 py-0.5 disabled:opacity-40"
                    disabled={offset === 0} onClick={event => { event.stopPropagation(); setOffset(value => Math.max(0, value - GROUP_MEMBERS_PER_PAGE)); }}>Previous</button>
                <button type="button" className="rounded border border-slate-700 px-2 py-0.5 disabled:opacity-40"
                    disabled={offset + GROUP_MEMBERS_PER_PAGE >= total} onClick={event => { event.stopPropagation(); setOffset(value => value + GROUP_MEMBERS_PER_PAGE); }}>Next</button>
            </span>
        </div>
    );

    if (variant === 'cards') {
        return (
            <div className="mt-3 space-y-2 border-l border-accent/20 pl-3">
                {toolbar}
                {jobs.map(job => <React.Fragment key={job.id}>{renderRow(job)}</React.Fragment>)}
                {pager}
            </div>
        );
    }
    return (
        <>
            <tr className="border-b border-slate-700/50 bg-slate-900/60">
                <td colSpan={colSpan} className="py-2 pl-12 pr-4">{toolbar}</td>
            </tr>
            {jobs.map(job => <React.Fragment key={job.id}>{renderRow(job)}</React.Fragment>)}
            <tr className="border-b border-accent/30 bg-slate-900/60">
                <td colSpan={colSpan} className="py-2 pl-12 pr-4">{pager}</td>
            </tr>
        </>
    );
}
