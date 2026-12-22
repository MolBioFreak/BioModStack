import { useState } from 'react';
import { createPortal } from 'react-dom';
import { useInfiniteQuery } from '@tanstack/react-query';
import { fetchSavedGibsonWorkups } from '../../../../lib/api';
import {
    asWorkupRecords,
    savedWorkupsKey,
    workupPreparation,
    workupText,
} from './assemblyHelpers';

export function SavedGibsonWorkupLibrary({ onLoad }: {
    onLoad: (savedSequenceId: string) => Promise<void> | void;
}) {
    const [open, setOpen] = useState(false);
    const [loadingId, setLoadingId] = useState<string | null>(null);
    const workups = useInfiniteQuery({
        queryKey: savedWorkupsKey,
        queryFn: async ({ pageParam, signal }) => (await fetchSavedGibsonWorkups({ limit: 50, offset: pageParam }, signal)).data,
        initialPageParam: 0,
        getNextPageParam: (lastPage, pages) => lastPage.length === 50
            ? pages.reduce((count, page) => count + page.length, 0) : undefined,
        enabled: open,
        staleTime: Infinity,
        gcTime: 30 * 60_000,
        refetchOnWindowFocus: false,
        refetchOnReconnect: false,
    });
    const records = workups.data?.pages.flat() ?? [];
    const loading = workups.isFetching;
    const error = workups.error?.message;
    const onRefresh = () => { void workups.refetch(); };

    const load = async (id: string) => {
        setLoadingId(id);
        try {
            await onLoad(id);
            setOpen(false);
        } finally {
            setLoadingId(null);
        }
    };

    return (
        <section aria-label="Saved Gibson workups library" className="rounded-xl border border-violet-500/50 bg-violet-950/20 p-3">
            <div className="flex flex-wrap items-center justify-between gap-2">
                <div>
                    <h5 className="font-semibold text-violet-100">Saved Gibson workups</h5>
                    <p className="mt-1 text-xs text-violet-200/70">Assembly-only records saved on the server. Loading opens the associated construct and its immutable workup evidence.</p>
                </div>
                <div className="flex gap-2">
                    <button type="button" onClick={onRefresh} disabled={loading} className="rounded border border-violet-400/50 px-2 py-1 text-xs text-violet-100 disabled:opacity-50">Refresh</button>
                    <button type="button" onClick={() => setOpen(true)} className="rounded bg-violet-600 px-3 py-1.5 text-xs font-medium text-white">Saved workups{workups.data ? ` (${records.length} loaded)` : ' (not loaded)'}</button>
                </div>
            </div>
            {error && <p className="mt-2 text-xs text-red-300">Could not load saved workups: {error}</p>}
            {open && typeof document !== 'undefined' && createPortal(
                <div role="dialog" aria-modal="true" aria-label="Saved Gibson workups" className="fixed inset-0 z-[95] flex items-center justify-center bg-slate-950/80 p-4">
                    <div className="max-h-[80vh] w-full max-w-2xl overflow-auto rounded-xl border border-violet-400/50 bg-slate-900 p-4 shadow-2xl">
                        <div className="flex items-start justify-between gap-3">
                            <div><h4 className="font-semibold text-violet-100">Saved Gibson workups</h4><p className="mt-1 text-xs text-slate-400">Only persisted Gibson assemblies appear here.</p></div>
                            <button type="button" onClick={() => setOpen(false)} className="rounded px-2 py-1 text-sm text-slate-300 hover:bg-slate-800" aria-label="Close saved workups">Close</button>
                        </div>
                        <div className="mt-4 space-y-2">
                            {loading && <p role="status">Loading saved workups…</p>}
                            {workups.data && !loading && !error && records.length === 0 && <p className="rounded border border-dashed border-slate-700 p-3 text-sm text-slate-400">No saved Gibson workups yet.</p>}
                            {records.map((record) => <article key={record.id} className="rounded-lg border border-slate-700 bg-slate-950/40 p-3">
                                <div className="flex flex-wrap items-start justify-between gap-3">
                                    <div className="min-w-0"><h5 className="font-medium text-slate-100">{record.name}</h5><p className="mt-1 text-xs text-slate-400">{record.length.toLocaleString()} bp • {record.topology} • {record.engine || 'Gibson'} {record.engine_version || ''}</p><p className="mt-1 text-xs text-slate-500">{record.fragment_count} fragments • {record.primer_count} primers</p></div>
                                    <button type="button" onClick={() => void load(record.id)} disabled={loadingId === record.id} className="rounded bg-violet-600 px-3 py-2 text-xs font-medium text-white disabled:opacity-50">{loadingId === record.id ? 'Loading…' : 'Load workup'}</button>
                                </div>
                            </article>)}
                            {workups.hasNextPage && <button type="button" disabled={loading} onClick={() => void workups.fetchNextPage()}>Load more workups</button>}
                            {workups.data && !workups.hasNextPage && !loading && !error && <p className="text-xs text-slate-400">All saved workups loaded.</p>}
                        </div>
                    </div>
                </div>,
                document.body,
            )}
        </section>
    );
}

