import { useMemo, useState } from 'react';
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { Link } from 'react-router-dom';
import { ChevronDown, ChevronRight, ExternalLink, FileCode2, FolderKanban, Layers, PlusCircle } from 'lucide-react';
import {
    getProjectWorkflowSetup,
    projectManagerErrorMessage,
    type ProjectHubWorkflowSetupItem,
} from '../../lib/projectManager';
import { saveJobAsProjectCard } from '../../lib/api/projectJobCards';
import { sanitizeDisplayValue } from '../../lib/blobRefs';
import { nativeDestination } from './ProjectWorkflowSetup';

type StatusFilter = 'all' | 'open' | 'active' | 'completed' | 'failed';
type GroupMode = 'group' | 'flat';

const ACTIVE_STATUSES = new Set(['queued', 'preparing', 'running', 'awaiting_input']);

function normalizedJobState(item: ProjectHubWorkflowSetupItem): 'open' | 'active' | 'completed' | 'failed' | 'submitted' {
    if (item.state === 'open') return 'open';
    const js = (item.job_status ?? '').trim().toLowerCase();
    if (ACTIVE_STATUSES.has(js)) return 'active';
    if (js === 'completed') return 'completed';
    if (js === 'failed' || js === 'cancelled' || js === 'canceled') return 'failed';
    return 'submitted';
}

function statusPillMeta(item: ProjectHubWorkflowSetupItem): { label: string; className: string } {
    if (item.state === 'open') {
        return { label: 'Open Draft', className: 'border-accent/50 bg-accent/10 text-accent' };
    }
    const js = (item.job_status ?? '').trim().toLowerCase();
    if (js === 'queued') return { label: 'Queued', className: 'border-warning/50 bg-warning/10 text-warning' };
    if (js === 'running' || js === 'preparing') return { label: js === 'running' ? 'Running' : 'Preparing', className: 'border-accent/50 bg-accent/15 text-accent' };
    if (js === 'awaiting_input') return { label: 'Awaiting Input', className: 'border-warning/60 bg-warning/15 text-warning' };
    if (js === 'completed') return { label: 'Completed', className: 'border-success/50 bg-success/10 text-success' };
    if (js === 'failed') return { label: 'Failed', className: 'border-error/50 bg-error/10 text-error' };
    if (js === 'cancelled' || js === 'canceled') return { label: 'Cancelled', className: 'border-border-primary bg-surface text-content-muted' };
    return { label: item.state || 'Submitted', className: 'border-border-primary bg-surface text-content-muted' };
}

function formatShortDate(iso: string | null | undefined): string {
    if (!iso) return '';
    const d = new Date(iso);
    if (Number.isNaN(d.getTime())) return iso.slice(0, 10);
    return d.toLocaleDateString(undefined, { month: 'short', day: 'numeric' });
}

interface ProjectWorkflowSetupsSectionProps {
    projectId: string;
    setups: readonly ProjectHubWorkflowSetupItem[];
}

