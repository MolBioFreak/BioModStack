import { useState } from 'react';
import { FragmentChooser } from '../../FragmentChooser';
import {
    endOperations,
    type AssemblyFragmentEnd,
    type AssemblyFragmentInput,
    type EndOperationName,
    type EndOperationRequest,
    type EndOperationResponse,
} from '../../../../lib/api';
import {
    END_OPERATIONS,
    nextFragmentId,
    type AssemblyMode,
    type GibsonWorkflow,
} from './assemblyHelpers';

export function EndEditor({
    label,
    value,
    disabled,
    onChange,
}: {
    label: string;
    value?: AssemblyFragmentEnd;
    disabled?: boolean;
    onChange: (next?: AssemblyFragmentEnd) => void;
}) {
    if (disabled) {
        return (
            <div className="space-y-1">
                <div className="text-[11px] uppercase tracking-[0.12em] text-slate-500">{label}</div>
                <div className="rounded border border-slate-800 bg-slate-950/70 px-2 py-1.5 text-xs text-slate-500">
                    Overlap-driven
                </div>
            </div>
        );
    }

    const current: AssemblyFragmentEnd = value || { type: 'blunt', overhang: '' };
    return (
        <div className="space-y-1">
            <div className="text-[11px] uppercase tracking-[0.12em] text-slate-500">{label}</div>
            <div className="grid grid-cols-[minmax(0,1fr)_minmax(0,1fr)] gap-2">
                <select
                    value={current.type}
                    onChange={(event) => onChange({ ...current, type: event.target.value as AssemblyFragmentEnd['type'] })}
                    className="min-w-0 w-full rounded border border-slate-600 bg-slate-800 px-2 py-1.5 text-xs"
                >
                    <option value="blunt">Blunt</option>
                    <option value="sticky_5">5' sticky</option>
                    <option value="sticky_3">3' sticky</option>
                </select>
                <input
                    value={current.overhang || ''}
                    disabled={current.type === 'blunt'}
                    onChange={(event) => onChange({ ...current, overhang: event.target.value.toUpperCase().replace(/[^A-Z]/g, '') })}
                    placeholder={current.type === 'blunt' ? 'No overhang' : 'Overhang 5′→3′'}
                    className="min-w-0 w-full rounded border border-slate-600 bg-slate-800 px-2 py-1.5 text-xs disabled:opacity-50"
                />
                <select
                    aria-label={`${label} notation`}
                    value={current.protruding_strand || ''}
                    className="col-span-full min-w-0 w-full rounded border border-slate-600 bg-slate-800 px-2 py-1.5 text-xs"
                    disabled={current.type === 'blunt'}
                    onChange={(event) => onChange({ ...current, protruding_strand: (event.target.value || null) as AssemblyFragmentEnd['protruding_strand'] })}
                >
                    <option value="">Historical / unspecified</option>
                    <option value="top">Physical top strand 5′→3′</option>
                    <option value="bottom">Physical bottom strand 5′→3′</option>
                </select>
            </div>
        </div>
    );
}

