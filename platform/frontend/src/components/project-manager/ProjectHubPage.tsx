import { useMemo, useState, type FormEvent, type ReactNode } from 'react';
import { Link, useNavigate } from 'react-router-dom';
import { useInfiniteQuery, useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import {
    detachProjectItem,
    getProject,
    getProjectHub,
    projectManagerErrorMessage,
    updateProjectRunLabel,
    type ProjectHubItem,
    type ProjectStatus,
} from '../../lib/projectManager';
import { removeMolecularProjectMember } from '../../lib/molecularProjectMembership';
import { ProjectSavedRecords } from './ProjectSavedRecords';
import { ProjectJobCardsSection } from './ProjectJobCardsSection';
import { ProjectAttachmentDialog } from './ProjectAttachmentDialog';
import { ProjectFormDialog, ProjectLifecycleDialog } from './ProjectFormDialog';
import { SUBJECT_LIBRARY_HIDDEN } from '../layout/navConfig';

function formatShortDate(value: string | null | undefined): string {
    if (!value) return '—';
    const parsed = new Date(value);
    if (Number.isNaN(parsed.getTime())) return value.slice(0, 10);
    return parsed.toLocaleDateString(undefined, { year: 'numeric', month: 'short', day: 'numeric' });
}

function matchesQuery(item: ProjectHubItem, query: string): boolean {
    if (!query) return true;
    const needle = query.toLowerCase();
    return (
        item.title.toLowerCase().includes(needle)
        || (item.caption ?? '').toLowerCase().includes(needle)
        || item.subtitle.toLowerCase().includes(needle)
        || (item.status ?? '').toLowerCase().includes(needle)
        || item.badges.some((badge) => badge.toLowerCase().includes(needle))
    );
}

interface CollapsibleSectionProps {
    id: string;
    title: string;
    count: number;
    open: boolean;
    onToggle: () => void;
    action?: ReactNode;
    children: ReactNode;
}

function CollapsibleSection({
    id,
    title,
    count,
    open,
    onToggle,
    action,
    children,
}: CollapsibleSectionProps) {
    return (
        <section aria-labelledby={`${id}-heading`} className="overflow-hidden rounded-xl border border-slate-700 bg-slate-900/90">
            <div className="flex items-center justify-between gap-2 bg-slate-800/70 transition-colors hover:bg-slate-800">
                <button
                    id={`${id}-heading`}
                    type="button"
                    aria-expanded={open}
                    onClick={onToggle}
                    className="flex min-w-0 flex-1 items-center gap-3 px-4 py-3.5 text-left focus:outline-none focus:ring-2 focus:ring-inset focus:ring-cyan-400"
                >
                    <span aria-hidden="true" className="text-xs font-bold text-slate-300">
                        {open ? '▾' : '▸'}
                    </span>
                    <span className="truncate text-sm font-semibold text-slate-100">{title}</span>
                    <span
                        className={count > 0
                            ? 'inline-flex min-w-[1.75rem] justify-center rounded-full border border-slate-500 bg-slate-700 px-2 py-0.5 text-xs font-semibold text-slate-100'
                            : 'inline-flex min-w-[1.75rem] justify-center rounded-full border border-slate-600 bg-slate-900 px-2 py-0.5 text-xs font-semibold text-slate-300'}
                    >
                        {count}
                    </span>
                </button>
                {action && <div className="shrink-0 pr-3">{action}</div>}
            </div>
            {open && <div className="border-t border-slate-700">{children}</div>}
        </section>
    );
}

interface HubItemRowProps {
    item: ProjectHubItem;
    kindLabel?: string;
    detachingId: string | null;
    onDetach?: (item: ProjectHubItem) => void;
    onSaveLabel?: (item: ProjectHubItem, title: string, caption: string) => Promise<void>;
    selectable?: boolean;
    selected?: boolean;
    onToggleSelect?: (id: string) => void;
}

function HubItemRow({
    item,
    kindLabel,
    detachingId,
    onDetach,
    onSaveLabel,
    selectable = false,
    selected = false,
    onToggleSelect,
}: HubItemRowProps) {
    const isDetaching = detachingId === item.id;
    const [editing, setEditing] = useState(false);
    const [draftTitle, setDraftTitle] = useState(item.title);
    const [draftCaption, setDraftCaption] = useState(item.caption ?? '');
    const [savingLabel, setSavingLabel] = useState(false);
    const [labelError, setLabelError] = useState<string | null>(null);

    const openEditor = () => {
        setDraftTitle(item.title);
        setDraftCaption(item.caption ?? '');
        setLabelError(null);
        setEditing(true);
    };

    const submitLabel = async (e: FormEvent) => {
        e.preventDefault();
        if (!onSaveLabel) return;
        setSavingLabel(true);
        setLabelError(null);
        try {
            await onSaveLabel(item, draftTitle, draftCaption);
            setEditing(false);
        } catch (err) {
            setLabelError(projectManagerErrorMessage(err));
        } finally {
            setSavingLabel(false);
        }
    };

    return (
        <div className="border-b border-slate-800 px-4 py-3 last:border-b-0 hover:bg-slate-800/40">
        <div className="flex flex-wrap items-center justify-between gap-3">
            <div className="flex min-w-0 flex-1 items-start gap-2.5">
                {selectable && onToggleSelect && (
                    <input
                        type="checkbox"
                        aria-label={`Select ${item.title} for analytics`}
                        checked={selected}
                        onChange={() => onToggleSelect(item.id)}
                        className="mt-1 h-4 w-4 rounded border-slate-500 accent-cyan-400"
                    />
                )}
                <div className="min-w-0 flex-1">
                    <div className="flex flex-wrap items-center gap-2">
                        <span className="font-medium text-slate-100">{item.title}</span>
                        {kindLabel && (
                            <span className="rounded border border-slate-600 bg-slate-800 px-2 py-0.5 text-xs font-medium text-slate-200">
                                {kindLabel}
                            </span>
                        )}
                        {item.badges.map((badge, index) => (
                            <span
                                key={`${badge}-${index}`}
                                className="rounded border border-slate-600 bg-slate-800 px-2 py-0.5 text-xs font-medium text-slate-200"
                            >
                                {badge}
                            </span>
                        ))}
                        {item.status && (
                            <span className="rounded border border-slate-600 bg-slate-900 px-2 py-0.5 text-xs font-medium text-slate-200">
                                {item.status}
                            </span>
                        )}
                    </div>
                    {item.subtitle && (
                        <p className="mt-1 text-xs text-slate-300">{item.subtitle}</p>
                    )}
                    {item.caption && (
                        <p className="mt-1 text-xs text-slate-400">{item.caption}</p>
                    )}
                </div>
            </div>
            <div className="flex shrink-0 items-center gap-2">
                <span className="text-xs text-slate-300">{formatShortDate(item.updated_at)}</span>
                {onSaveLabel && (
                    <button
                        type="button"
                        onClick={openEditor}
                        className="rounded-lg border border-slate-600 bg-slate-900 px-2.5 py-1 text-xs font-semibold text-slate-200 hover:bg-slate-800"
                    >
                        Rename
                    </button>
                )}
                {item.analytics_href && (
                    <Link
                        to={item.analytics_href}
                        className="rounded-lg border border-slate-600 bg-slate-900 px-3 py-1 text-xs font-semibold text-slate-200 hover:bg-slate-800"
                    >
                        Reopen in Analytics
                    </Link>
                )}
                {item.unavailable || !item.open_href ? (
                    <span
                        title={item.unavailable_reason || undefined}
                        className="rounded-lg border border-amber-500/50 bg-amber-950/40 px-3 py-1 text-xs font-semibold text-amber-200"
                    >
                        Unavailable
                    </span>
                ) : (
                    <Link
                        to={item.open_href}
                        className="rounded-lg border border-cyan-500/60 bg-cyan-950/60 px-3 py-1 text-xs font-semibold text-cyan-200 hover:bg-cyan-900/70"
                    >
                        Open
                    </Link>
                )}
                {item.detach && onDetach && (
                    <button
                        type="button"
                        disabled={isDetaching}
                        onClick={() => onDetach(item)}
                        className="rounded-lg border border-slate-600 px-3 py-1 text-xs font-semibold text-slate-200 hover:border-red-400 hover:text-red-200 disabled:opacity-50"
                    >
                        {isDetaching ? 'Removing…' : 'Remove'}
                    </button>
                )}
            </div>
        </div>
        {editing && onSaveLabel && (
            <form onSubmit={(e) => void submitLabel(e)} className="mt-2.5 grid gap-2 rounded-lg border border-slate-700 bg-slate-950/70 p-3 sm:grid-cols-[minmax(0,1fr)_minmax(0,1.4fr)_auto]">
                <input
                    type="text"
                    aria-label="Run name"
                    value={draftTitle}
                    onChange={(e) => setDraftTitle(e.target.value)}
                    maxLength={255}
                    placeholder="Run name"
                    className="rounded border border-slate-600 bg-slate-900 px-2.5 py-1.5 text-xs text-slate-100 placeholder:text-slate-400"
                />
                <input
                    type="text"
                    aria-label="Run caption"
                    value={draftCaption}
                    onChange={(e) => setDraftCaption(e.target.value)}
                    maxLength={4000}
                    placeholder="Optional caption or figure notes"
                    className="rounded border border-slate-600 bg-slate-900 px-2.5 py-1.5 text-xs text-slate-100 placeholder:text-slate-400"
                />
                <div className="flex items-center gap-1.5">
                    <button
                        type="submit"
                        disabled={savingLabel}
                        className="rounded border border-cyan-500/60 bg-cyan-950/70 px-3 py-1.5 text-xs font-semibold text-cyan-200 hover:bg-cyan-900/70 disabled:opacity-50"
                    >
                        {savingLabel ? 'Saving…' : 'Save'}
                    </button>
                    <button
                        type="button"
                        disabled={savingLabel}
                        onClick={() => setEditing(false)}
                        className="rounded border border-slate-600 px-2.5 py-1.5 text-xs text-slate-300 hover:bg-slate-800"
                    >
                        Cancel
                    </button>
                </div>
                {labelError && <p role="alert" className="text-xs text-red-300 sm:col-span-3">{labelError}</p>}
            </form>
        )}
        </div>
    );
}

export function ProjectHubPage({ projectId }: { projectId: string }) {
    const navigate = useNavigate();
    const queryClient = useQueryClient();
    const [searchText, setSearchText] = useState('');
    const [groupBy, setGroupBy] = useState<'type' | 'experiment'>('type');
    const [openSections, setOpenSections] = useState<Record<string, boolean>>({});
    const [selectedJobIds, setSelectedJobIds] = useState<string[]>([]);
    const [editOpen, setEditOpen] = useState(false);
    const [attachOpen, setAttachOpen] = useState(false);
    const [lifecycleAction, setLifecycleAction] = useState<'archive' | 'restore' | null>(null);
    const [detachError, setDetachError] = useState<string | null>(null);
    const [detachingId, setDetachingId] = useState<string | null>(null);

    const hubQuery = useInfiniteQuery({
        queryKey: ['project-hub', projectId],
        initialPageParam: undefined as string | undefined,
        queryFn: ({ signal, pageParam }) => getProjectHub(projectId, { signal, cursor: pageParam }),
        refetchInterval: q => q.state.data?.pages.some(p=>p.sections.analytics_runs?.some(r=>['running','queued'].includes(r.status))) ? 15000 : false,
        getNextPageParam: page => page.next_cursor ?? undefined,
        select: ({ pages }) => ({ ...pages[0], sections: {
            in_silico: pages.flatMap(p => p.sections.in_silico),
            analytics_runs: pages.flatMap(p => p.sections.analytics_runs ?? []),
            molecular_sequences: pages.flatMap(p => p.sections.molecular_sequences),
            molecular_operations: pages.flatMap(p => p.sections.molecular_operations),
            ngs_ont_and_alignments: pages.flatMap(p => p.sections.ngs_ont_and_alignments),
        } }),
    });

    const projectMetaQuery = useQuery({
        queryKey: ['project-manager', 'project', projectId],
        queryFn: ({ signal }) => getProject(projectId, signal),
        enabled: editOpen || lifecycleAction !== null || attachOpen,
    });

    const detachMutation = useMutation({
        mutationFn: async (item: ProjectHubItem) => {
            if (!item.detach) throw new Error('Detach is not supported for this record.');
            setDetachError(null);
            setDetachingId(item.id);
            const experimentId = item.detach.experiment_id ?? item.experiment_id ?? hubQuery.data?.project.experiments[0]?.id ?? '';
            if (item.detach.method === 'remove_molecular_member') {
                await removeMolecularProjectMember(
                    projectId,
                    experimentId,
                    item.detach.domain_experiment_id,
                    item.detach.sequence_id ?? item.detach.target_id,
                    item.detach.expected_state_revision_id,
                );
                return;
            }
            await detachProjectItem(projectId, {
                target_id: item.detach.target_id,
                kind: item.detach.kind ?? item.kind,
                receipt_id: item.detach.receipt_id ?? null,
                domain_experiment_id: item.detach.domain_experiment_id || null,
                experiment_id: experimentId || null,
            });
        },
        onSuccess: async () => {
            await Promise.all([
                queryClient.invalidateQueries({ queryKey: ['project-hub', projectId] }),
                queryClient.invalidateQueries({ queryKey: ['projects-index'] }),
                queryClient.invalidateQueries({ queryKey: ['molbio-project-sequences', projectId] }),
            ]);
        },
        onError: (error) => {
            setDetachError(projectManagerErrorMessage(error));
        },
        onSettled: () => {
            setDetachingId(null);
        },
    });

    const toggleSection = (key: string) => {
        setOpenSections((prev) => ({ ...prev, [key]: !prev[key] }));
    };

    const hub = hubQuery.data;
    const trimmedSearch = searchText.trim();

    const filteredInSilico = useMemo(
        () => (hub?.sections.in_silico ?? []).filter((item) => matchesQuery(item, trimmedSearch)),
        [hub?.sections.in_silico, trimmedSearch],
    );
    const filteredAnalyticsRuns = useMemo(
        () => (hub?.sections.analytics_runs ?? []).filter((item) => matchesQuery(item, trimmedSearch)),
        [hub?.sections.analytics_runs, trimmedSearch],
    );
    const selectedJobSet = useMemo(() => new Set(selectedJobIds), [selectedJobIds]);
    const cohortChips = useMemo(() => {
        const groups = new Map<string, { label: string; ids: string[] }>();
        for (const item of filteredInSilico) {
            const batchLabel = item.batch_name || item.batch_id;
            if (batchLabel) {
                const key = `batch:${batchLabel}`;
                const existing = groups.get(key) ?? { label: batchLabel, ids: [] };
                existing.ids.push(item.id);
                groups.set(key, existing);
            }
            if (item.mode) {
                const key = `mode:${item.mode}`;
                const existing = groups.get(key) ?? { label: item.mode.replaceAll('_', ' '), ids: [] };
                existing.ids.push(item.id);
                groups.set(key, existing);
            }
        }
        return [...groups.values()].filter((g) => g.ids.length >= 2).slice(0, 8);
    }, [filteredInSilico]);

    const toggleJobSelected = (id: string) => {
        setSelectedJobIds((prev) => (prev.includes(id) ? prev.filter((item) => item !== id) : [...prev, id]));
    };

    const launchProjectAnalytics = (ids: readonly string[] = selectedJobIds) => {
        const base = `/projects/${encodeURIComponent(projectId)}/analytics`;
        if (ids.length > 0) {
            navigate(base, {state:{projectId,jobIds:[...ids]}});
        } else {
            navigate(base);
        }
    };
    const filteredSequences = useMemo(
        () => (hub?.sections.molecular_sequences ?? []).filter((item) => matchesQuery(item, trimmedSearch)),
        [hub?.sections.molecular_sequences, trimmedSearch],
    );
    const filteredOperations = useMemo(
        () => (hub?.sections.molecular_operations ?? []).filter((item) => matchesQuery(item, trimmedSearch)),
        [hub?.sections.molecular_operations, trimmedSearch],
    );
    const filteredNgsAlign = useMemo(
        () => (hub?.sections.ngs_ont_and_alignments ?? []).filter((item) => matchesQuery(item, trimmedSearch)),
        [hub?.sections.ngs_ont_and_alignments, trimmedSearch],
    );

    const experimentGroups = useMemo(() => {
        if (!hub) return [];
        const allItems: Array<{ item: ProjectHubItem; kindLabel: string }> = [
            ...(hub.capabilities.has_in_silico ? filteredInSilico.map((item) => ({ item, kindLabel: 'In silico' })) : []),
            ...(hub.capabilities.has_molbio ? filteredSequences.map((item) => ({ item, kindLabel: 'Sequence' })) : []),
            ...(hub.capabilities.has_molbio ? filteredOperations.map((item) => ({ item, kindLabel: 'Operation' })) : []),
            ...((hub.capabilities.has_ngs_ont || filteredNgsAlign.length > 0) ? filteredNgsAlign.map((item) => ({ item, kindLabel: 'NGS / Alignment' })) : []),
        ];
        const byExp = new Map<string, Array<{ item: ProjectHubItem; kindLabel: string }>>();
        const unassigned: Array<{ item: ProjectHubItem; kindLabel: string }> = [];
        for (const entry of allItems) {
            if (entry.item.experiment_id) {
                const list = byExp.get(entry.item.experiment_id) ?? [];
                list.push(entry);
                byExp.set(entry.item.experiment_id, list);
            } else {
                unassigned.push(entry);
            }
        }
        const groups = hub.project.experiments.map((exp) => ({
            id: exp.id,
            name: exp.name,
            status: exp.status,
            itemCount: exp.item_count,
            entries: byExp.get(exp.id) ?? [],
        }));
        if (unassigned.length > 0) {
            groups.push({
                id: '__unassigned__',
                name: 'Project-level items',
                status: '',
                itemCount: unassigned.length,
                entries: unassigned,
            });
        }
        return groups;
    }, [filteredInSilico, filteredNgsAlign, filteredOperations, filteredSequences, hub]);

    if (hubQuery.isLoading) {
        return (
            <main className="mx-auto w-full max-w-6xl px-4 py-8 sm:px-6">
                <p role="status" className="text-sm text-slate-300">Loading project…</p>
            </main>
        );
    }

    if (hubQuery.isError || !hub) {
        return (
            <main className="mx-auto w-full max-w-6xl space-y-4 px-4 py-8 sm:px-6">
                <Link to="/projects" className="inline-flex items-center text-sm font-medium text-cyan-300 hover:underline">
                    ← All Projects
                </Link>
                <p role="alert" className="rounded-xl border border-red-500/50 bg-red-950/60 px-4 py-3 text-sm text-red-200">
                    {hubQuery.error ? projectManagerErrorMessage(hubQuery.error) : 'Project not found.'}
                </p>
            </main>
        );
    }

    const { capabilities, project } = hub;
    const isArchived = project.lifecycle_state === 'archived';
    const showScopeBadge = capabilities.has_in_silico && project.project_scope === 'ngs_molbio_local';
    const showExperimentToggle = project.experiments.length > 1;
    const showLinkedLocalProjects = capabilities.has_in_silico
        && project.project_scope === 'global'
        && project.linked_local_projects.length > 0;

    return (
        <main className="mx-auto w-full max-w-6xl space-y-5 px-4 py-6 sm:px-6">
            <header className="space-y-3 border-b border-slate-800 pb-4">
                <Link to="/projects" className="inline-flex items-center text-xs font-semibold text-cyan-300 hover:underline">
                    ← All Projects
                </Link>
                <div className="flex flex-wrap items-start justify-between gap-4">
                    <div className="min-w-0 flex-1">
                        <div className="flex flex-wrap items-center gap-2.5">
                            <h1 className="text-2xl font-bold tracking-tight text-slate-100">{project.name}</h1>
                            {showScopeBadge && (
                                <span className="rounded-full border border-cyan-500/60 bg-cyan-950/60 px-2.5 py-0.5 text-xs font-semibold text-cyan-200">
                                    Local NGS/MolBio
                                </span>
                            )}
                            {isArchived && (
                                <span className="rounded-full border border-amber-500/60 bg-amber-950/60 px-2.5 py-0.5 text-xs font-semibold text-amber-200">
                                    Archived
                                </span>
                            )}
                        </div>
                        {project.description && (
                            <p className="mt-1.5 max-w-3xl text-sm text-slate-300">{project.description}</p>
                        )}
                    </div>
                    <div className="flex shrink-0 flex-wrap items-center gap-2">
                        <button
                            type="button"
                            onClick={() => setEditOpen(true)}
                            className="rounded-lg border border-slate-600 px-3 py-1.5 text-xs font-semibold text-slate-200 hover:bg-slate-800"
                        >
                            Edit
                        </button>
                        <button
                            type="button"
                            onClick={() => setAttachOpen(true)}
                            className="rounded-lg border border-cyan-500/60 bg-cyan-950/60 px-3 py-1.5 text-xs font-semibold text-cyan-200 hover:bg-cyan-900/70"
                        >
                            Attach
                        </button>
                        {capabilities.has_in_silico && !SUBJECT_LIBRARY_HIDDEN && <Link className="rounded-lg border border-accent px-3 py-1.5 text-xs font-semibold text-accent"
                            to={`/subjects?project=${encodeURIComponent(projectId)}&view=inputs`}>Proteins &amp; structures</Link>}
                        {(capabilities.has_stats || capabilities.has_in_silico) && (
                            <Link
                                to={`/projects/${encodeURIComponent(projectId)}/analytics`}
                                state={selectedJobIds.length ? {projectId,jobIds:selectedJobIds} : null}
                                className="rounded-lg border border-accent bg-accent/15 px-3 py-1.5 text-xs font-semibold text-accent hover:bg-accent/25"
                            >
                                Project Analytics{selectedJobIds.length > 0 ? ` (${selectedJobIds.length})` : ''}
                            </Link>
                        )}
                        <button
                            type="button"
                            onClick={() => setLifecycleAction(isArchived ? 'restore' : 'archive')}
                            className="rounded-lg border border-slate-600 px-3 py-1.5 text-xs font-semibold text-slate-200 hover:bg-slate-800"
                        >
                            {isArchived ? 'Restore' : 'Archive'}
                        </button>
                    </div>
                </div>
            </header>

            <div className="flex flex-wrap items-center justify-between gap-3">
                <input
                    type="search"
                    aria-label="Filter project items"
                    value={searchText}
                    onChange={(event) => setSearchText(event.target.value)}
                    placeholder="Filter items in this project…"
                    className="w-full max-w-md rounded-lg border border-slate-600 bg-slate-900 px-3.5 py-2 text-sm text-slate-100 placeholder:text-slate-400 focus:border-cyan-400 focus:outline-none"
                />
                {showExperimentToggle && (
                    <div
                        role="group"
                        aria-label="Project grouping"
                        className="inline-flex rounded-lg border border-slate-700 bg-slate-900 p-0.5 text-xs font-semibold"
                    >
                        <button
                            type="button"
                            aria-pressed={groupBy === 'type'}
                            onClick={() => setGroupBy('type')}
                            className={groupBy === 'type'
                                ? 'rounded-md bg-slate-700 px-3 py-1.5 text-slate-100'
                                : 'rounded-md px-3 py-1.5 text-slate-300 hover:text-slate-100'}
                        >
                            By type
                        </button>
                        <button
                            type="button"
                            aria-pressed={groupBy === 'experiment'}
                            onClick={() => setGroupBy('experiment')}
                            className={groupBy === 'experiment'
                                ? 'rounded-md bg-slate-700 px-3 py-1.5 text-slate-100'
                                : 'rounded-md px-3 py-1.5 text-slate-300 hover:text-slate-100'}
                        >
                            By experiment
                        </button>
                    </div>
                )}
            </div>

            {detachError && (
                <p role="alert" className="rounded-xl border border-red-500/50 bg-red-950/60 px-4 py-3 text-sm text-red-200">
                    {detachError}
                </p>
            )}

            <ProjectSavedRecords key={project.id} project={project} />
            {capabilities.has_in_silico && project.project_scope !== 'ngs_molbio_local' && (
                <ProjectJobCardsSection
                    key={`job-cards-${project.id}`}
                    projectId={project.id}
                    searchQuery={trimmedSearch}
                />
            )}
            {hubQuery.hasNextPage && (
                <button
                    type="button"
                    className="rounded-lg border border-cyan-500/40 bg-cyan-950/30 px-3 py-1.5 text-xs font-semibold text-cyan-200 hover:bg-cyan-900/40 disabled:opacity-50"
                    disabled={hubQuery.isFetchingNextPage}
                    onClick={() => void hubQuery.fetchNextPage()}
                >
                    {hubQuery.isFetchingNextPage
                        ? 'Loading more project items…'
                        : `Load more project items (${hub.sections.in_silico.length} of ${hub.counts.in_silico} in silico loaded)`}
                </button>
            )}
            {groupBy === 'type' ? (
                <div className="space-y-3">
                    {(capabilities.has_stats || filteredAnalyticsRuns.length > 0) && (
                        <CollapsibleSection
                            id="section-analytics-runs"
                            title="Saved Analytics & Stats Runs"
                            count={trimmedSearch ? filteredAnalyticsRuns.length : (hub.counts.analytics_runs ?? filteredAnalyticsRuns.length)}
                            open={Boolean(openSections['analytics_runs'])}
                            onToggle={() => toggleSection('analytics_runs')}
                            action={(
                                <Link
                                    to="/stats"
                                    className="rounded-lg border border-slate-600 bg-slate-900 px-3 py-1.5 text-xs font-semibold text-slate-200 hover:bg-slate-800"
                                >
                                    Open in Stats Toolkit
                                </Link>
                            )}
                        >
                            {filteredAnalyticsRuns.length === 0 ? (
                                <p className="px-4 py-4 text-sm text-slate-300">
                                    No saved analytics receipts yet. Launch Project Analytics to persist verified Stats Toolkit or AnalysisRun receipts.
                                </p>
                            ) : (
                                filteredAnalyticsRuns.map((item) => (
                                    <HubItemRow
                                        key={`${item.receipt_id ?? item.id}`}
                                        item={item}
                                        detachingId={detachingId}
                                        onSaveLabel={async (target, nextTitle, nextCaption) => {
                                            await updateProjectRunLabel(projectId, target.id, {
                                                entity_kind: target.kind === 'stats_toolkit_run' ? 'stats_toolkit_run' : 'analysis_run',
                                                title: nextTitle.trim() || null,
                                                caption: nextCaption.trim() || null,
                                            });
                                            await queryClient.invalidateQueries({ queryKey: ['project-hub', projectId] });
                                            await queryClient.invalidateQueries({ queryKey: ['project-hub-analytics-scope-all', projectId] });
                                        }}
                                    />
                                ))
                            )}
                        </CollapsibleSection>
                    )}

                    {capabilities.has_in_silico && (
                        <CollapsibleSection
                            id="section-in-silico"
                            title="In silico"
                            count={trimmedSearch ? filteredInSilico.length : hub.counts.in_silico}
                            open={Boolean(openSections['in_silico'])}
                            onToggle={() => toggleSection('in_silico')}
                            action={filteredInSilico.length >= 2 ? (
                                <button
                                    type="button"
                                    onClick={() => launchProjectAnalytics(selectedJobIds)}
                                    className="rounded-lg border border-cyan-500/60 bg-cyan-950/60 px-3 py-1.5 text-xs font-semibold text-cyan-200 hover:bg-cyan-900/70"
                                >
                                    {selectedJobIds.length > 0 ? `Analyze Selected (${selectedJobIds.length}) →` : 'Analyze All →'}
                                </button>
                            ) : undefined}
                        >
                            {filteredInSilico.length > 0 && (
                                <div className="flex flex-wrap items-center justify-between gap-2 border-b border-slate-800 bg-slate-950/40 px-4 py-2 text-xs">
                                    <div className="flex flex-wrap items-center gap-1.5">
                                        <button
                                            type="button"
                                            onClick={() => setSelectedJobIds(filteredInSilico.map((i) => i.id))}
                                            className="rounded-full border border-slate-600 bg-slate-800 px-2.5 py-0.5 font-semibold text-slate-200 hover:border-cyan-400"
                                        >
                                            Select loaded ({filteredInSilico.length})
                                        </button>
                                        {cohortChips.map((chip) => (
                                            <button
                                                key={chip.label}
                                                type="button"
                                                onClick={() => setSelectedJobIds(chip.ids)}
                                                className="rounded-full border border-slate-600 bg-slate-900 px-2.5 py-0.5 font-medium text-slate-200 hover:border-cyan-400"
                                            >
                                                {chip.label} ({chip.ids.length})
                                            </button>
                                        ))}
                                        {selectedJobIds.length > 0 && (
                                            <button
                                                type="button"
                                                onClick={() => setSelectedJobIds([])}
                                                className="rounded-full border border-slate-700 px-2.5 py-0.5 text-slate-300 hover:text-slate-100"
                                            >
                                                Clear
                                            </button>
                                        )}
                                    </div>
                                    <div className="flex flex-wrap items-center gap-2">
                                        {!trimmedSearch && hubQuery.hasNextPage && filteredInSilico.length < hub.counts.in_silico && (
                                            <span className="text-slate-300">
                                                Showing {filteredInSilico.length} of {hub.counts.in_silico}{' '}
                                                <button
                                                    type="button"
                                                    disabled={hubQuery.isFetchingNextPage}
                                                    onClick={() => void hubQuery.fetchNextPage()}
                                                    className="font-semibold text-cyan-300 underline hover:text-cyan-200 disabled:opacity-50"
                                                >
                                                    {hubQuery.isFetchingNextPage ? 'Loading…' : 'Load more'}
                                                </button>
                                            </span>
                                        )}
                                        {selectedJobIds.length >= 2 && (
                                            <button
                                                type="button"
                                                onClick={() => launchProjectAnalytics(selectedJobIds)}
                                                className="rounded-lg border border-cyan-500/60 bg-cyan-950/60 px-3 py-1 font-semibold text-cyan-200 hover:bg-cyan-900/70"
                                            >
                                                Analyze Selected ({selectedJobIds.length}) →
                                            </button>
                                        )}
                                    </div>
                                </div>
                            )}
                            {filteredInSilico.length === 0 ? (
                                <p className="px-4 py-4 text-sm text-slate-300">No in silico items in this project.</p>
                            ) : (
                                filteredInSilico.map((item) => (
                                    <HubItemRow
                                        key={item.id}
                                        item={item}
                                        detachingId={detachingId}
                                        selectable
                                        selected={selectedJobSet.has(item.id)}
                                        onToggleSelect={toggleJobSelected}
                                    />
                                ))
                            )}
                        </CollapsibleSection>
                    )}

                    {capabilities.has_molbio && (
                        <CollapsibleSection
                            id="section-molbio"
                            title="Molecular sequences & constructs"
                            count={trimmedSearch ? filteredSequences.length : hub.counts.molecular_sequences}
                            open={Boolean(openSections['molbio'])}
                            onToggle={() => toggleSection('molbio')}
                            action={(
                                <Link
                                    to={`/designer?project_id=${encodeURIComponent(projectId)}`}
                                    className="rounded-lg border border-cyan-500/60 bg-cyan-950/60 px-3 py-1.5 text-xs font-semibold text-cyan-200 hover:bg-cyan-900/70"
                                >
                                    Open in Molecular Toolset
                                </Link>
                            )}
                        >
                            {filteredSequences.length === 0 ? (
                                <p className="px-4 py-4 text-sm text-slate-300">No molecular sequences in this project.</p>
                            ) : (
                                filteredSequences.map((item) => (
                                    <HubItemRow
                                        key={item.id}
                                        item={item}
                                        detachingId={detachingId}
                                        onDetach={(target) => detachMutation.mutate(target)}
                                    />
                                ))
                            )}
                            <div className="border-t border-slate-800 bg-slate-950/40">
                                <button
                                    type="button"
                                    aria-expanded={Boolean(openSections['molbio_ops'])}
                                    onClick={() => toggleSection('molbio_ops')}
                                    className="flex w-full items-center gap-2.5 px-4 py-2.5 text-left text-xs font-semibold text-slate-200 hover:bg-slate-800/60"
                                >
                                    <span aria-hidden="true">{openSections['molbio_ops'] ? '▾' : '▸'}</span>
                                    <span>Operations</span>
                                    <span className="rounded-full border border-slate-600 bg-slate-800 px-2 py-0.5 text-xs text-slate-200">
                                        {trimmedSearch ? filteredOperations.length : hub.counts.molecular_operations}
                                    </span>
                                </button>
                                {openSections['molbio_ops'] && (
                                    <div className="border-t border-slate-800">
                                        {filteredOperations.length === 0 ? (
                                            <p className="px-4 py-3 text-xs text-slate-300">No molecular operations recorded.</p>
                                        ) : (
                                            filteredOperations.map((item) => (
                                                <HubItemRow key={item.id} item={item} detachingId={detachingId} />
                                            ))
                                        )}
                                    </div>
                                )}
                            </div>
                        </CollapsibleSection>
                    )}

                    {(capabilities.has_ngs_ont || filteredNgsAlign.length > 0) && (
                        <CollapsibleSection
                            id="section-ngs-align"
                            title="NGS / ONT & alignments"
                            count={trimmedSearch ? filteredNgsAlign.length : (hub.counts.ngs_ont + hub.counts.alignments)}
                            open={Boolean(openSections['ngs_align'])}
                            onToggle={() => toggleSection('ngs_align')}
                            action={(
                                <div className="flex flex-wrap items-center gap-2">
                                    {capabilities.has_ngs_ont && (
                                        <Link
                                            to={`/ngs?project_id=${encodeURIComponent(projectId)}`}
                                            data-testid="project-hub-launch-ngs"
                                            className="rounded-lg border border-cyan-500/60 bg-cyan-950/60 px-3 py-1.5 text-xs font-semibold text-cyan-200 hover:bg-cyan-900/70"
                                        >
                                            Launch Sequencing
                                        </Link>
                                    )}
                                    <Link
                                        to={`/alignments?project_id=${encodeURIComponent(projectId)}`}
                                        className="rounded-lg border border-slate-600 bg-slate-900 px-3 py-1.5 text-xs font-semibold text-slate-200 hover:bg-slate-800"
                                    >
                                        Alignment library
                                    </Link>
                                </div>
                            )}
                        >
                            {filteredNgsAlign.length === 0 ? (
                                <p className="px-4 py-4 text-sm text-slate-300">No NGS/ONT or alignment items in this project.</p>
                            ) : (
                                filteredNgsAlign.map((item) => (
                                    <HubItemRow
                                        key={`${item.kind}:${item.id}`}
                                        item={item}
                                        detachingId={detachingId}
                                        onDetach={item.detach ? (target) => detachMutation.mutate(target) : undefined}
                                    />
                                ))
                            )}
                        </CollapsibleSection>
                    )}

                    {showLinkedLocalProjects && (
                        <CollapsibleSection
                            id="section-linked-local"
                            title="Linked local NGS/MolBio projects"
                            count={project.linked_local_projects.length}
                            open={Boolean(openSections['linked_local'])}
                            onToggle={() => toggleSection('linked_local')}
                        >
                            {project.linked_local_projects.map((linked) => (
                                <div
                                    key={linked.id}
                                    className="flex flex-wrap items-center justify-between gap-3 border-b border-slate-800 px-4 py-3 last:border-b-0 hover:bg-slate-800/40"
                                >
                                    <div className="min-w-0 flex-1">
                                        <Link
                                            to={`/projects/${encodeURIComponent(linked.id)}`}
                                            className="font-medium text-slate-100 hover:text-cyan-300"
                                        >
                                            {linked.name}
                                        </Link>
                                        {linked.description && (
                                            <p className="mt-0.5 text-xs text-slate-300">{linked.description}</p>
                                        )}
                                    </div>
                                    <div className="flex items-center gap-3 text-xs text-slate-300">
                                        <span>{linked.counts?.molecular_sequences ?? 0} sequences</span>
                                        <span>{linked.counts?.ngs_ont_and_alignments ?? 0} NGS/alignments</span>
                                        <Link
                                            to={`/projects/${encodeURIComponent(linked.id)}`}
                                            className="rounded-lg border border-cyan-500/60 bg-cyan-950/60 px-3 py-1 text-xs font-semibold text-cyan-200 hover:bg-cyan-900/70"
                                        >
                                            Open
                                        </Link>
                                    </div>
                                </div>
                            ))}
                        </CollapsibleSection>
                    )}
                </div>
            ) : (
                <div className="space-y-3" aria-label="Experiments">
                    {experimentGroups.map((group) => (
                        <CollapsibleSection
                            key={group.id}
                            id={`section-exp-${group.id}`}
                            title={group.status ? `${group.name} (${group.status})` : group.name}
                            count={trimmedSearch ? group.entries.length : (group.itemCount ?? group.entries.length)}
                            open={Boolean(openSections[`exp:${group.id}`])}
                            onToggle={() => toggleSection(`exp:${group.id}`)}
                        >
                            {group.entries.length === 0 ? (
                                !trimmedSearch && (group.itemCount ?? 0) > 0 && hubQuery.hasNextPage ? (
                                    <p className="px-4 py-4 text-sm text-slate-300">
                                        {group.itemCount} items in later pages.{' '}
                                        <button
                                            type="button"
                                            disabled={hubQuery.isFetchingNextPage}
                                            onClick={() => void hubQuery.fetchNextPage()}
                                            className="font-semibold text-cyan-300 underline hover:text-cyan-200 disabled:opacity-50"
                                        >
                                            {hubQuery.isFetchingNextPage ? 'Loading…' : 'Load more project items'}
                                        </button>
                                    </p>
                                ) : (
                                    <p className="px-4 py-4 text-sm text-slate-300">No items in this experiment.</p>
                                )
                            ) : (
                                group.entries.map(({ item, kindLabel }) => (
                                    <HubItemRow
                                        key={`${kindLabel}:${item.id}`}
                                        item={item}
                                        kindLabel={kindLabel}
                                        detachingId={detachingId}
                                        selectable={kindLabel === 'In silico'}
                                        selected={selectedJobSet.has(item.id)}
                                        onToggleSelect={kindLabel === 'In silico' ? toggleJobSelected : undefined}
                                        onDetach={item.detach ? (target) => detachMutation.mutate(target) : undefined}
                                    />
                                ))
                            )}
                        </CollapsibleSection>
                    ))}
                </div>
            )}

            <ProjectFormDialog
                open={editOpen}
                mode="edit"
                project={{
                    id: project.id,
                    name: project.name,
                    description: project.description,
                    status: (projectMetaQuery.data?.status as ProjectStatus | undefined) ?? 'active',
                    head_generation: projectMetaQuery.data?.head_generation ?? 0,
                }}
                onClose={() => setEditOpen(false)}
                onSaved={() => setEditOpen(false)}
            />

            <ProjectLifecycleDialog
                open={lifecycleAction !== null}
                action={lifecycleAction ?? 'archive'}
                project={projectMetaQuery.data ? {
                    id: project.id,
                    name: project.name,
                    head_generation: projectMetaQuery.data.head_generation,
                } : null}
                onClose={() => setLifecycleAction(null)}
                onCompleted={() => setLifecycleAction(null)}
            />

            <ProjectAttachmentDialog
                open={attachOpen}
                projectId={project.id}
                projectName={project.name}
                onClose={() => setAttachOpen(false)}
                onAttached={() => {
                    setAttachOpen(false);
                    void queryClient.invalidateQueries({ queryKey: ['project-hub', projectId] });
                }}
            />
        </main>
    );
}
