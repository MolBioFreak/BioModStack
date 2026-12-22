import { useEffect, useRef, type ReactNode } from 'react';
import type { MolecularRevision } from '../../../lib/api';
import { ngsResultHref } from '../../../lib/ngsResultRouting';
import type { MobileMolBioWorkupStatus } from '../MobileMolBioWorkspace';
import type { ActivePanel, SequenceData, StaleSequenceConflict } from '../types';
import {
    BASE_PANELS,
    EXACT_REVISION_ALLOWED_PANELS,
    type WorkspaceTab,
} from './workspaceHelpers';

interface NgsWorkupSummary {
    job_id: string;
    scientific_status: string;
    revision_relation: string;
    manifest_available: boolean;
}

export function PanelTabs({
    active,
    onChange,
    sequenceType,
    readOnlyAuthority = false,
}: {
    active: ActivePanel;
    onChange: (panel: ActivePanel) => void;
    sequenceType: SequenceData['sequenceType'];
    readOnlyAuthority?: boolean;
}) {
    const panels = sequenceType === 'rna'
        ? [...BASE_PANELS.slice(0, 6), { id: 'rna' as const, label: 'RNA' }, ...BASE_PANELS.slice(6)]
        : BASE_PANELS;

    return (
        <div className="panel-tabs flex flex-wrap border-b border-slate-700 bg-slate-800">
            {panels.map(({ id, label }) => {
                const disabled = readOnlyAuthority && !EXACT_REVISION_ALLOWED_PANELS.has(id);
                return (
                    <button
                        key={id}
                        onClick={() => onChange(active === id ? 'view' : id)}
                        disabled={disabled}
                        title={disabled ? 'Exact immutable molecular revisions are read-only.' : undefined}
                        className={`flex items-center gap-1 px-3 py-1.5 text-xs transition-colors ${active === id
                            ? 'bg-slate-700 text-slate-100 border-b-2 border-blue-500'
                            : disabled
                                ? 'cursor-not-allowed text-slate-600'
                                : 'text-slate-400 hover:text-slate-200 hover:bg-slate-700/50'
                        }`}
                    >
                        <span>{label}</span>
                    </button>
                );
            })}
        </div>
    );
}

export function WorkspaceTabs({
    tabs,
    activeId,
    onActivate,
    onClose,
}: {
    tabs: WorkspaceTab[];
    activeId: string;
    onActivate: (id: string) => void;
    onClose: (id: string) => void;
}) {
    const railRef = useRef<HTMLDivElement | null>(null);
    useEffect(() => {
        const rail = railRef.current;
        const active = Array.from(rail?.children || []).find(
            (element) => element.getAttribute('data-workspace-id') === activeId,
        ) as HTMLElement | undefined;
        if (rail && active) {
            const railBox = rail.getBoundingClientRect();
            const activeBox = active.getBoundingClientRect();
            if (activeBox.top < railBox.top) {
                rail.scrollTop += activeBox.top - railBox.top;
            } else if (activeBox.bottom > railBox.bottom) {
                rail.scrollTop += activeBox.bottom - railBox.bottom;
            }
        }
    }, [activeId, tabs]);
    return (
        <div className="shrink-0 border-b border-slate-700 bg-slate-900/80 px-2 py-1">
            <div ref={railRef} className="flex max-h-28 flex-wrap gap-2 overflow-y-auto pb-1">
                {tabs.map((tab) => (
                    <div
                        key={tab.id}
                        data-workspace-id={tab.id}
                        title={tab.title || 'Untitled'}
                        className={`group flex max-w-full shrink-0 items-center gap-2 rounded-lg border px-3 py-1.5 text-xs transition-colors ${
                            tab.id === activeId
                                ? 'border-cyan-500/50 bg-slate-800 text-slate-100'
                                : 'border-slate-700 bg-slate-900/70 text-slate-400 hover:border-slate-500 hover:text-slate-200'
                        }`}
                    >
                        <button type="button" onClick={() => onActivate(tab.id)} className="min-w-0 flex-1 text-left">
                            <div className="truncate font-medium">
                                {tab.title || 'Untitled'}
                                {tab.dirty ? ' *' : ''}
                            </div>
                        </button>
                        <button
                            type="button"
                            onClick={() => onClose(tab.id)}
                            className="rounded p-1 text-slate-500 transition-colors hover:bg-slate-700 hover:text-slate-200"
                            title="Close workspace"
                        >
                            ×
                        </button>
                    </div>
                ))}
            </div>
        </div>
    );
}