export function EndOperations({
    fragment,
    onApplied,
}: {
    fragment: AssemblyFragmentInput;
    onApplied: (child: AssemblyFragmentInput) => void;
}) {
    const [operation, setOperation] = useState<EndOperationName>('fill_in');
    const [end, setEnd] = useState<'left' | 'right' | 'both'>('both');
    const [state, setState] = useState<{ pending?: 'preview' | 'apply'; preview?: EndOperationResponse; error?: string }>({});
    // A retained child carries its revision id in metadata (chooser / saved digest); anything else goes inline.
    const revisionId = [fragment.metadata?.revision_id, (fragment.metadata?.saved_digest_child as { revision_id?: unknown } | undefined)?.revision_id].find((value): value is string => typeof value === 'string');
    const source = (): EndOperationRequest['source'] => revisionId
        ? { kind: 'molecular_revision', revision_id: revisionId }
        : { kind: 'inline', name: fragment.name, sequence: fragment.sequence, left_end: fragment.left_end ?? null, right_end: fragment.right_end ?? null, features: fragment.features ?? null };
    const run = async (mode: 'preview' | 'apply') => {
        setState((current) => ({ ...current, pending: mode, error: undefined }));
        try {
            const response = (await endOperations(mode, { source: source(), operation, end, new_name: `${fragment.name} ${operation.replace(/_/g, ' ')}` })).data;
            if (mode === 'preview') { setState({ preview: response }); return; }
            onApplied({
                id: nextFragmentId(), name: `${fragment.name} ${operation.replace(/_/g, ' ')}`, sequence: response.sequence, orientation: 'forward', circular: false,
                role: fragment.role, left_end: response.left_end, right_end: response.right_end, features: response.features,
                ...(response.document_id ? { source_sequence_id: response.document_id, source_revision: 1, source_name: fragment.name, source_start: 0, source_end: response.sequence.length } : {}),
                metadata: { ...(response.revision_id ? { revision_id: response.revision_id } : {}), retained_ends: true },
            });
            setState({});
        } catch (error: UntypedApiValue) {
            setState({ error: error?.response?.data?.detail || error?.message || 'End operation failed' });
        }
    };
    return (
        <details className="rounded border border-slate-800 bg-slate-950/60 p-2" data-end-operations={fragment.id}>
            <summary className="cursor-pointer text-xs text-slate-300">End operations</summary>
            <div className="mt-2 flex flex-wrap items-center gap-2 text-xs">
                <select aria-label="End operation" value={operation} onChange={(event) => { setOperation(event.target.value as EndOperationName); setState({}); }} className="rounded border border-slate-600 bg-slate-800 px-2 py-1">
                    {END_OPERATIONS.map(([value, label]) => <option key={value} value={value}>{label}</option>)}
                </select>
                <select aria-label="End" value={end} onChange={(event) => { setEnd(event.target.value as typeof end); setState({}); }} className="rounded border border-slate-600 bg-slate-800 px-2 py-1">
                    <option value="both">Both ends</option><option value="left">Left end</option><option value="right">Right end</option>
                </select>
                <button type="button" onClick={() => void run('preview')} disabled={Boolean(state.pending)} className="rounded bg-slate-800 px-2 py-1">{state.pending === 'preview' ? 'Previewing…' : 'Preview'}</button>
                <button type="button" onClick={() => void run('apply')} disabled={Boolean(state.pending) || !state.preview} className="rounded bg-emerald-700 px-2 py-1 disabled:opacity-40">{state.pending === 'apply' ? 'Applying…' : 'Apply'}</button>
            </div>
            {state.preview && <div className="mt-2 space-y-1 text-xs text-slate-300" data-end-operation-preview="true">
                <div>{state.preview.sequence.length.toLocaleString()} nt · +{state.preview.changed.bases_added} / −{state.preview.changed.bases_removed} bases</div>
                {state.preview.notes.map((note) => <div key={note} className="text-amber-300">{note}</div>)}
            </div>}
            {state.error && <div role="alert" className="mt-2 text-xs text-red-300">{state.error}</div>}
        </details>
    );
}

