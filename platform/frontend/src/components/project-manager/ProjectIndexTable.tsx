import { useDeferredValue, useMemo, useState } from 'react';
import { Link, useNavigate } from 'react-router-dom';
import { useInfiniteQuery, useQuery } from '@tanstack/react-query';
import {
    projectManagerErrorMessage,
    searchProjects,
    type ProjectListItem,
    type ProjectStatus,
} from '../../lib/projectManager';
import { ProjectFormDialog, ProjectLifecycleDialog } from './ProjectFormDialog';
import { ProjectIndexPreview } from './ProjectIndexPreview';

type DomainFilter = 'all' | 'in_silico' | 'sequences' | 'operations' | 'ngs';
type SortOrder = 'updated' | 'name' | 'records';

function formatShortDate(value: string | null | undefined): string {
    if (!value) return '—';
    const parsed = new Date(value);
    if (Number.isNaN(parsed.getTime())) return value.slice(0, 10);
    return parsed.toLocaleDateString(undefined, { year: 'numeric', month: 'short', day: 'numeric' });
}

function cleanPreviewDescription(value: string | null | undefined): string {
    if (!value) return '';
    return value.replace(/\[([^\]]+)\]\([^)]+\)/g, '$1').replace(/\s+/g, ' ').trim();
}

function projectCounts(project: ProjectListItem) {
    return project.counts ?? {
        in_silico: 0,
        molecular_sequences: 0,
        molecular_operations: 0,
        ngs_ont_and_alignments: 0,
    };
}

function totalProjectRecords(project: ProjectListItem, hasInSilico: boolean): number {
    const counts = projectCounts(project);
    return (hasInSilico ? counts.in_silico : 0)
        + counts.molecular_sequences
        + counts.molecular_operations
        + counts.ngs_ont_and_alignments;
}

const COUNT_TONES = {
    in_silico: 'border-[var(--accent-primary)]/35 bg-[var(--accent-primary)]/15 text-[#9fc0ff]',
    sequences: 'border-[var(--success)]/35 bg-[var(--success)]/15 text-[#6ee7b7]',
    operations: 'border-[var(--warning)]/35 bg-[var(--warning)]/15 text-[#fcd34d]',
    ngs: 'border-[var(--accent-secondary)]/35 bg-[var(--accent-secondary)]/15 text-[#d0b8ff]',
} as const;

function CountCell({ value, tone }: { value: number; tone: keyof typeof COUNT_TONES }) {
    if (value <= 0) {
        return <span className="text-xs tabular-nums text-[var(--text-muted)]/40">—</span>;
    }
    return (
        <span
            className={`inline-flex min-w-[2.1rem] justify-center whitespace-nowrap rounded-md border px-2 py-0.5 text-xs font-bold tabular-nums ${COUNT_TONES[tone]}`}
        >
            {value}
        </span>
    );
}