export function ExactRevisionBanner({
    hasIncompleteMolecularPair,
    exactMolecularLoading,
    exactMolecularError,
    selectedExactMolecularRevision,
    onOpenLatestEditable,
}: {
    hasIncompleteMolecularPair: boolean;
    exactMolecularLoading: boolean;
    exactMolecularError: string | null;
    selectedExactMolecularRevision: MolecularRevision | null;
    onOpenLatestEditable: () => void;
}) {
    return (
        <section
            className={`mx-3 mt-2 rounded-lg border px-3 py-3 text-xs ${selectedExactMolecularRevision
                ? 'border-amber-500/60 bg-amber-950/30'
                : exactMolecularError || hasIncompleteMolecularPair
                    ? 'border-red-700 bg-red-950/30'
                    : 'border-cyan-700 bg-cyan-950/30'
            }`}
            aria-label="Exact immutable molecular revision authority"
        >
            {hasIncompleteMolecularPair && (
                <div className="text-red-300">
                    A molecular revision ID cannot be reopened without molbio_sequence_id. No sequence ID was inferred.
                </div>
            )}
            {exactMolecularLoading && (
                <div className="text-cyan-200">Loading the requested immutable molecular revision…</div>
            )}
            {exactMolecularError && (
                <div className="text-red-300">Unable to open exact molecular revision: {exactMolecularError}</div>
            )}
            {selectedExactMolecularRevision && (
                <div className="space-y-3">
                    <div className="flex flex-wrap items-center justify-between gap-3">
                        <div>
                            <div className="font-semibold text-amber-200">
                                Viewing saved revision #{selectedExactMolecularRevision.revision_number} · Read-only
                            </div>
                            <div className="mt-1 text-slate-300">Changes are disabled until you open the latest editable version.</div>
                        </div>
                        <button
                            type="button"
                            onClick={onOpenLatestEditable}
                            className="rounded-md border border-cyan-600 bg-cyan-950/60 px-3 py-1.5 font-medium text-cyan-200 transition-colors hover:bg-cyan-900/60"
                        >
                            Open latest editable version
                        </button>
                    </div>
                    <details className="rounded border border-amber-800/60 bg-slate-950/50 px-3 py-2">
                        <summary className="cursor-pointer font-medium text-amber-200">Revision details</summary>
                        <dl className="mt-3 grid gap-x-4 gap-y-2 sm:grid-cols-2 xl:grid-cols-4">
                            <div><dt className="text-slate-500">Sequence ID</dt><dd className="break-all font-mono text-slate-200">{selectedExactMolecularRevision.sequence_id}</dd></div>
                            <div><dt className="text-slate-500">Revision ID</dt><dd className="break-all font-mono text-slate-200">{selectedExactMolecularRevision.revision_id}</dd></div>
                            <div><dt className="text-slate-500">Revision</dt><dd className="text-slate-200">#{selectedExactMolecularRevision.revision_number} · {selectedExactMolecularRevision.relation}</dd></div>
                            <div><dt className="text-slate-500">Created</dt><dd className="text-slate-200">{new Date(selectedExactMolecularRevision.created_at).toLocaleString()}</dd></div>
                            <div className="sm:col-span-2 xl:col-span-4"><dt className="text-slate-500">Content SHA-256</dt><dd className="break-all font-mono text-slate-200">{selectedExactMolecularRevision.content_sha256}</dd></div>
                            <div><dt className="text-slate-500">Change kind</dt><dd className="text-slate-200">{selectedExactMolecularRevision.change_kind.replace(/_/g, ' ')}</dd></div>
                            <div><dt className="text-slate-500">Parent revision</dt><dd className="break-all font-mono text-slate-200">{selectedExactMolecularRevision.parent_revision_id ?? 'root revision'}</dd></div>
                            <div><dt className="text-slate-500">Operation ID</dt><dd className="break-all font-mono text-slate-200">{selectedExactMolecularRevision.operation_id ?? 'none'}</dd></div>
                            <div><dt className="text-slate-500">Created by</dt><dd className="break-all text-slate-200">{selectedExactMolecularRevision.created_by ?? 'not recorded'}</dd></div>
                        </dl>
                        <pre className="mt-3 max-h-48 overflow-auto whitespace-pre-wrap break-all border-t border-amber-800/60 pt-3 text-[11px] text-slate-300">{JSON.stringify(selectedExactMolecularRevision.provenance, null, 2)}</pre>
                    </details>
                </div>
            )}
        </section>
    );
}

