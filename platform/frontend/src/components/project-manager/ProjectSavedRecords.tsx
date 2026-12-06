import { useState } from 'react';
import { useInfiniteQuery, useQuery } from '@tanstack/react-query';
import { Link } from 'react-router-dom';
import { getProjectWorkflowSetup, listProjectResearchRecords, projectManagerErrorMessage, type ProjectHubResponse } from '../../lib/projectManager';
import { nativeDestination } from './ProjectWorkflowSetup';

interface ParsedAnalyticsConfigRecord {
    schema: 'bms.project.analytics-config.v1';
    title?: string;
    reference_label?: string | null;
    factor_rows?: unknown[];
    subdomains?: Array<{ name?: string; ranges?: Array<[number, number]> }>;
    pocket_pairs?: unknown[];
}

function tryParseAnalyticsConfigRecord(body: string): ParsedAnalyticsConfigRecord | null {
    if (!body || !body.trim().startsWith('{') || !body.includes('bms.project.analytics-config.v1')) {
        return null;
    }
    try {
        const parsed = JSON.parse(body) as Partial<ParsedAnalyticsConfigRecord>;
        if (parsed && parsed.schema === 'bms.project.analytics-config.v1') {
            return parsed as ParsedAnalyticsConfigRecord;
        }
        return null;
    } catch {
        return null;
    }
}

export function ProjectSavedRecords({ project }: { project: ProjectHubResponse['project'] }) {
    const [open, setOpen] = useState(false);
    const [selected, select] = useState<string>();
    const records = useInfiniteQuery({ queryKey: ['project-records', project.id], enabled: open,
        initialPageParam: undefined as string | undefined,
        queryFn: ({pageParam, signal}) => listProjectResearchRecords(project.id, pageParam, signal),
        getNextPageParam: page => page.next_cursor ?? undefined });
    const setup = useQuery({ queryKey: ['saved-setup', project.id, selected], enabled: !!selected,
        queryFn: () => getProjectWorkflowSetup(project.id, selected!) });
    return <div className="space-y-3">
        <details className="rounded-lg border border-border-primary bg-surface-secondary p-3" onToggle={e => setOpen(e.currentTarget.open)}>
            <summary className="cursor-pointer font-semibold text-content-primary">Notes and research records</summary>
            {open && <>{records.isLoading && <p className="text-sm text-content-muted">Loading records…</p>}
                {records.error && <p role="alert" className="text-sm text-error">{projectManagerErrorMessage(records.error)}</p>}
                {records.data?.pages[0]?.items.length === 0 && <p className="text-sm text-content-muted">No saved records.</p>}
                {records.data?.pages.flatMap(page => page.items).map(r => {
                    const parsedConfig = tryParseAnalyticsConfigRecord(r.body);
                    if (parsedConfig) {
                        const factorCount = Array.isArray(parsedConfig.factor_rows) ? parsedConfig.factor_rows.length : 0;
                        const subdomainSummary = (parsedConfig.subdomains ?? [])
                            .map(sd => `${sd.name ?? 'Subdomain'} [${(sd.ranges ?? []).map(([a, b]) => `${a}–${b}`).join(' ∪ ')}]`)
                            .join(', ');
                        const pocketCount = Array.isArray(parsedConfig.pocket_pairs) ? parsedConfig.pocket_pairs.length : 0;
                        return <article className="border-t border-border-primary py-3" key={r.id}>
                            <div className="flex flex-wrap items-center justify-between gap-2">
                                <div>
                                    <h3 className="font-medium text-content-primary">
                                        Analytics config · {parsedConfig.title || 'Project Analytics Configuration'}
                                    </h3>
                                    <p className="text-xs text-content-muted">
                                        {r.author} · {r.created_at.slice(0, 10)} · {factorCount} factor mappings · {pocketCount} pocket pairs
                                        {subdomainSummary ? ` · ${subdomainSummary}` : ''}
                                    </p>
                                </div>
                                <Link className="text-xs font-semibold text-accent hover:underline" to={`/projects/${encodeURIComponent(project.id)}/analytics`}>
                                    Open in Project Analytics →
                                </Link>
                            </div>
                        </article>;
                    }
                    return <article className="border-t border-border-primary py-3" key={r.id}>
                        <h3 className="font-medium capitalize text-content-primary">{r.record_kind} · {r.subject_name}</h3>
                        <p className="text-xs text-content-muted">{r.author} · {r.created_at.slice(0, 10)}</p>
                        <p className="whitespace-pre-wrap break-words text-sm text-content-primary">{r.body}</p>
                    </article>;
                })}
                {records.hasNextPage && <button className="mt-2 text-xs font-semibold text-accent" disabled={records.isFetchingNextPage} onClick={() => void records.fetchNextPage()}>Load more records</button>}
            </>}
        </details>
        {!!project.workflow_setups?.length && <details className="rounded-lg border border-slate-700 p-3">
            <summary className="cursor-pointer font-semibold">Saved workflow setups ({project.workflow_setups.length})</summary>
            <ul>{project.workflow_setups.map(s => <li key={s.id}><button className="py-1 text-cyan-300" onClick={() => select(s.id)}>{s.label} · {s.state}</button></li>)}</ul>
            {selected && setup.isLoading && <p>Loading setup…</p>}
            {setup.error && <p role="alert">{projectManagerErrorMessage(setup.error)}</p>}
            {setup.data && <article><h3>{setup.data.workflow_label} · {setup.data.experiment_label}</h3>
                <pre className="overflow-auto whitespace-pre-wrap">{JSON.stringify(setup.data.draft, null, 2)}</pre>
                {setup.data.state === 'open' && <Link className="text-cyan-300" to={nativeDestination(setup.data)}>Resume saved setup</Link>}
            </article>}
        </details>}
    </div>;
}
