import { Link } from 'react-router-dom';
import { useQuery } from '@tanstack/react-query';
import {
    getProjectHub,
    projectManagerErrorMessage,
    type ProjectHubItem,
    type ProjectListItem,
} from '../../lib/projectManager';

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

export interface ProjectIndexPreviewProps {
    project: ProjectListItem;
    hasInSilico: boolean;
    onEdit: (project: ProjectListItem) => void;
    onLifecycle: (action: 'archive' | 'restore', project: ProjectListItem) => void;
}

export function ProjectIndexPreview({
    project,
    hasInSilico,
    onEdit,
    onLifecycle,
}: ProjectIndexPreviewProps) {
    const isArchived = project.lifecycle_state === 'archived' || project.status === 'archived';
    const hubQuery = useQuery({
        queryKey: ['project-hub', project.id, 'preview'],
        queryFn: ({ signal }) => getProjectHub(project.id, { limit: 25, signal }),
        staleTime: 30_000,
    });

    const hub = hubQuery.data;
    const counts = hub?.counts
        ? {
            in_silico: hub.counts.in_silico,
            molecular_sequences: hub.counts.molecular_sequences,
            molecular_operations: hub.counts.molecular_operations,
            ngs_ont_and_alignments: hub.counts.ngs_ont + hub.counts.alignments,
        }
        : (project.counts ?? {
            in_silico: 0,
            molecular_sequences: 0,
            molecular_operations: 0,
            ngs_ont_and_alignments: 0,
        });

    const experiments = hub?.project.experiments ?? [];
    const shownExperiments = experiments.slice(0, 6);
    const moreExperiments = Math.max(0, experiments.length - shownExperiments.length);

    const allPreviewRecords: Array<{ item: ProjectHubItem; sectionLabel: string }> = hub
        ? [
            ...(hasInSilico ? hub.sections.in_silico.map(item => ({ item, sectionLabel: 'In silico' })) : []),
            ...hub.sections.molecular_sequences.map(item => ({ item, sectionLabel: 'Sequence' })),
            ...hub.sections.molecular_operations.map(item => ({ item, sectionLabel: 'Operation' })),
            ...hub.sections.ngs_ont_and_alignments.map(item => ({ item, sectionLabel: 'NGS / Align' })),
        ]
        : [];
    const shownRecords = allPreviewRecords.slice(0, 4);
    const totalRecords = (hasInSilico ? counts.in_silico : 0)
        + counts.molecular_sequences
        + counts.molecular_operations
        + counts.ngs_ont_and_alignments;

    const fullDescription = cleanPreviewDescription(hub?.project.description || project.description);
    const scopeLabel = !hasInSilico
        ? 'Project'
        : (hub?.project.project_scope ?? project.project_scope) === 'ngs_molbio_local'
            ? 'Local'
            : 'Global';

    const statTiles = [
        ...(hasInSilico ? [{ label: 'In Silico', value: counts.in_silico, tone: 'border-[var(--accent-primary)]/40 bg-[var(--accent-primary)]/10 text-[#9fc0ff]' }] : []),
        { label: 'Sequences', value: counts.molecular_sequences, tone: 'border-[var(--success)]/35 bg-[var(--success)]/10 text-[#6ee7b7]' },
        { label: 'Operations', value: counts.molecular_operations, tone: 'border-[var(--warning)]/35 bg-[var(--warning)]/10 text-[#fcd34d]' },
        { label: 'NGS / Align', value: counts.ngs_ont_and_alignments, tone: 'border-[var(--accent-secondary)]/35 bg-[var(--accent-secondary)]/10 text-[#d0b8ff]' },
    ];

    return (
        <aside
            aria-label="Selected project preview"
            className="sticky top-4 flex min-w-0 flex-col gap-3.5 rounded-xl border border-[var(--border-secondary)] bg-[var(--card-bg)] p-4 shadow-[var(--shadow-card)]"
        >
            <div className="flex items-center justify-between gap-2 text-[11px] font-bold uppercase tracking-[0.06em] text-[var(--accent-primary)]">
                <span>Quick Preview</span>
                <span className="font-medium normal-case tracking-normal text-[var(--text-muted)]">
                    {scopeLabel} · Updated {formatShortDate(hub?.project.updated_at ?? project.updated_at)}
                </span>
            </div>

            <div>
                <h2 className="text-base font-bold leading-snug text-[var(--text-primary)]">
                    {hub?.project.name ?? project.name}
                </h2>
                {fullDescription && (
                    <p className="mt-1.5 text-xs leading-relaxed text-[var(--text-secondary)]">
                        {fullDescription}
                    </p>
                )}
            </div>

            <div className="flex flex-wrap items-center gap-2">
                <Link
                    to={`/projects/${encodeURIComponent(project.id)}`}
                    className="inline-flex flex-1 items-center justify-center rounded-lg border border-[var(--accent-primary)]/50 bg-blue-600 px-3.5 py-2 text-xs font-semibold text-white transition-colors hover:bg-blue-500"
                >
                    Open Project Hub &rarr;
                </Link>
                <button
                    type="button"
                    onClick={() => onEdit(project)}
                    className="rounded-lg border border-[var(--border-secondary)] bg-[var(--bg-secondary)] px-3 py-2 text-xs font-semibold text-[var(--text-primary)] transition-colors hover:bg-[var(--bg-tertiary)]"
                >
                    Edit
                </button>
                <button
                    type="button"
                    onClick={() => onLifecycle(isArchived ? 'restore' : 'archive', project)}
                    className="rounded-lg border border-[var(--border-primary)] bg-[var(--bg-primary)]/60 px-3 py-2 text-xs font-semibold text-[var(--text-secondary)] transition-colors hover:border-[var(--border-secondary)] hover:text-[var(--text-primary)]"
                >
                    {isArchived ? 'Restore' : 'Archive'}
                </button>
            </div>

            <div className={`grid gap-2 ${hasInSilico ? 'grid-cols-4' : 'grid-cols-3'}`}>
                {statTiles.map(tile => (
                    <div
                        key={tile.label}
                        className={`rounded-lg border px-1.5 py-2 text-center ${tile.value > 0
                            ? tile.tone
                            : 'border-[var(--border-primary)] bg-[var(--bg-primary)]/55 text-[var(--text-muted)]'}`}
                    >
                        <span className="block text-base font-bold tabular-nums leading-tight">
                            {tile.value}
                        </span>
                        <span className="mt-0.5 block whitespace-nowrap text-[10px] font-semibold uppercase tracking-[0.04em] text-[var(--text-muted)]">
                            {tile.label}
                        </span>
                    </div>
                ))}
            </div>

            {hubQuery.isError && (
                <p role="alert" className="rounded-lg border border-red-500/40 bg-red-950/40 px-3 py-2 text-xs text-red-200">
                    {projectManagerErrorMessage(hubQuery.error)}
                </p>
            )}

            <div className="border-t border-[var(--border-primary)]/80 pt-3">
                <div className="mb-2 flex items-center justify-between text-[11px] font-bold uppercase tracking-[0.05em] text-[var(--text-secondary)]">
                    <span>Experiments</span>
                    <span className="tabular-nums text-[var(--text-muted)]">
                        {hubQuery.isLoading ? 'Loading…' : `${experiments.length} total`}
                    </span>
                </div>
                {hubQuery.isLoading ? (
                    <p className="text-xs text-[var(--text-muted)]">Reading stored experiments…</p>
                ) : shownExperiments.length === 0 ? (
                    <p className="text-xs text-[var(--text-muted)]">No experiments recorded yet.</p>
                ) : (
                    <div className="flex flex-col gap-1.5">
                        {shownExperiments.map(exp => (
                            <div
                                key={exp.id}
                                className="flex min-w-0 items-center justify-between gap-2 rounded-lg border border-[var(--border-primary)]/70 bg-[var(--bg-primary)]/50 px-2.5 py-1.5"
                            >
                                <span className="min-w-0 truncate text-xs text-[var(--text-primary)]" title={exp.name}>
                                    {exp.name}
                                </span>
                                <span className="shrink-0 whitespace-nowrap rounded bg-slate-400/15 px-1.5 py-0.5 text-[10px] font-semibold text-[var(--text-secondary)]">
                                    {exp.status || 'active'}
                                </span>
                            </div>
                        ))}
                        {moreExperiments > 0 && (
                            <Link
                                to={`/projects/${encodeURIComponent(project.id)}`}
                                className="pt-1 text-xs font-semibold text-[var(--accent-primary)] hover:underline"
                            >
                                +{moreExperiments} more experiments in Project Hub
                            </Link>
                        )}
                    </div>
                )}
            </div>

            <div className="border-t border-[var(--border-primary)]/80 pt-3">
                <div className="mb-2 flex items-center justify-between text-[11px] font-bold uppercase tracking-[0.05em] text-[var(--text-secondary)]">
                    <span>Stored Records</span>
                    <span className="tabular-nums text-[var(--text-muted)]">
                        {hubQuery.isLoading ? 'Loading…' : `${totalRecords} total`}
                    </span>
                </div>
                {hubQuery.isLoading ? (
                    <p className="text-xs text-[var(--text-muted)]">Reading stored records…</p>
                ) : shownRecords.length === 0 ? (
                    <p className="text-xs text-[var(--text-muted)]">No stored records attached yet.</p>
                ) : (
                    <div className="flex flex-col gap-1.5">
                        {shownRecords.map(({ item, sectionLabel }) => {
                            const label = item.title || item.id;
                            const chip = item.subtitle && item.subtitle.length <= 22 ? item.subtitle : sectionLabel;
                            const content = (
                                <>
                                    <span className="min-w-0 truncate font-mono text-[11.5px] text-[var(--text-primary)]" title={label}>
                                        {label}
                                    </span>
                                    <span className="shrink-0 whitespace-nowrap rounded bg-[var(--accent-primary)]/15 px-1.5 py-0.5 text-[10px] font-semibold text-[#9fc0ff]">
                                        {chip}
                                    </span>
                                </>
                            );
                            return item.open_href ? (
                                <Link
                                    key={item.id}
                                    to={item.open_href}
                                    className="flex min-w-0 items-center justify-between gap-2 rounded-lg border border-[var(--border-primary)]/70 bg-[var(--bg-primary)]/50 px-2.5 py-1.5 transition-colors hover:border-[var(--border-secondary)] hover:bg-[var(--bg-tertiary)]/50"
                                >
                                    {content}
                                </Link>
                            ) : (
                                <div
                                    key={item.id}
                                    className="flex min-w-0 items-center justify-between gap-2 rounded-lg border border-[var(--border-primary)]/70 bg-[var(--bg-primary)]/50 px-2.5 py-1.5"
                                >
                                    {content}
                                </div>
                            );
                        })}
                        {totalRecords > shownRecords.length && (
                            <Link
                                to={`/projects/${encodeURIComponent(project.id)}`}
                                className="pt-1 text-xs font-semibold text-[var(--accent-primary)] hover:underline"
                            >
                                Show all {totalRecords} stored records in Project Hub &rarr;
                            </Link>
                        )}
                    </div>
                )}
            </div>
        </aside>
    );
}