export function StaleEditConflictBanner({
    conflict,
    busy = false,
    onSaveCopy,
    onReloadLatest,
    onOverwrite,
    onDismiss,
}: {
    conflict: StaleSequenceConflict;
    busy?: boolean;
    onSaveCopy: () => void | Promise<unknown>;
    onReloadLatest: () => void | Promise<unknown>;
    onOverwrite: () => void | Promise<unknown>;
    onDismiss: () => void;
}) {
    return (
        <section
            role="alert"
            aria-label="Stale construct edit conflict"
            className="mx-3 mt-2 rounded-lg border border-amber-500/70 bg-amber-950/50 px-3 py-2.5 text-xs text-amber-100"
        >
            <div className="flex flex-wrap items-start justify-between gap-2">
                <div className="min-w-0 flex-1 space-y-1">
                    <div className="font-semibold text-amber-200">
                        Construct updated elsewhere — your local edits are preserved
                    </div>
                    <p className="text-amber-100/90">
                        {conflict.message}
                        {conflict.expectedVersion !== null && (
                            <> (loaded v{conflict.expectedVersion}, server is now v{conflict.currentVersion})</>
                        )}
                        {conflict.currentName ? ` · Server name: ${conflict.currentName}` : ''}
                    </p>
                </div>
                <button
                    type="button"
                    onClick={onDismiss}
                    disabled={busy}
                    className="rounded px-2 py-1 text-amber-200 hover:bg-amber-900/60 hover:text-white disabled:opacity-50"
                >
                    Dismiss
                </button>
            </div>
            <div className="mt-2 flex flex-wrap items-center gap-2">
                <button
                    type="button"
                    disabled={busy}
                    onClick={() => { void onSaveCopy(); }}
                    className="rounded border border-emerald-500/70 bg-emerald-950/60 px-2.5 py-1 font-medium text-emerald-200 hover:bg-emerald-900/60 disabled:opacity-50"
                >
                    Save as Copy
                </button>
                <button
                    type="button"
                    disabled={busy}
                    onClick={() => { void onReloadLatest(); }}
                    className="rounded border border-cyan-500/70 bg-cyan-950/60 px-2.5 py-1 font-medium text-cyan-200 hover:bg-cyan-900/60 disabled:opacity-50"
                >
                    Reload Latest
                </button>
                <button
                    type="button"
                    disabled={busy}
                    onClick={() => { void onOverwrite(); }}
                    className="rounded border border-red-500/70 bg-red-950/60 px-2.5 py-1 font-medium text-red-200 hover:bg-red-900/60 disabled:opacity-50"
                >
                    Overwrite Server
                </button>
            </div>
        </section>
    );
}

