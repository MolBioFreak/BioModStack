import type { PrimerQcResponse, PrimerTmOptionsResponse, PrimerTmResult, PrimerTmSettings } from '../../../../lib/api';
import type { Primer } from '../../types';
import { calculateGcPercent, inferSequenceTypeFromSequence, sequenceUnitLabel, type resolvePrimerBindings } from '../../utils/nucleotides';

type PrimerBindingSite = ReturnType<typeof resolvePrimerBindings>[number];
import { PrimerDuplexTm } from './PrimerSharedControls';
import { formatTm, type SelectedRegionInfo, type SelectionPrimerDraft } from './primerHelpers';

export function PrimerSequenceTab({
    selectedRegion,
    unitLabel,
    newPrimerName,
    newPrimerSeq,
    isReverse,
    saveToLibrary,
    cleanedDraftPrimer,
    draftBinding,
    draftTmLabel,
    draftTmLoading,
    draftTmResult,
    draftTmWarnings,
    draftQc,
    qcRequestProfile,
    selectionPrimerDraft,
    tmSettings,
    primers,
    hoveredPrimerId,
    addingPrimer = false,
    onSelectionAsPrimer,
    onNewPrimerNameChange,
    onNewPrimerSeqChange,
    onIsReverseChange,
    onSaveToLibraryChange,
    onAddPrimer,
    onHighlightPrimer,
    onHoverPrimer,
    onRemovePrimer,
}: {
    selectedRegion: SelectedRegionInfo | null;
    unitLabel: string;
    newPrimerName: string;
    newPrimerSeq: string;
    isReverse: boolean;
    saveToLibrary: boolean;
    cleanedDraftPrimer: string;
    draftBinding: PrimerBindingSite | null;
    draftTmLabel: string;
    draftTmLoading: boolean;
    draftTmResult: PrimerTmResult | null;
    draftTmWarnings: string[];
    draftQc: PrimerQcResponse['primers'][number]['qc'] | null;
    qcRequestProfile: PrimerTmOptionsResponse['qc_profile'] | undefined;
    selectionPrimerDraft: SelectionPrimerDraft | null;
    tmSettings: PrimerTmSettings;
    primers: Primer[];
    hoveredPrimerId: string | null;
    addingPrimer?: boolean;
    onSelectionAsPrimer: (reverse: boolean) => void;
    onNewPrimerNameChange: (value: string) => void;
    onNewPrimerSeqChange: (value: string) => void;
    onIsReverseChange: (value: boolean) => void;
    onSaveToLibraryChange: (value: boolean) => void;
    onAddPrimer: () => void;
    onHighlightPrimer: (primer: Primer | null) => void;
    onHoverPrimer: (primerId: string | null) => void;
    onRemovePrimer: (primerId: string) => void;
}) {
    return (
        <>
            {selectedRegion && (
                <div className="p-3 bg-slate-700/50 rounded space-y-2">
                    <div className="text-sm text-slate-300">
                        Selected: {selectedRegion.coordinateLabel} ({selectedRegion.length} {unitLabel})
                    </div>
                    <div className="font-mono text-xs text-slate-400 truncate">
                        {selectedRegion.sequence.slice(0, 50)}{selectedRegion.length > 50 ? '...' : ''}
                    </div>
                    <div className="flex gap-2">
                        <button
                            onClick={() => onSelectionAsPrimer(false)}
                            className="flex-1 px-2 py-1 bg-emerald-700 hover:bg-emerald-600 rounded text-xs transition-colors"
                        >
                            Use as Forward
                        </button>
                        <button
                            onClick={() => onSelectionAsPrimer(true)}
                            className="flex-1 px-2 py-1 bg-red-700 hover:bg-red-600 rounded text-xs transition-colors"
                        >
                            Use as Reverse
                        </button>
                    </div>
                </div>
            )}

            <div className="space-y-2 p-3 bg-slate-800 rounded border border-slate-700">
                <div className="text-sm font-medium text-slate-300">Add Primer</div>
                <input
                    type="text"
                    value={newPrimerName}
                    onChange={(event) => onNewPrimerNameChange(event.target.value)}
                    placeholder="Primer name"
                    className="w-full px-2 py-1 bg-slate-700 border border-slate-600 rounded text-sm focus:border-blue-500 focus:outline-none"
                />
                <input
                    type="text"
                    value={newPrimerSeq}
                    onChange={(event) => onNewPrimerSeqChange(event.target.value.toUpperCase())}
                    placeholder="Sequence (5'→3')"
                    className="w-full px-2 py-1 bg-slate-700 border border-slate-600 rounded text-sm font-mono focus:border-blue-500 focus:outline-none"
                />
                <div className="flex items-center gap-4 flex-wrap">
                    <label className="flex items-center gap-1 text-sm text-slate-400">
                        <input
                            type="checkbox"
                            checked={isReverse}
                            onChange={(event) => onIsReverseChange(event.target.checked)}
                            className="w-3 h-3"
                        />
                        Reverse
                    </label>
                    <label className="flex items-center gap-1 text-sm text-slate-400">
                        <input
                            type="checkbox"
                            checked={saveToLibrary}
                            onChange={(event) => onSaveToLibraryChange(event.target.checked)}
                            className="w-3 h-3"
                        />
                        Save to library
                    </label>
                </div>

                {newPrimerSeq && !qcRequestProfile && <p role="status" className="text-xs text-amber-300">Primer QC is waiting for model settings from the server.</p>}
                {newPrimerSeq && (
                    <div className="rounded border border-slate-700 bg-slate-900/40 px-3 py-2 text-xs text-slate-400 space-y-1">
                        <div className="flex flex-wrap items-center gap-3">
                            <span>{cleanedDraftPrimer.length} {sequenceUnitLabel(inferSequenceTypeFromSequence(cleanedDraftPrimer || 'A'))}</span>
                            <span className="text-emerald-300">
                                {draftTmLabel}: {draftTmLoading ? 'Calculating...' : formatTm(draftTmResult)}
                            </span>
                            <span>GC: {calculateGcPercent(cleanedDraftPrimer)}%{/[^ACGTU]/.test(cleanedDraftPrimer) ? ' (IUPAC estimate)' : ''}</span>
                        </div>
                        {selectionPrimerDraft ? (
                            <div className="text-emerald-400">
                                Pinned to selected locus {selectionPrimerDraft.snapshot.coordinateLabel}
                            </div>
                        ) : draftBinding ? (
                            <div className="text-emerald-400">
                                Anneals @ {draftBinding.start + 1}
                                {draftBinding.overhangLength > 0 ? ` with ${draftBinding.overhangLength} ${unitLabel} 5′ overhang` : ''}
                            </div>
                        ) : (
                            <div className="text-yellow-300">
                                No annealing site detected on the current construct.
                            </div>
                        )}
                        {draftTmWarnings.map((warning) => (
                            <div key={warning} className="text-yellow-300">{warning}</div>
                        ))}
                        {draftQc && qcRequestProfile && (
                            <div className="border-t border-slate-800 pt-2 text-slate-400">
                                Exact-match QC • self {draftQc.max_self_complement ?? 'unavailable'} • 3′ self {draftQc.three_prime_self_complement ?? 'unavailable'} • hairpin {draftQc.max_hairpin_stem ?? 'unavailable'}
                                {draftQc.binding_site_count != null ? ` • sites ${draftQc.binding_site_count}` : ''}
                            </div>
                        )}
                        {qcRequestProfile && draftQc?.warnings.map((warning) => (
                            <div key={warning} className="text-amber-300">{warning}</div>
                        ))}
                    </div>
                )}

                <PrimerDuplexTm sequence={cleanedDraftPrimer} settings={tmSettings} />

                <button
                    type="button"
                    onClick={onAddPrimer}
                    disabled={addingPrimer || !newPrimerSeq || newPrimerSeq.length < 10}
                    className="w-full py-1.5 bg-blue-600 hover:bg-blue-500 disabled:bg-slate-600 disabled:cursor-not-allowed rounded text-sm transition-colors"
                >
                    {addingPrimer ? 'Adding…' : 'Add Primer'}
                </button>
            </div>

            <div className="space-y-1">
                <div className="flex items-center justify-between text-sm text-slate-400 mb-2">
                    <span>Sequence Primers ({primers.length})</span>
                    <button onClick={() => onHighlightPrimer(null)} className="text-xs text-blue-400 hover:text-blue-300">Show all</button>
                </div>
                {primers.length === 0 ? (
                    <div className="text-center text-slate-500 text-sm py-4">No primers added yet</div>
                ) : (
                    <div className="space-y-1 max-h-48 overflow-y-auto">
                        {primers.map((primer) => (
                            <div
                                key={primer.id}
                                className={`flex items-center justify-between p-2 rounded transition-colors ${hoveredPrimerId === primer.id ? 'bg-slate-600' : 'bg-slate-700/50'}`}
                                onMouseEnter={() => { onHoverPrimer(primer.id); onHighlightPrimer(primer); }}
                                onMouseLeave={() => { onHoverPrimer(null); onHighlightPrimer(null); }}
                            >
                                <div className="flex-1 min-w-0">
                                    <div className="flex items-center gap-2">
                                        <span className={`w-2 h-2 rounded-full ${primer.strand === 1 ? 'bg-emerald-500' : 'bg-red-500'}`} />
                                        <span className="text-sm text-slate-200 truncate">{primer.name}</span>
                                    </div>
                                    <div className="text-xs text-slate-400 mt-0.5">
                                        {primer.sequence.length} {sequenceUnitLabel(primer.sequenceType || inferSequenceTypeFromSequence(primer.sequence))} • Tm: {primer.binding_status === 'needs_review' ? 'n/a' : primer.tm?.toFixed(1) ?? 'n/a'}°C • GC: {primer.gc_percent ?? 'n/a'}%
                                    </div>
                                </div>
                                {primer.binding_status === 'needs_review' && <div className="text-xs text-amber-300" role="status">{primer.binding_warning || 'Binding needs review after template changes. Rebind this oligo before using its placement.'}</div>}
                                <button onClick={() => onRemovePrimer(primer.id)} className="p-1 hover:bg-slate-500 rounded ml-2" title="Remove primer">
                                    <svg className="w-4 h-4 text-slate-400" fill="none" stroke="currentColor" viewBox="0 0 24 24">
                                        <path strokeLinecap="round" strokeLinejoin="round" strokeWidth={2} d="M6 18L18 6M6 6l12 12" />
                                    </svg>
                                </button>
                            </div>
                        ))}
                    </div>
                )}
            </div>
        </>
    );
}