export function ProjectIndexTable() {
    const navigate = useNavigate();
    const [queryText, setQueryText] = useState('');
    const deferredQuery = useDeferredValue(queryText);
    const [archiveFilter, setArchiveFilter] = useState<'active' | 'archived'>('active');
    const [domainFilter, setDomainFilter] = useState<DomainFilter>('all');
    const [sortOrder, setSortOrder] = useState<SortOrder>('updated');
    const [previewOpen, setPreviewOpen] = useState(true);
    const [selectedProjectId, setSelectedProjectId] = useState<string | null>(null);
    const [createOpen, setCreateOpen] = useState(false);
    const [editTarget, setEditTarget] = useState<ProjectListItem | null>(null);
    const [lifecycleTarget, setLifecycleTarget] = useState<{
        action: 'archive' | 'restore';
        project: { id: string; name: string; head_generation: number };
    } | null>(null);

    const projectsQuery = useInfiniteQuery({
        initialPageParam: undefined as string | undefined,
        queryKey: ['projects-index', deferredQuery, archiveFilter],
        queryFn: ({ signal, pageParam }) => searchProjects({
            cursor: pageParam,
            query: deferredQuery,
            archive: archiveFilter,
            projectScope: 'all',
            limit: 100,
            signal,
        }),
        getNextPageParam: page => page.next_cursor ?? undefined,
    });

    const alternateArchive: 'active' | 'archived' = archiveFilter === 'active' ? 'archived' : 'active';
    const alternateCountQuery = useQuery({
        queryKey: ['projects-index-count', deferredQuery, alternateArchive],
        queryFn: ({ signal }) => searchProjects({
            query: deferredQuery,
            archive: alternateArchive,
            projectScope: 'all',
            limit: 100,
            signal,
        }),
        staleTime: 30_000,
    });

    const capabilities = projectsQuery.data?.pages[0]?.capabilities ?? {
        has_in_silico: true,
        has_molbio: true,
        has_ngs_ont: true,
        has_stats: false,
    };
    const hasInSilico = capabilities.has_in_silico;

    const scopeProjects = useMemo(() => {
        const items = projectsQuery.data?.pages.flatMap(page => page.items) ?? [];
        if (hasInSilico) {
            return items;
        }
        // Standalone NGS/MolBio lists local projects directly.
        return items.filter((item) => item.project_scope === 'ngs_molbio_local');
    }, [hasInSilico, projectsQuery.data]);

    const alternateCount = useMemo(() => {
        const items = alternateCountQuery.data?.items;
        if (!items) return null;
        const filtered = hasInSilico ? items : items.filter(item => item.project_scope === 'ngs_molbio_local');
        return alternateCountQuery.data?.next_cursor ? `${filtered.length}+` : String(filtered.length);
    }, [alternateCountQuery.data, hasInSilico]);

    const currentCountLabel = projectsQuery.isLoading
        ? null
        : projectsQuery.hasNextPage
            ? `${scopeProjects.length}+`
            : String(scopeProjects.length);

    const domainCounts = useMemo(() => ({
        all: scopeProjects.length,
        in_silico: scopeProjects.filter(item => projectCounts(item).in_silico > 0).length,
        sequences: scopeProjects.filter(item => projectCounts(item).molecular_sequences > 0).length,
        operations: scopeProjects.filter(item => projectCounts(item).molecular_operations > 0).length,
        ngs: scopeProjects.filter(item => projectCounts(item).ngs_ont_and_alignments > 0).length,
    }), [scopeProjects]);

    const visibleProjects = useMemo(() => {
        const filtered = scopeProjects.filter(item => {
            const counts = projectCounts(item);
            if (domainFilter === 'in_silico') return counts.in_silico > 0;
            if (domainFilter === 'sequences') return counts.molecular_sequences > 0;
            if (domainFilter === 'operations') return counts.molecular_operations > 0;
            if (domainFilter === 'ngs') return counts.ngs_ont_and_alignments > 0;
            return true;
        });
        if (sortOrder === 'updated') return filtered;
        return [...filtered].sort((left, right) => {
            if (sortOrder === 'name') {
                return left.name.localeCompare(right.name, undefined, { sensitivity: 'base' });
            }
            const delta = totalProjectRecords(right, hasInSilico) - totalProjectRecords(left, hasInSilico);
            if (delta !== 0) return delta;
            return left.name.localeCompare(right.name, undefined, { sensitivity: 'base' });
        });
    }, [domainFilter, hasInSilico, scopeProjects, sortOrder]);

    const selectedProject = useMemo(() => {
        if (visibleProjects.length === 0) return null;
        if (selectedProjectId) {
            const exact = visibleProjects.find(item => item.id === selectedProjectId);
            if (exact) return exact;
        }
        return visibleProjects.find(item => totalProjectRecords(item, hasInSilico) > 0) ?? visibleProjects[0];
    }, [hasInSilico, selectedProjectId, visibleProjects]);

    const defaultCreateScope: 'global' | 'ngs_molbio_local' = hasInSilico ? 'global' : 'ngs_molbio_local';

    const filterOptions: Array<{ id: DomainFilter; label: string; count: number }> = [
        { id: 'all', label: 'All', count: domainCounts.all },
        ...(hasInSilico ? [{ id: 'in_silico' as const, label: 'In Silico', count: domainCounts.in_silico }] : []),
        { id: 'sequences', label: 'Sequences', count: domainCounts.sequences },
        { id: 'operations', label: 'Operations', count: domainCounts.operations },
        { id: 'ngs', label: 'NGS / Align', count: domainCounts.ngs },
    ];

    const activeBadge = archiveFilter === 'active' ? currentCountLabel : alternateCount;
    const archivedBadge = archiveFilter === 'archived' ? currentCountLabel : alternateCount;

    return (
        <main className="mx-auto w-full max-w-[2240px] space-y-4 px-4 py-5 sm:px-6">
            <header className="flex flex-wrap items-center justify-between gap-3">
                <div className="min-w-0">
                    <h1 className="text-2xl font-bold tracking-tight text-[var(--text-primary)]">Projects</h1>
                    <p className="mt-0.5 text-sm text-[var(--text-secondary)]">
                        Reference hub across your saved work. Opening a project reads stored records without recomputing.
                    </p>
                </div>
                <div className="flex flex-wrap items-center gap-2.5">
                    <div
                        className="inline-flex items-center gap-0.5 rounded-lg border border-[var(--border-primary)] bg-[var(--bg-primary)]/75 p-0.5 text-xs font-semibold"
                        role="group"
                        aria-label="Project lifecycle filter"
                    >
                        <button
                            type="button"
                            aria-pressed={archiveFilter === 'active'}
                            onClick={() => setArchiveFilter('active')}
                            className={`inline-flex items-center gap-1.5 whitespace-nowrap rounded-md px-3 py-1.5 transition-colors ${archiveFilter === 'active'
                                ? 'bg-[var(--bg-tertiary)] text-[var(--text-primary)] ring-1 ring-inset ring-[var(--border-secondary)]'
                                : 'text-[var(--text-secondary)] hover:text-[var(--text-primary)]'}`}
                        >
                            <span>Active</span>
                            {activeBadge !== null && (
                                <span className="rounded-full bg-[var(--accent-primary)]/18 px-1.5 py-0.5 text-[11px] tabular-nums text-[var(--text-primary)]">
                                    {activeBadge}
                                </span>
                            )}
                        </button>
                        <button
                            type="button"
                            aria-pressed={archiveFilter === 'archived'}
                            onClick={() => setArchiveFilter('archived')}
                            className={`inline-flex items-center gap-1.5 whitespace-nowrap rounded-md px-3 py-1.5 transition-colors ${archiveFilter === 'archived'
                                ? 'bg-[var(--bg-tertiary)] text-[var(--text-primary)] ring-1 ring-inset ring-[var(--border-secondary)]'
                                : 'text-[var(--text-secondary)] hover:text-[var(--text-primary)]'}`}
                        >
                            <span>Archived</span>
                            {archivedBadge !== null && (
                                <span className="rounded-full bg-slate-400/15 px-1.5 py-0.5 text-[11px] tabular-nums text-[var(--text-secondary)]">
                                    {archivedBadge}
                                </span>
                            )}
                        </button>
                    </div>
                    <button
                        type="button"
                        onClick={() => setCreateOpen(true)}
                        className="whitespace-nowrap rounded-lg border border-[var(--accent-primary)]/50 bg-blue-600 px-4 py-2 text-sm font-semibold text-white transition-colors hover:bg-blue-500 focus:outline-none focus:ring-2 focus:ring-[var(--accent-primary)]"
                    >
                        + New Project
                    </button>
                </div>
            </header>

            <div className="flex flex-wrap items-center justify-between gap-3 rounded-xl border border-[var(--border-primary)] bg-[var(--bg-secondary)]/90 px-3.5 py-2.5">
                <div className="flex min-w-0 flex-1 flex-wrap items-center gap-2.5">
                    <input
                        type="search"
                        aria-label="Search projects"
                        value={queryText}
                        onChange={(event) => setQueryText(event.target.value)}
                        placeholder="Search projects by name or description…"
                        className="w-full min-w-[220px] max-w-md flex-1 rounded-lg border border-[var(--border-secondary)] bg-[var(--bg-primary)] px-3.5 py-1.5 text-sm text-[var(--text-primary)] placeholder:text-[var(--text-muted)] focus:border-[var(--accent-primary)] focus:outline-none"
                    />
                    <div className="flex flex-wrap items-center gap-1.5" role="group" aria-label="Filter projects by data type">
                        {filterOptions.map(option => {
                            const active = domainFilter === option.id;
                            return (
                                <button
                                    key={option.id}
                                    type="button"
                                    aria-pressed={active}
                                    onClick={() => setDomainFilter(option.id)}
                                    className={`inline-flex items-center gap-1.5 whitespace-nowrap rounded-lg border px-2.5 py-1 text-xs font-medium transition-colors ${active
                                        ? 'border-[var(--accent-primary)]/55 bg-[var(--accent-primary)]/15 font-semibold text-[var(--text-primary)]'
                                        : 'border-[var(--border-primary)] bg-[var(--bg-primary)]/55 text-[var(--text-secondary)] hover:border-[var(--border-secondary)] hover:text-[var(--text-primary)]'}`}
                                >
                                    <span>{option.label}</span>
                                    <span className={`text-[11px] tabular-nums ${active ? 'text-[#b8cbff]' : 'text-[var(--text-muted)]'}`}>
                                        {option.count}
                                    </span>
                                </button>
                            );
                        })}
                    </div>
                </div>
                <div className="flex shrink-0 items-center gap-2">
                    <select
                        aria-label="Sort projects"
                        value={sortOrder}
                        onChange={(event) => setSortOrder(event.target.value as SortOrder)}
                        className="rounded-lg border border-[var(--border-primary)] bg-[var(--bg-primary)] px-2.5 py-1.5 text-xs font-medium text-[var(--text-primary)] focus:border-[var(--accent-primary)] focus:outline-none"
                    >
                        <option value="updated">Sort: Recently updated</option>
                        <option value="name">Sort: Name (A–Z)</option>
                        <option value="records">Sort: Most records</option>
                    </select>
                    <button
                        type="button"
                        onClick={() => setPreviewOpen(open => !open)}
                        aria-pressed={previewOpen}
                        className="hidden whitespace-nowrap rounded-lg border border-[var(--border-primary)] bg-[var(--bg-primary)]/60 px-3 py-1.5 text-xs font-medium text-[var(--text-secondary)] transition-colors hover:border-[var(--border-secondary)] hover:text-[var(--text-primary)] xl:inline-flex"
                    >
                        {previewOpen ? 'Hide preview' : 'Show preview'}
                    </button>
                </div>
            </div>

            {projectsQuery.isError && (
                <p role="alert" className="rounded-xl border border-red-500/50 bg-red-950/50 px-4 py-3 text-sm text-red-200">
                    {projectManagerErrorMessage(projectsQuery.error)}
                </p>
            )}

            <div className={previewOpen && selectedProject
                ? 'grid grid-cols-1 items-start gap-4 xl:grid-cols-[minmax(0,1fr)_370px] 2xl:grid-cols-[minmax(0,1fr)_440px]'
                : 'grid grid-cols-1'}
            >
                <section
                    aria-label="Projects table"
                    className="min-w-0 overflow-x-auto rounded-xl border border-[var(--border-primary)] bg-[var(--card-bg)] shadow-[var(--shadow-card)]"
                >
                    <table className="w-full table-fixed border-collapse text-left text-sm">
                        <thead>
                            <tr className="border-b border-[var(--border-primary)] bg-[var(--bg-tertiary)]/75 text-[11px] font-bold uppercase tracking-[0.05em] text-[var(--text-muted)]">
                                <th className="px-3 py-2.5">Project</th>
                                {hasInSilico && <th className="w-[84px] whitespace-nowrap px-2 py-2.5 text-center 2xl:w-[96px]">In silico</th>}
                                <th className="w-[84px] whitespace-nowrap px-2 py-2.5 text-center 2xl:w-[96px]">Sequences</th>
                                <th className="w-[86px] whitespace-nowrap px-2 py-2.5 text-center 2xl:w-[96px]">Operations</th>
                                <th className="w-[96px] whitespace-nowrap px-2 py-2.5 text-center 2xl:w-[110px]">NGS / Align</th>
                                <th className="w-[96px] whitespace-nowrap px-2.5 py-2.5 2xl:w-[108px]">Updated</th>
                                <th className="w-[126px] whitespace-nowrap px-3 py-2.5 text-right 2xl:w-[140px]">Actions</th>
                            </tr>
                        </thead>
                        <tbody className="divide-y divide-[var(--border-primary)]/55">
                            {projectsQuery.isLoading ? (
                                <tr>
                                    <td colSpan={hasInSilico ? 7 : 6} className="px-4 py-8 text-center text-sm text-[var(--text-secondary)]">
                                        Loading projects…
                                    </td>
                                </tr>
                            ) : visibleProjects.length === 0 ? (
                                <tr>
                                    <td colSpan={hasInSilico ? 7 : 6} className="px-4 py-8 text-center text-sm text-[var(--text-secondary)]">
                                        {deferredQuery.trim() || domainFilter !== 'all'
                                            ? 'No matching projects.'
                                            : archiveFilter === 'archived'
                                                ? 'No archived projects.'
                                                : 'No projects yet. Create one to start indexing your work.'}
                                    </td>
                                </tr>
                            ) : (
                                visibleProjects.map((project: ProjectListItem) => {
                                    const counts = projectCounts(project);
                                    const isArchived = project.lifecycle_state === 'archived' || project.status === 'archived';
                                    const isSelected = previewOpen && selectedProject?.id === project.id;
                                    const descriptionPreview = cleanPreviewDescription(project.description);
                                    return (
                                        <tr
                                            key={project.id}
                                            onClick={() => setSelectedProjectId(project.id)}
                                            className={`cursor-pointer transition-colors ${isSelected
                                                ? 'bg-[var(--accent-primary)]/10'
                                                : 'hover:bg-[var(--card-hover)]/65'}`}
                                        >
                                            <td className={`min-w-0 px-3 py-2.5 align-middle ${isSelected ? 'shadow-[inset_3px_0_0_var(--accent-primary)]' : ''}`}>
                                                <div className="flex min-w-0 items-center gap-2">
                                                    <Link
                                                        to={`/projects/${encodeURIComponent(project.id)}`}
                                                        onClick={(event) => event.stopPropagation()}
                                                        className={`min-w-0 truncate text-[13.5px] font-semibold focus:underline focus:outline-none ${isSelected
                                                            ? 'text-[#b8cbff] hover:text-white'
                                                            : 'text-[var(--text-primary)] hover:text-[var(--accent-primary)]'}`}
                                                        title={project.name}
                                                    >
                                                        {project.name}
                                                    </Link>
                                                    {hasInSilico && project.project_scope === 'ngs_molbio_local' && (
                                                        <span className="shrink-0 whitespace-nowrap rounded border border-[var(--accent-secondary)]/35 bg-[var(--accent-secondary)]/12 px-1.5 py-0.5 text-[10px] font-semibold uppercase tracking-[0.04em] text-[#cfb7ff]">
                                                            Local
                                                        </span>
                                                    )}
                                                </div>
                                                {descriptionPreview && (
                                                    <p className="mt-0.5 truncate text-xs text-[var(--text-secondary)]" title={descriptionPreview}>
                                                        {descriptionPreview}
                                                    </p>
                                                )}
                                            </td>
                                            {hasInSilico && (
                                                <td className="px-2 py-2.5 text-center align-middle">
                                                    <CountCell value={counts.in_silico} tone="in_silico" />
                                                </td>
                                            )}
                                            <td className="px-2 py-2.5 text-center align-middle">
                                                <CountCell value={counts.molecular_sequences} tone="sequences" />
                                            </td>
                                            <td className="px-2 py-2.5 text-center align-middle">
                                                <CountCell value={counts.molecular_operations} tone="operations" />
                                            </td>
                                            <td className="px-2 py-2.5 text-center align-middle">
                                                <CountCell value={counts.ngs_ont_and_alignments} tone="ngs" />
                                            </td>
                                            <td className="whitespace-nowrap px-2.5 py-2.5 align-middle text-xs tabular-nums text-[var(--text-secondary)]">
                                                {formatShortDate(project.updated_at)}
                                            </td>
                                            <td className="whitespace-nowrap px-3 py-2.5 text-right align-middle">
                                                <div className="inline-flex items-center gap-1.5">
                                                    <Link
                                                        to={`/projects/${encodeURIComponent(project.id)}`}
                                                        onClick={(event) => event.stopPropagation()}
                                                        className="rounded-md border border-[var(--accent-primary)]/40 bg-[var(--accent-primary)]/12 px-2 py-1 text-[11.5px] font-semibold text-[#a9c2ff] transition-colors hover:bg-[var(--accent-primary)]/20"
                                                    >
                                                        Open
                                                    </Link>
                                                    <button
                                                        type="button"
                                                        aria-label={isArchived ? `Restore Project ${project.name}` : `Archive Project ${project.name}`}
                                                        onClick={(event) => {
                                                            event.stopPropagation();
                                                            setLifecycleTarget({
                                                                action: isArchived ? 'restore' : 'archive',
                                                                project: {
                                                                    id: project.id,
                                                                    name: project.name,
                                                                    head_generation: project.head_generation,
                                                                },
                                                            });
                                                        }}
                                                        className="rounded-md border border-[var(--border-primary)] bg-[var(--bg-primary)]/50 px-2 py-1 text-[11.5px] font-semibold text-[var(--text-secondary)] transition-colors hover:border-[var(--border-secondary)] hover:text-[var(--text-primary)]"
                                                    >
                                                        {isArchived ? 'Restore' : 'Archive'}
                                                    </button>
                                                </div>
                                            </td>
                                        </tr>
                                    );
                                })
                            )}
                        </tbody>
                    </table>
                    {!projectsQuery.isLoading && visibleProjects.length > 0 && (
                        <div className="flex flex-wrap items-center justify-between gap-2 border-t border-[var(--border-primary)] bg-[var(--bg-primary)]/45 px-3.5 py-2 text-xs text-[var(--text-muted)]">
                            <span>
                                Showing {visibleProjects.length} of {scopeProjects.length} {archiveFilter} projects
                                {previewOpen ? ' (click any row to preview stored records)' : ''}
                            </span>
                            {projectsQuery.hasNextPage && (
                                <button
                                    type="button"
                                    className="font-semibold text-[var(--accent-primary)] hover:underline"
                                    disabled={projectsQuery.isFetchingNextPage}
                                    onClick={() => void projectsQuery.fetchNextPage()}
                                >
                                    Load more projects
                                </button>
                            )}
                        </div>
                    )}
                </section>

                {previewOpen && selectedProject && (
                    <div className="hidden min-w-0 xl:block">
                        <ProjectIndexPreview
                            project={selectedProject}
                            hasInSilico={hasInSilico}
                            onEdit={(project) => setEditTarget(project)}
                            onLifecycle={(action, project) => setLifecycleTarget({
                                action,
                                project: {
                                    id: project.id,
                                    name: project.name,
                                    head_generation: project.head_generation,
                                },
                            })}
                        />
                    </div>
                )}
            </div>

            <ProjectFormDialog
                open={createOpen}
                mode="create"
                defaultScope={defaultCreateScope}
                onClose={() => setCreateOpen(false)}
                onSaved={(created) => {
                    setCreateOpen(false);
                    navigate(`/projects/${encodeURIComponent(created.id)}`);
                }}
            />

            <ProjectFormDialog
                open={editTarget !== null}
                mode="edit"
                project={editTarget ? {
                    id: editTarget.id,
                    name: editTarget.name,
                    description: editTarget.description,
                    status: (['active', 'review', 'completed', 'archived'].includes(editTarget.status)
                        ? editTarget.status
                        : 'active') as ProjectStatus,
                    head_generation: editTarget.head_generation,
                } : null}
                defaultScope={defaultCreateScope}
                onClose={() => setEditTarget(null)}
                onSaved={() => {
                    setEditTarget(null);
                }}
            />

            <ProjectLifecycleDialog
                open={lifecycleTarget !== null}
                action={lifecycleTarget?.action ?? 'archive'}
                project={lifecycleTarget?.project ?? null}
                onClose={() => setLifecycleTarget(null)}
                onCompleted={() => setLifecycleTarget(null)}
            />
        </main>
    );
}