export function ProjectWorkflowSetupsSection({ projectId, setups }: ProjectWorkflowSetupsSectionProps) {
    const queryClient = useQueryClient();
    const [open, setOpen] = useState(false);
    const [search, setSearch] = useState('');
    const [statusFilter, setStatusFilter] = useState<StatusFilter>('all');
    const [groupMode, setGroupMode] = useState<GroupMode>('group');
    const [collapsedGroups, setCollapsedGroups] = useState<Record<string, boolean>>({});
    const [visibleLimitByGroup, setVisibleLimitByGroup] = useState<Record<string, number>>({});
    const [inspectedId, setInspectedId] = useState<string | null>(null);
    const [showRawJson, setShowRawJson] = useState(false);
    const [saveNotice, setSaveNotice] = useState<string | null>(null);
    const [saveError, setSaveError] = useState<string | null>(null);

    const inspectedQuery = useQuery({
        queryKey: ['saved-setup', projectId, inspectedId],
        enabled: Boolean(inspectedId),
        queryFn: () => getProjectWorkflowSetup(projectId, inspectedId!),
    });

    const saveCardMutation = useMutation({
        mutationFn: async (item: ProjectHubWorkflowSetupItem) => {
            if (!item.job_id) throw new Error('This setup does not have a linked job to copy.');
            return saveJobAsProjectCard(item.job_id, {
                project_id: projectId,
                experiment_id: item.experiment_id ?? null,
                name: item.label,
                card_state: 'staged',
            });
        },
        onMutate: () => {
            setSaveNotice(null);
            setSaveError(null);
        },
        onSuccess: async (card) => {
            setSaveNotice(`Saved "${card.name}" to Job Cards & Queue (Staged).`);
            await queryClient.invalidateQueries({ queryKey: ['project-job-cards', projectId] });
        },
        onError: (err) => setSaveError(projectManagerErrorMessage(err)),
    });

    const counts = useMemo(() => {
        let openCount = 0;
        let activeCount = 0;
        let completedCount = 0;
        let failedCount = 0;
        for (const s of setups) {
            const st = normalizedJobState(s);
            if (st === 'open') openCount += 1;
            else if (st === 'active') activeCount += 1;
            else if (st === 'completed') completedCount += 1;
            else if (st === 'failed') failedCount += 1;
        }
        return { total: setups.length, open: openCount, active: activeCount, completed: completedCount, failed: failedCount };
    }, [setups]);

    const filtered = useMemo(() => {
        const needle = search.trim().toLowerCase();
        return setups.filter((item) => {
            const st = normalizedJobState(item);
            if (statusFilter !== 'all' && st !== statusFilter) return false;
            if (!needle) return true;
            const hay = [
                item.label,
                item.workflow_label,
                item.experiment_name,
                item.batch_name,
                item.batch_id,
                item.job_status,
                item.capability_id,
                ...(item.settings_summary ?? []).map((f) => `${f.label} ${f.value}`),
            ].filter(Boolean).join(' ').toLowerCase();
            return hay.includes(needle);
        });
    }, [search, setups, statusFilter]);

    const grouped = useMemo(() => {
        if (groupMode === 'flat') {
            return [{ key: '__all__', title: 'All workflow setups', items: filtered }];
        }
        const map = new Map<string, { key: string; title: string; items: ProjectHubWorkflowSetupItem[] }>();
        for (const item of filtered) {
            const groupTitle = item.experiment_name || item.batch_name || item.workflow_label || 'Other setups';
            const existing = map.get(groupTitle);
            if (existing) existing.items.push(item);
            else map.set(groupTitle, { key: groupTitle, title: groupTitle, items: [item] });
        }
        return [...map.values()];
    }, [filtered, groupMode]);

    if (setups.length === 0) return null;

    const toggleGroup = (key: string) => setCollapsedGroups((prev) => ({ ...prev, [key]: !prev[key] }));
    const showMore = (key: string) => setVisibleLimitByGroup((prev) => ({ ...prev, [key]: (prev[key] ?? 20) + 30 }));

    return (
        <section className="overflow-hidden rounded-xl border border-border-primary bg-surface-secondary">
            <button
                type="button"
                aria-expanded={open}
                onClick={() => setOpen((prev) => !prev)}
                className="flex w-full flex-wrap items-center justify-between gap-2 px-4 py-3 text-left transition hover:bg-surface-tertiary/60"
            >
                <div className="flex flex-wrap items-center gap-2">
                    {open ? <ChevronDown className="h-4 w-4 text-content-muted" /> : <ChevronRight className="h-4 w-4 text-content-muted" />}
                    <span className="text-sm font-semibold text-content-primary">Saved workflow setups</span>
                    <span className="rounded-full border border-border-primary bg-surface px-2 py-0.5 font-mono text-xs font-semibold text-content-primary">
                        {counts.total}
                    </span>
                    {counts.open > 0 && (
                        <span className="rounded-full border border-accent/40 bg-accent/10 px-2 py-0.5 text-[11px] font-medium text-accent">
                            {counts.open} open draft{counts.open === 1 ? '' : 's'}
                        </span>
                    )}
                    {counts.active > 0 && (
                        <span className="rounded-full border border-warning/40 bg-warning/10 px-2 py-0.5 text-[11px] font-medium text-warning">
                            {counts.active} queued / active
                        </span>
                    )}
                    {counts.completed > 0 && (
                        <span className="rounded-full border border-success/40 bg-success/10 px-2 py-0.5 text-[11px] font-medium text-success">
                            {counts.completed} completed
                        </span>
                    )}
                    {counts.failed > 0 && (
                        <span className="rounded-full border border-error/40 bg-error/10 px-2 py-0.5 text-[11px] font-medium text-error">
                            {counts.failed} failed
                        </span>
                    )}
                </div>
                <span className="text-xs text-content-muted">
                    {open ? 'Hide setup history' : 'Inspect, group, or save to Job Cards'}
                </span>
            </button>

            {open && (
                <div className="space-y-3 border-t border-border-primary p-4">
                    <div className="flex flex-wrap items-center justify-between gap-2">
                        <input
                            type="search"
                            aria-label="Filter saved workflow setups"
                            value={search}
                            onChange={(e) => setSearch(e.target.value)}
                            placeholder="Search by job name, experiment, batch, or settings…"
                            className="w-full max-w-sm rounded-lg border border-border-primary bg-surface px-3 py-1.5 text-xs text-content-primary placeholder:text-content-muted focus:border-accent focus:outline-none"
                        />
                        <div className="flex flex-wrap items-center gap-1.5 text-xs">
                            {([
                                ['all', `All (${counts.total})`],
                                ['open', `Drafts (${counts.open})`],
                                ['active', `Queued/Active (${counts.active})`],
                                ['completed', `Completed (${counts.completed})`],
                                ['failed', `Failed (${counts.failed})`],
                            ] as const).map(([fid, label]) => (
                                <button
                                    key={fid}
                                    type="button"
                                    onClick={() => setStatusFilter(fid)}
                                    className={`rounded-md border px-2 py-1 font-medium transition ${
                                        statusFilter === fid
                                            ? 'border-accent bg-accent/15 text-accent'
                                            : 'border-border-primary bg-surface text-content-muted hover:text-content-primary'
                                    }`}
                                >
                                    {label}
                                </button>
                            ))}
                            <button
                                type="button"
                                onClick={() => setGroupMode((m) => (m === 'group' ? 'flat' : 'group'))}
                                className="inline-flex items-center gap-1 rounded-md border border-border-primary bg-surface px-2 py-1 font-medium text-content-primary hover:bg-surface-tertiary"
                            >
                                {groupMode === 'group' ? <FolderKanban className="h-3.5 w-3.5 text-accent" /> : <Layers className="h-3.5 w-3.5 text-accent" />}
                                {groupMode === 'group' ? 'Grouped' : 'Flat'}
                            </button>
                        </div>
                    </div>

                    {saveNotice && (
                        <p role="status" className="rounded-lg border border-success/40 bg-success/10 px-3 py-2 text-xs text-success">
                            {saveNotice}
                        </p>
                    )}
                    {saveError && (
                        <p role="alert" className="rounded-lg border border-error/40 bg-error/10 px-3 py-2 text-xs text-error">
                            {saveError}
                        </p>
                    )}

                    {filtered.length === 0 ? (
                        <p className="rounded-lg border border-dashed border-border-primary bg-surface p-4 text-center text-xs text-content-muted">
                            No saved workflow setups match this filter.
                        </p>
                    ) : (
                        <div className="space-y-2.5">
                            {grouped.map((group) => {
                                const isCollapsed = Boolean(collapsedGroups[group.key]);
                                const limit = visibleLimitByGroup[group.key] ?? 20;
                                const slice = group.items.slice(0, limit);
                                const activeInGroup = group.items.filter((i) => normalizedJobState(i) === 'active').length;
                                const doneInGroup = group.items.filter((i) => normalizedJobState(i) === 'completed').length;

                                return (
                                    <div key={group.key} className="overflow-hidden rounded-lg border border-border-primary bg-surface">
                                        {groupMode === 'group' && (
                                            <button
                                                type="button"
                                                onClick={() => toggleGroup(group.key)}
                                                className="flex w-full flex-wrap items-center justify-between gap-2 bg-surface-tertiary/50 px-3 py-2 text-left text-xs hover:bg-surface-tertiary"
                                            >
                                                <span className="flex min-w-0 items-center gap-1.5 font-semibold text-content-primary">
                                                    {isCollapsed ? <ChevronRight className="h-3.5 w-3.5 shrink-0 text-content-muted" /> : <ChevronDown className="h-3.5 w-3.5 shrink-0 text-content-muted" />}
                                                    <span className="truncate">{group.title}</span>
                                                </span>
                                                <span className="flex shrink-0 items-center gap-1.5 font-mono text-[11px] text-content-muted">
                                                    <span>{group.items.length} setups</span>
                                                    {activeInGroup > 0 && <span className="text-warning">· {activeInGroup} queued/active</span>}
                                                    {doneInGroup > 0 && <span className="text-success">· {doneInGroup} done</span>}
                                                </span>
                                            </button>
                                        )}

                                        {!isCollapsed && (
                                            <div className="divide-y divide-border-primary">
                                                {slice.map((item) => {
                                                    const pill = statusPillMeta(item);
                                                    const isInspected = inspectedId === item.id;
                                                    return (
                                                        <div key={item.id} className="px-3 py-2.5 text-xs">
                                                            <div className="flex flex-wrap items-start justify-between gap-2">
                                                                <div className="min-w-0 flex-1 space-y-1">
                                                                    <div className="flex flex-wrap items-center gap-1.5">
                                                                        <span className="truncate font-semibold text-content-primary" title={item.label}>
                                                                            {item.label}
                                                                        </span>
                                                                        <span className={`rounded-full border px-2 py-0.5 text-[10px] font-semibold ${pill.className}`}>
                                                                            {pill.label}
                                                                        </span>
                                                                        {item.workflow_label && (
                                                                            <span className="rounded border border-border-primary bg-surface-secondary px-1.5 py-0.5 text-[10px] text-content-muted">
                                                                                {item.workflow_label}
                                                                            </span>
                                                                        )}
                                                                        {(item.submitted_at || item.updated_at) && (
                                                                            <span className="text-[11px] text-content-muted">
                                                                                {formatShortDate(item.submitted_at ?? item.updated_at)}
                                                                            </span>
                                                                        )}
                                                                    </div>
                                                                    {item.settings_summary && item.settings_summary.length > 0 && (
                                                                        <div className="flex flex-wrap gap-1.5 text-[11px] text-content-muted">
                                                                            {item.settings_summary.slice(0, 4).map((field) => (
                                                                                <span key={field.key} className="rounded bg-surface-secondary px-1.5 py-0.5">
                                                                                    <strong className="font-medium text-content-secondary">{field.label}:</strong> {field.value}
                                                                                </span>
                                                                            ))}
                                                                        </div>
                                                                    )}
                                                                </div>

                                                                <div className="flex shrink-0 flex-wrap items-center gap-1.5">
                                                                    {item.job_open_href && (
                                                                        <Link
                                                                            to={item.job_open_href}
                                                                            className="inline-flex items-center gap-1 rounded border border-accent/50 bg-accent/10 px-2 py-1 font-semibold text-accent hover:bg-accent/20"
                                                                        >
                                                                            {item.job_status === 'completed' ? 'Results' : 'Job'}
                                                                            <ExternalLink className="h-3 w-3" />
                                                                        </Link>
                                                                    )}
                                                                    {item.job_id && (
                                                                        <button
                                                                            type="button"
                                                                            disabled={saveCardMutation.isPending}
                                                                            onClick={() => saveCardMutation.mutate(item)}
                                                                            className="inline-flex items-center gap-1 rounded border border-border-primary bg-surface-secondary px-2 py-1 font-medium text-content-primary hover:bg-surface-tertiary disabled:opacity-50"
                                                                            title="Clone this job configuration into a staged Project Job Card"
                                                                        >
                                                                            <PlusCircle className="h-3 w-3 text-accent" /> Save as Card
                                                                        </button>
                                                                    )}
                                                                    <button
                                                                        type="button"
                                                                        onClick={() => {
                                                                            setShowRawJson(false);
                                                                            setInspectedId(isInspected ? null : item.id);
                                                                        }}
                                                                        className="inline-flex items-center gap-1 rounded border border-border-primary bg-surface-secondary px-2 py-1 font-medium text-content-muted hover:text-content-primary"
                                                                    >
                                                                        <FileCode2 className="h-3 w-3" /> {isInspected ? 'Close' : 'Inspect'}
                                                                    </button>
                                                                </div>
                                                            </div>

                                                            {isInspected && (
                                                                <div className="mt-2 space-y-2 rounded-lg border border-border-primary bg-surface-secondary p-3">
                                                                    {inspectedQuery.isLoading && <p className="text-content-muted">Loading setup details…</p>}
                                                                    {inspectedQuery.error && <p role="alert" className="text-error">{projectManagerErrorMessage(inspectedQuery.error)}</p>}
                                                                    {inspectedQuery.data && (
                                                                        <>
                                                                            <div className="flex flex-wrap items-center justify-between gap-2">
                                                                                <div className="font-semibold text-content-primary">
                                                                                    {inspectedQuery.data.workflow_label} · {inspectedQuery.data.experiment_label}
                                                                                </div>
                                                                                <div className="flex items-center gap-2">
                                                                                    {inspectedQuery.data.state === 'open' && (
                                                                                        <Link className="font-semibold text-accent hover:underline" to={nativeDestination(inspectedQuery.data)}>
                                                                                            Resume saved setup →
                                                                                        </Link>
                                                                                    )}
                                                                                    <button
                                                                                        type="button"
                                                                                        onClick={() => setShowRawJson((v) => !v)}
                                                                                        className="rounded border border-border-primary bg-surface px-2 py-0.5 text-[11px] text-content-muted hover:text-content-primary"
                                                                                    >
                                                                                        {showRawJson ? 'Hide raw JSON' : 'Show raw JSON'}
                                                                                    </button>
                                                                                </div>
                                                                            </div>
                                                                            <div className="grid grid-cols-1 gap-1.5 text-[11px] sm:grid-cols-2">
                                                                                <div><span className="text-content-muted">Setup ID:</span> <code className="font-mono text-content-primary">{inspectedQuery.data.setup_context_id}</code></div>
                                                                                {item.job_id && <div><span className="text-content-muted">Linked Job:</span> <code className="font-mono text-content-primary">{item.job_id}</code></div>}
                                                                                {item.batch_name && <div className="sm:col-span-2"><span className="text-content-muted">Batch:</span> <span className="text-content-primary">{item.batch_name}</span></div>}
                                                                            </div>
                                                                            {showRawJson && (
                                                                                <pre className="max-h-64 overflow-auto whitespace-pre-wrap rounded border border-border-primary bg-surface p-2 font-mono text-[11px] text-content-secondary">
                                                                                    {JSON.stringify(sanitizeDisplayValue(inspectedQuery.data.draft), null, 2)}
                                                                                </pre>
                                                                            )}
                                                                        </>
                                                                    )}
                                                                </div>
                                                            )}
                                                        </div>
                                                    );
                                                })}
                                                {group.items.length > limit && (
                                                    <div className="px-3 py-2 text-center">
                                                        <button
                                                            type="button"
                                                            onClick={() => showMore(group.key)}
                                                            className="text-xs font-semibold text-accent hover:underline"
                                                        >
                                                            Show more ({group.items.length - limit} remaining in this group)
                                                        </button>
                                                    </div>
                                                )}
                                            </div>
                                        )}
                                    </div>
                                );
                            })}
                        </div>
                    )}
                </div>
            )}
        </section>
    );
}