export function AssemblyFragmentAddBar({
    hasActiveSelection,
    pasteName,
    pasteSequence,
    onPasteNameChange,
    onPasteSequenceChange,
    onAddWholeConstruct,
    onAddSelection,
    onPickSavedFragment,
    onAddPastedFragment,
}: {
    hasActiveSelection: boolean;
    pasteName: string;
    pasteSequence: string;
    onPasteNameChange: (value: string) => void;
    onPasteSequenceChange: (value: string) => void;
    onAddWholeConstruct: () => void;
    onAddSelection: () => void;
    onPickSavedFragment: (item: Parameters<typeof FragmentChooser>[0]['onPick'] extends (arg: infer T) => void ? T : never) => void;
    onAddPastedFragment: () => void;
}) {
    return (
        <div className="space-y-3 rounded-xl border border-slate-700 bg-slate-900/50 p-3">
            <div className="flex flex-wrap gap-2">
                <button
                    type="button"
                    onClick={onAddWholeConstruct}
                    className="rounded-lg bg-slate-800 px-3 py-2 text-xs text-slate-200 transition-colors hover:bg-slate-700"
                >
                    Add whole construct
                </button>
                <button
                    type="button"
                    onClick={onAddSelection}
                    disabled={!hasActiveSelection}
                    className="rounded-lg bg-slate-800 px-3 py-2 text-xs text-slate-200 transition-colors hover:bg-slate-700 disabled:opacity-50"
                >
                    Add selection
                </button>
                <FragmentChooser label="Add saved fragment" onPick={onPickSavedFragment} />
            </div>

            <div className="grid gap-2 sm:grid-cols-[minmax(0,0.9fr)_minmax(0,1.4fr)_auto]">
                <input
                    value={pasteName}
                    onChange={(event) => onPasteNameChange(event.target.value)}
                    placeholder="Fragment name"
                    className="rounded border border-slate-600 bg-slate-800 px-2 py-1.5 text-xs"
                />
                <input
                    value={pasteSequence}
                    onChange={(event) => onPasteSequenceChange(event.target.value)}
                    placeholder="Paste fragment sequence"
                    className="rounded border border-slate-600 bg-slate-800 px-2 py-1.5 text-xs font-mono"
                />
                <button
                    type="button"
                    onClick={onAddPastedFragment}
                    className="rounded-lg bg-cyan-600 px-3 py-1.5 text-xs font-medium text-white transition-colors hover:bg-cyan-500"
                >
                    Add pasted
                </button>
            </div>
        </div>
    );
}