export function WorkspaceNoticeBanner({
    notice,
    onDismiss,
}: {
    notice: { tone: 'info' | 'warning' | 'error'; message: string };
    onDismiss: () => void;
}) {
    const toneClasses = notice.tone === 'error'
        ? 'border-red-700 bg-red-950/40 text-red-200'
        : notice.tone === 'warning'
            ? 'border-amber-700 bg-amber-950/40 text-amber-200'
            : 'border-cyan-700 bg-cyan-950/40 text-cyan-200';
    return (
        <div
            role={notice.tone === 'error' ? 'alert' : 'status'}
            className={`mx-3 mt-2 flex items-center justify-between gap-3 rounded border px-3 py-2 text-xs ${toneClasses}`}
        >
            <span>{notice.message}</span>
            <button type="button" onClick={onDismiss} className="shrink-0 underline hover:text-white">
                Dismiss
            </button>
        </div>
    );
}

export function SequencingResultsBanner({
    selectedSequenceId,
    selectedExactMolecularRevision,
    ngsWorkups,
    ngsWorkupStatus,
    hasNextPage,
    locationSearch,
    ngsHandoffHref,
    continuation,
    isDirty = false,
}: {
    selectedSequenceId: string;
    selectedExactMolecularRevision: MolecularRevision | null;
    ngsWorkups: NgsWorkupSummary[];
    ngsWorkupStatus: MobileMolBioWorkupStatus;
    hasNextPage: boolean;
    locationSearch: string;
    ngsHandoffHref: string;
    continuation: ReactNode;
    isDirty?: boolean;
}) {
    void selectedSequenceId;
    const hasHistory = ngsWorkups.length > 0 || ngsWorkupStatus !== 'ready' || hasNextPage;
    return (
        <section className={`mx-3 ${hasHistory ? 'mt-2 px-3 py-2' : 'mt-1 px-2.5 py-1'} rounded border border-slate-700 bg-slate-800/60 text-xs`} aria-label="Sequencing results">
            <div className="flex flex-wrap items-start justify-between gap-x-3 gap-y-1">
                {(ngsWorkups.length > 0 || ngsWorkupStatus !== 'ready' || hasNextPage) && (
                    <details className="min-w-0 flex-1">
                        <summary className="w-fit cursor-pointer font-medium text-slate-200">
                            Sequencing results · {ngsWorkups.length ? ngsWorkups.length : ngsWorkupStatus === 'loading' ? 'loading' : ngsWorkupStatus === 'unavailable' ? 'unavailable' : 'more history available'}
                        </summary>
                        {ngsWorkups.length === 0 ? (
                            <p className="mt-1 text-slate-400">
                                {ngsWorkupStatus === 'loading' ? 'Loading sequencing results…' : ngsWorkupStatus === 'unavailable' ? 'Sequencing results unavailable.' : 'No valid workups in the loaded page; older history remains.'}
                            </p>
                        ) : ngsWorkups.map((workup) => (
                            <div key={workup.job_id} className="mt-1 flex items-center justify-between text-slate-300">
                                <span>{workup.scientific_status} · {workup.revision_relation === 'current' ? 'current revision' : 'historical revision'} · {workup.manifest_available ? 'validated manifest' : 'evidence unavailable/review'}</span>
                                <a className="text-blue-300 hover:text-blue-200" href={ngsResultHref(workup.job_id, locationSearch)}>NGS Run Inspector</a>
                            </div>
                        ))}
                        {continuation}
                    </details>
                )}
                <div className="flex flex-wrap items-center gap-2">
                    {isDirty && !selectedExactMolecularRevision && (
                        <span className="text-amber-300">Unsaved edits (save first to compare latest)</span>
                    )}
                    <a className="text-blue-300 hover:text-blue-200" href={ngsHandoffHref}>
                        Compare in NGS ({selectedExactMolecularRevision ? 'this exact immutable revision' : 'current construct'})
                    </a>
                </div>
            </div>
        </section>
    );
}
