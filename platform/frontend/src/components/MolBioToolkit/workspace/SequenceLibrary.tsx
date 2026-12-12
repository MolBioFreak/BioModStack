import { useEffect, useState } from 'react';
import { Link } from 'react-router-dom';
import { DeleteSequenceAction } from '../DeleteSequenceAction';
import type { NucleotideSequenceListItem, SequenceData } from '../types';
import { sequenceUnitLabel } from '../utils/nucleotides';

interface SequenceLibraryProps {
    mobile?: boolean;
    sequences: NucleotideSequenceListItem[];
    demos: SequenceData[];
    demoLoading: boolean;
    onDemoIntent?: () => void;
    selectedId: string | null;
    onSelect: (sequence: NucleotideSequenceListItem) => void;
    onRefresh: () => void;
    onLoadDemo: (demo: SequenceData) => void;
    loading: boolean;
    width: number;
    projectScoped: boolean;
    showAllConstructs: boolean;
    onToggleAllConstructs: () => void;
    onDeleted?: (sequenceId: string) => void;
    onAlign?: (sequences: NucleotideSequenceListItem[]) => void;
    alignmentBusy?: boolean;
    alignmentError?: string;
    shelfSourceValue?: string;
    activeProjectId?: string | null;
    projectOptions?: Array<{ id: string; name: string }>;
    onShelfSourceChange?: (nextValue: string) => void;
}