export function AssemblyFragmentList({
    fragments,
    mode,
    gibsonWorkflow,
    gibsonPreparations,
    onMoveFragment,
    onRemoveFragment,
    onUpdateFragment,
    onPreparationChange,
    onAppendEndOperationChild,
}: {
    fragments: AssemblyFragmentInput[];
    mode: AssemblyMode;
    gibsonWorkflow: GibsonWorkflow;
    gibsonPreparations: Record<string, 'pcr' | 'ready_linear'>;
    onMoveFragment: (index: number, direction: -1 | 1) => void;
    onRemoveFragment: (fragmentId: string) => void;
    onUpdateFragment: (fragmentId: string, patch: Partial<AssemblyFragmentInput>) => void;
    onPreparationChange: (fragmentId: string, preparation: 'pcr' | 'ready_linear') => void;
    onAppendEndOperationChild: (child: AssemblyFragmentInput) => void;
}) {
    return (
        <div className="space-y-3">
            {fragments.length === 0 ? (
                <div className="rounded-xl border border-dashed border-slate-700 bg-slate-900/40 px-3 py-4 text-xs text-slate-500">
                    No fragments in the basket yet.
                </div>
            ) : fragments.map((fragment, index) => (
                <div key={fragment.id} className="space-y-3 rounded-xl border border-slate-700 bg-slate-900/50 p-3">
                    <div className="flex flex-wrap items-center justify-between gap-3">
                        <div className="min-w-0">
                            <div className="font-medium text-slate-100">{fragment.name}</div>
                            <div className="mt-1 text-xs text-slate-500">
                                {fragment.sequence.length.toLocaleString()} nt
                                {fragment.role ? ` • ${fragment.role}` : ''}
                                {fragment.source_name ? ` • ${fragment.source_name}` : ''}
                            </div>
                        </div>
                        <div className="flex items-center gap-1">
                            <button
                                type="button"
                                onClick={() => onMoveFragment(index, -1)}
                                disabled={index === 0}
                                className="rounded px-2 py-1 text-xs text-slate-400 hover:bg-slate-800 disabled:opacity-30"
                                aria-label={`Move ${fragment.name} up`}
                            >
                                Move up
                            </button>
                            <button
                                type="button"
                                onClick={() => onMoveFragment(index, 1)}
                                disabled={index === fragments.length - 1}
                                className="rounded px-2 py-1 text-xs text-slate-400 hover:bg-slate-800 disabled:opacity-30"
                                aria-label={`Move ${fragment.name} down`}
                            >
                                Move down
                            </button>
                            <button
                                type="button"
                                onClick={() => onRemoveFragment(fragment.id)}
                                className="rounded px-2 py-1 text-xs text-red-300 transition-colors hover:bg-red-500/10"
                            >
                                Remove
                            </button>
                        </div>
                    </div>

                    {mode === 'gibson' && gibsonWorkflow === 'plan' && (
                        <details className="rounded border border-slate-800 bg-slate-950/60 p-2">
                            <summary className="cursor-pointer text-xs text-cyan-200">Exact purchase sequence and source-core interval</summary>
                            <div className="mt-2 text-[11px] text-slate-400">
                                Core {String(fragment.metadata?.source_core_start ?? '?')}–{String(fragment.metadata?.source_core_end ?? '?')} • terminal overlap {String(fragment.metadata?.terminal_overlap_length ?? '?')} nt
                            </div>
                            <code className="mt-2 block max-h-32 overflow-auto break-all text-[10px] leading-4 text-slate-300">{fragment.sequence}</code>
                        </details>
                    )}

                    <div className="grid gap-2 sm:grid-cols-[minmax(0,0.8fr)_120px_120px]">
                        <input
                            value={fragment.name}
                            onChange={(event) => onUpdateFragment(fragment.id, { name: event.target.value })}
                            className="rounded border border-slate-600 bg-slate-800 px-2 py-1.5 text-xs"
                        />
                        <select
                            value={fragment.role || (index === 0 ? 'vector' : 'insert')}
                            onChange={(event) => onUpdateFragment(fragment.id, { role: event.target.value })}
                            className="rounded border border-slate-600 bg-slate-800 px-2 py-1.5 text-xs"
                        >
                            <option value="vector">Vector</option>
                            <option value="insert">Insert</option>
                            <option value="fragment">Fragment</option>
                        </select>
                        <select
                            value={fragment.orientation || 'forward'}
                            onChange={(event) => onUpdateFragment(fragment.id, { orientation: event.target.value as 'forward' | 'reverse' })}
                            className="rounded border border-slate-600 bg-slate-800 px-2 py-1.5 text-xs"
                        >
                            <option value="forward">Forward</option>
                            <option value="reverse">Reverse</option>
                        </select>
                    </div>

                    {mode === 'gibson' && gibsonWorkflow === 'design' && (
                        <label className="block space-y-1">
                            <span className="text-[11px] uppercase tracking-[0.12em] text-slate-500">Preparation</span>
                            <select
                                value={gibsonPreparations[fragment.id] || 'pcr'}
                                onChange={(event) => onPreparationChange(fragment.id, event.target.value as 'pcr' | 'ready_linear')}
                                className="w-full rounded border border-slate-600 bg-slate-800 px-2 py-1.5 text-xs"
                            >
                                <option value="pcr">PCR — design primers and overlap tails</option>
                                <option value="ready_linear">Ready linear DNA — no primers</option>
                            </select>
                        </label>
                    )}

                    {mode !== 'gibson' && <EndOperations fragment={fragment} onApplied={onAppendEndOperationChild} />}
                    {mode !== 'gibson' && <p className="text-xs text-slate-400">Physical ends: enter each protruding strand 5′→3′; fragment sequence is the original top strand 5′→3′. Reverse rotates the duplex. Historical notation retains legacy behavior.</p>}
                    <div className="grid grid-cols-[repeat(auto-fit,minmax(min(100%,260px),1fr))] gap-3">
                        <EndEditor
                            label="Left end"
                            value={fragment.left_end || undefined}
                            disabled={mode === 'gibson'}
                            onChange={(value) => onUpdateFragment(fragment.id, { left_end: value })}
                        />
                        <EndEditor
                            label="Right end"
                            value={fragment.right_end || undefined}
                            disabled={mode === 'gibson'}
                            onChange={(value) => onUpdateFragment(fragment.id, { right_end: value })}
                        />
                    </div>
                </div>
            ))}
        </div>
    );
}