export function SavedGibsonWorkup({ operationParams }: { operationParams?: Record<string, unknown> | null }) {
    if (operationParams?.mode !== 'gibson') return null;
    const fragments = asWorkupRecords(operationParams.ordered_fragments ?? operationParams.source_fragments ?? operationParams.fragments);
    const junctions = asWorkupRecords(operationParams.junctions);
    const primers = asWorkupRecords(operationParams.primers);
    const validationNotes = Array.isArray(operationParams.validation_notes)
        ? operationParams.validation_notes.filter((note): note is string => typeof note === 'string')
        : [];
    const warningValues: unknown = operationParams.design_warnings ?? operationParams.warnings;
    const warnings = Array.isArray(warningValues)
        ? warningValues.filter((warning): warning is string => typeof warning === 'string')
        : [];

    return (
        <section aria-label="Saved Gibson workup" className="space-y-3 rounded-xl border border-violet-500/40 bg-violet-950/20 p-3">
            <div className="flex flex-wrap items-start justify-between gap-2">
                <div>
                    <h5 className="font-semibold text-violet-100">Saved Gibson workup</h5>
                    <p className="mt-1 text-xs text-violet-200/70">Read-only server-persisted design evidence for this construct.</p>
                </div>
                <span className="rounded-full border border-violet-400/40 px-2 py-1 text-[11px] font-medium text-violet-200">
                    {workupText(operationParams.engine, 'Gibson')} {workupText(operationParams.engine_version, '')}
                </span>
            </div>
            <div className="grid gap-2 text-xs sm:grid-cols-2 lg:grid-cols-4">
                <div className="rounded bg-slate-950/50 p-2"><div className="text-slate-500">Fragments</div><div className="mt-1 font-medium text-slate-100">{fragments.length}</div></div>
                <div className="rounded bg-slate-950/50 p-2"><div className="text-slate-500">Primers</div><div className="mt-1 font-medium text-slate-100">{primers.length}</div></div>
                <div className="rounded bg-slate-950/50 p-2"><div className="text-slate-500">Junctions</div><div className="mt-1 font-medium text-slate-100">{junctions.length}</div></div>
                <div className="rounded bg-slate-950/50 p-2"><div className="text-slate-500">Overlap / Tm</div><div className="mt-1 font-medium text-slate-100">{workupText(operationParams.overlap)} nt / {workupText(operationParams.target_tm)} °C</div></div>
            </div>
            <div className="rounded bg-slate-950/50 p-2 text-xs">
                <div className="text-slate-500">Server-selected candidate checksum</div>
                <code className="mt-1 block break-all text-[11px] text-emerald-300">{workupText(operationParams.candidate_checksum)}</code>
                {operationParams.plan_checksum != null && <><div className="mt-2 text-slate-500">DNA Weaver plan checksum</div><code className="mt-1 block break-all text-[11px] text-cyan-300">{workupText(operationParams.plan_checksum)}</code></>}
                {operationParams.validator_engine != null && <div className="mt-2 text-slate-400">Validator: {workupText(operationParams.validator_engine)} {workupText(operationParams.validator_version)} • exact candidates {workupText(operationParams.pydna_exact_candidate_count)}</div>}
            </div>
            <details open className="rounded border border-slate-700 bg-slate-950/30 p-2">
                <summary className="cursor-pointer text-xs font-medium text-slate-200">Source fragments ({fragments.length})</summary>
                <div className="mt-2 max-h-64 space-y-1 overflow-auto text-xs">
                    {fragments.map((fragment, index) => <div key={`${workupText(fragment.fragment_id ?? fragment.id)}-${index}`} className="border-b border-slate-800 py-1 text-slate-300">
                        <div className="flex flex-wrap justify-between gap-2">
                            <span>{workupText(fragment.name, workupText(fragment.fragment_id ?? fragment.id))} • {workupPreparation(fragment)}</span>
                            <span className="font-mono text-slate-500">{workupText(fragment.source_start ?? fragment.source_core_start)}–{workupText(fragment.source_end ?? fragment.source_core_end)}{fragment.source_wraps_origin === true ? ' ↻' : ''}</span>
                        </div>
                        {typeof fragment.sequence === 'string' && <code className="mt-1 block max-h-24 overflow-auto break-all text-[10px] text-slate-500">{fragment.sequence}</code>}
                    </div>)}
                </div>
            </details>
            <details className="rounded border border-slate-700 bg-slate-950/30 p-2">
                <summary className="cursor-pointer text-xs font-medium text-slate-200">Validated junctions ({junctions.length})</summary>
                <div className="mt-2 max-h-64 space-y-2 overflow-auto text-xs">
                    {junctions.map((junction, index) => <div key={`${workupText(junction.left_fragment_id)}-${index}`} className="border-b border-slate-800 pb-2 text-slate-300">
                        <div>{workupText(junction.left_fragment_name)} → {workupText(junction.right_fragment_name)} <span className="text-emerald-300">{workupText(junction.validation)}</span></div>
                        <code className="block break-all text-[11px] text-slate-500">{workupText(junction.overlap_sequence)} ({workupText(junction.overlap_length)} nt)</code>
                    </div>)}
                </div>
            </details>
            <details className="rounded border border-slate-700 bg-slate-950/30 p-2">
                <summary className="cursor-pointer text-xs font-medium text-slate-200">Generated primers ({primers.length})</summary>
                <div className="mt-2 max-h-64 space-y-2 overflow-auto text-xs">
                    {primers.map((primer, index) => <div key={`${workupText(primer.id)}-${index}`} className="border-b border-slate-800 pb-2">
                        <div className="text-slate-300">{workupText(primer.fragment_name)} • {workupText(primer.direction)} • {workupText(primer.tm)} °C</div>
                        <code className="block break-all text-[11px] text-slate-500">{workupText(primer.full_sequence)}</code>
                    </div>)}
                </div>
            </details>
            {(validationNotes.length > 0 || warnings.length > 0) && <details className="rounded border border-slate-700 bg-slate-950/30 p-2">
                <summary className="cursor-pointer text-xs font-medium text-slate-200">Validation notes ({validationNotes.length}) / warnings ({warnings.length})</summary>
                <ul className="mt-2 list-disc space-y-1 pl-4 text-xs text-slate-400">
                    {[...validationNotes, ...warnings].map((note, index) => <li key={`${note}-${index}`}>{note}</li>)}
                </ul>
            </details>}
        </section>
    );
}