export function SequenceLibrary({
    mobile = false,
    sequences,
    demos,
    demoLoading,
    onDemoIntent,
    selectedId,
    onSelect,
    onRefresh,
    onLoadDemo,
    loading,
    width,
    projectScoped,
    showAllConstructs,
    onToggleAllConstructs,
    onDeleted,
    onAlign,
    alignmentBusy = false,
    alignmentError,
    shelfSourceValue,
    activeProjectId,
    projectOptions = [],
    onShelfSourceChange,
}: SequenceLibraryProps) {
    const [showDemos, setShowDemos] = useState(false);
    const [alignmentSelection, setAlignmentSelection] = useState<string[]>([]);
    const alignmentKey = (sequence: NucleotideSequenceListItem) => JSON.stringify([sequence.id, sequence.revision_id ?? null]);
    const alignmentSequences = sequences.filter(sequence => alignmentSelection.includes(alignmentKey(sequence)));
    const mixedMolecules = new Set(alignmentSequences.map(sequence => sequence.sequence_type)).size > 1;
    useEffect(() => {
        const available = new Set(sequences.map(alignmentKey));
        setAlignmentSelection(previous => previous.filter(key => available.has(key)));
    }, [sequences]);

    return (
        <div
            data-molbio-construct-library={mobile ? 'true' : undefined}
            className={mobile
                ? 'sequence-library flex h-full min-h-0 w-full flex-col overflow-hidden border-r border-slate-700 bg-slate-900'
                : 'sequence-library flex flex-shrink-0 flex-col overflow-hidden border-r border-slate-700 bg-slate-900'}
            style={{ width: mobile ? '100%' : `${width}px` }}
        >
            <div className="flex items-center justify-between p-3 border-b border-slate-700">
                <div className="min-w-0">
                    <h3 className="font-semibold text-slate-200">DNA Sequence Shelf</h3>
                    <p className="text-xs text-slate-300">
                        {shelfSourceValue === 'all'
                            ? 'All saved DNA/RNA sequences'
                            : (projectScoped && !showAllConstructs)
                                ? 'Sequences in this Project'
                                : 'Open and recent unassigned DNA sequences'}
                    </p>
                    {activeProjectId && (
                        <Link
                            to={`/projects/${encodeURIComponent(activeProjectId)}`}
                            className="mt-1 inline-flex items-center text-xs font-semibold text-cyan-300 hover:underline"
                        >
                            ← Back to project
                        </Link>
                    )}
                </div>
                <button
                    onClick={onRefresh}
                    disabled={loading}
                    data-molbio-mobile-touch-target={mobile ? 'true' : undefined}
                    className={mobile
                        ? 'inline-flex min-h-12 min-w-12 items-center justify-center rounded transition-colors hover:bg-slate-700 disabled:opacity-50'
                        : 'rounded p-1.5 transition-colors hover:bg-slate-700 disabled:opacity-50'}
                    title="Refresh recent constructs"
                >
                    <svg className={`w-4 h-4 text-slate-400 ${loading ? 'animate-spin' : ''}`} fill="none" stroke="currentColor" viewBox="0 0 24 24">
                        <path strokeLinecap="round" strokeLinejoin="round" strokeWidth={2} d="M4 4v5h.582m15.356 2A8.001 8.001 0 004.582 9m0 0H9m11 11v-5h-.581m0 0a8.003 8.003 0 01-15.357-2m15.357 2H15" />
                    </svg>
                </button>
            </div>
            {onShelfSourceChange ? (
                <div className="border-b border-slate-700 px-3 py-2.5">
                    <label className="block text-xs font-semibold text-slate-300">
                        Sequences from
                        <select
                            aria-label="Sequences from"
                            value={shelfSourceValue ?? 'unassigned'}
                            onChange={(event) => onShelfSourceChange(event.target.value)}
                            className="mt-1 w-full rounded border border-slate-600 bg-slate-950 px-2 py-1.5 text-xs text-slate-100 focus:border-cyan-400 focus:outline-none"
                        >
                            <option value="unassigned">Unassigned</option>
                            <option value="all">All sequences</option>
                            {projectOptions.length > 0 && (
                                <optgroup label="Projects">
                                    {projectOptions.map((project) => (
                                        <option key={project.id} value={`project:${project.id}`}>
                                            {project.name}
                                        </option>
                                    ))}
                                </optgroup>
                            )}
                        </select>
                    </label>
                </div>
            ) : (
                projectScoped && (
                    <button type="button" onClick={onToggleAllConstructs} className="border-b border-slate-700 px-3 py-2 text-left text-xs font-semibold text-cyan-300 hover:bg-slate-800">
                        {showAllConstructs ? 'Show Project DNA sequences' : 'Unassigned DNA sequences'}
                    </button>
                )
            )}
            {onAlign && (
                <div className="border-b border-[var(--border-primary)] p-3 text-xs text-[var(--text-secondary)]">
                    <button
                        type="button"
                        disabled={alignmentBusy || alignmentSequences.length < 2 || mixedMolecules}
                        className="w-full rounded border border-[var(--border-primary)] bg-[var(--bg-tertiary)] px-3 py-2 font-semibold text-[var(--text-primary)] disabled:opacity-50"
                        onClick={() => onAlign(alignmentSequences)}
                    >
                        {alignmentBusy ? 'Preparing alignment…' : `Align selected (${alignmentSequences.length})`}
                    </button>
                    <p className="mt-1">Select two or more saved sequences.</p>
                    {mixedMolecules && <p role="alert">Select DNA together, or RNA together.</p>}
                    {alignmentError && <p role="alert">{alignmentError}</p>}
                </div>
            )}

            <div data-molbio-scroll-region="construct-shelf" className="flex-1 min-h-0 overflow-y-auto overscroll-contain">
                {(!projectScoped || showAllConstructs) && (
                    <div className="border-b border-slate-700">
                        <button
                            onClick={() => { if (!showDemos) onDemoIntent?.(); setShowDemos(!showDemos); }}
                            data-molbio-mobile-touch-target={mobile ? 'true' : undefined}
                            className={`flex w-full items-center justify-between p-2 text-xs text-slate-400 hover:bg-slate-800 ${mobile ? 'min-h-12' : ''}`}
                        >
                            <span>Demo Plasmids ({demoLoading ? '…' : demos.length})</span>
                            <svg className={`w-3 h-3 transition-transform ${showDemos ? 'rotate-180' : ''}`} fill="none" stroke="currentColor" viewBox="0 0 24 24">
                                <path strokeLinecap="round" strokeLinejoin="round" strokeWidth={2} d="M19 9l-7 7-7-7" />
                            </svg>
                        </button>
                        {showDemos && (
                            <div className="bg-slate-800/50">
                                {demoLoading ? (
                                    <div className="px-4 py-3 text-xs text-slate-500">Loading demo dataset…</div>
                                ) : demos.map((demo, i) => (
                                    <button
                                        key={i}
                                        onClick={() => onLoadDemo(demo)}
                                        data-molbio-mobile-touch-target={mobile ? 'true' : undefined}
                                        className={`w-full p-2 pl-4 text-left text-sm text-slate-300 transition-colors hover:bg-slate-700 ${mobile ? 'min-h-12' : ''}`}
                                    >
                                        <span className="mr-2">{demo.circular ? '○' : '─'}</span>
                                        {demo.name}
                                    </button>
                                ))}
                            </div>
                        )}
                    </div>
                )}

                <div className="border-b border-slate-700 px-3 py-2 text-xs font-semibold text-slate-300">
                    {shelfSourceValue === 'all'
                        ? `All sequences (${sequences.length})`
                        : (projectScoped && !showAllConstructs)
                            ? `Project DNA sequences (${sequences.length})`
                            : `Unassigned DNA sequences (${sequences.length})`}
                </div>

                {sequences.length === 0 ? (
                    <div className="p-4 text-center text-slate-500 text-sm">
                        <p>{projectScoped && !showAllConstructs ? 'No DNA sequences in this Project' : 'No unassigned DNA sequences'}</p>
                        <p className="mt-1 text-xs">Use Acquire in the sequence toolbar to search or create one</p>
                    </div>
                ) : (
                    sequences.map((seq) => (
                        <div key={seq.id} className="border-b border-[var(--border-primary)]">
                            <div className="flex items-start">
                                {onAlign && (
                                    <label className={`flex shrink-0 items-center justify-center ${mobile ? 'min-h-12 min-w-12' : 'px-2 py-4'}`}>
                                        <input
                                            type="checkbox"
                                            aria-label={`Select ${seq.name} for alignment`}
                                            disabled={alignmentBusy}
                                            checked={alignmentSelection.includes(alignmentKey(seq))}
                                            onChange={event => {
                                                const key = alignmentKey(seq);
                                                setAlignmentSelection(previous => event.target.checked ? [...previous.filter(value => value !== key), key] : previous.filter(value => value !== key));
                                            }}
                                        />
                                    </label>
                                )}
                                <button
                                    onClick={() => onSelect(seq)}
                                    data-molbio-mobile-touch-target={mobile ? 'true' : undefined}
                                    className={`min-w-0 flex-1 border-b border-slate-800 p-3 text-left transition-colors hover:bg-slate-800 ${mobile ? 'min-h-12' : ''} ${selectedId === seq.id ? 'bg-slate-700' : ''}`}
                                >
                                    <div className="line-clamp-2 break-words font-medium text-slate-200" title={seq.name}>{seq.name}</div>
                                    <div className="flex items-center gap-2 mt-1 text-xs text-slate-400">
                                        <span>{seq.length.toLocaleString()} {sequenceUnitLabel(seq.sequence_type === 'rna' ? 'rna' : 'dna')}</span>
                                        <span>•</span>
                                        <span className="uppercase">{seq.sequence_type}</span>
                                        {seq.is_circular && (
                                            <>
                                                <span>•</span>
                                                <span className="text-emerald-400">○</span>
                                            </>
                                        )}
                                    </div>
                                    <div className="mt-1 text-[11px] text-slate-500">
                                        {seq.feature_count} features{seq.updated_at ? ` • ${new Date(seq.updated_at).toLocaleDateString()}` : ''}
                                    </div>
                                </button>
                            </div>
                            {seq.entity_kind !== 'molecular_revision' && (
                                <div className="px-3 pb-2">
                                    <DeleteSequenceAction mobile={mobile} sequenceId={seq.id} name={seq.name} onDeleted={() => { onDeleted?.(seq.id); onRefresh(); }} />
                                </div>
                            )}
                        </div>
                    ))
                )}
            </div>
        </div>
    );
}
