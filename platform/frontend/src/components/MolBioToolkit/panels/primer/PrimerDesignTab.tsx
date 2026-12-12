import type { PrimerDesignResponse, PrimerTmOptionsResponse } from '../../../../lib/api';
import type { HighlightedRegion } from '../../types';
import { SliderField } from './PrimerSharedControls';
import type { SelectedRegionInfo } from './primerHelpers';

export function PrimerDesignTab({
    selectedRegion,
    unitLabel,
    sequenceLength,
    productSliderMax,
    hasSequence,
    sequenceType,
    designRequestProfile,
    designTargetStart,
    designTargetEnd,
    designPrimerMinLength,
    designPrimerMaxLength,
    designProductMinLength,
    designProductMaxLength,
    designGcMin,
    designGcMax,
    designTargetTm,
    designTmDelta,
    designFlankSearch,
    designMaxPairs,
    designGcClampMin,
    designMaxPolyX,
    designOverhangForward,
    designOverhangReverse,
    designLoading,
    designResult,
    onUseSelectionAsTarget,
    onTargetStartChange,
    onTargetEndChange,
    onPrimerMinChange,
    onPrimerMaxChange,
    onProductMinChange,
    onProductMaxChange,
    onGcMinChange,
    onGcMaxChange,
    onTargetTmChange,
    onTmDeltaChange,
    onFlankSearchChange,
    onMaxPairsChange,
    onGcClampMinChange,
    onMaxPolyXChange,
    onOverhangForwardChange,
    onOverhangReverseChange,
    onRunDesign,
    onHighlight,
    onAddDesignedPair,
}: {
    selectedRegion: SelectedRegionInfo | null;
    unitLabel: string;
    sequenceLength: number;
    productSliderMax: number;
    hasSequence: boolean;
    sequenceType: 'dna' | 'rna';
    designRequestProfile: PrimerTmOptionsResponse['design_profile'] | undefined;
    designTargetStart: number;
    designTargetEnd: number;
    designPrimerMinLength: number;
    designPrimerMaxLength: number;
    designProductMinLength: number;
    designProductMaxLength: number;
    designGcMin: number;
    designGcMax: number;
    designTargetTm: number;
    designTmDelta: number;
    designFlankSearch: number;
    designMaxPairs: number;
    designGcClampMin: number;
    designMaxPolyX: number;
    designOverhangForward: string;
    designOverhangReverse: string;
    designLoading: boolean;
    designResult: PrimerDesignResponse | null;
    onUseSelectionAsTarget: () => void;
    onTargetStartChange: (value: number) => void;
    onTargetEndChange: (value: number) => void;
    onPrimerMinChange: (value: number) => void;
    onPrimerMaxChange: (value: number) => void;
    onProductMinChange: (value: number) => void;
    onProductMaxChange: (value: number) => void;
    onGcMinChange: (value: number) => void;
    onGcMaxChange: (value: number) => void;
    onTargetTmChange: (value: number) => void;
    onTmDeltaChange: (value: number) => void;
    onFlankSearchChange: (value: number) => void;
    onMaxPairsChange: (value: number) => void;
    onGcClampMinChange: (value: number) => void;
    onMaxPolyXChange: (value: number) => void;
    onOverhangForwardChange: (value: string) => void;
    onOverhangReverseChange: (value: string) => void;
    onRunDesign: () => void;
    onHighlight: (regions: HighlightedRegion[]) => void;
    onAddDesignedPair: (pair: NonNullable<PrimerDesignResponse['pairs']>[number]) => void;
}) {
    return (
        <div className="space-y-3">
            {selectedRegion && (
                <div className="flex items-center justify-between rounded border border-cyan-700/40 bg-cyan-500/10 px-3 py-2 text-xs text-cyan-200">
                    <span>Selection available: {selectedRegion.coordinateLabel} ({selectedRegion.length} {unitLabel})</span>
                    <button
                        onClick={onUseSelectionAsTarget}
                        disabled={selectedRegion.placement.wrapsOrigin}
                        title={selectedRegion.placement.wrapsOrigin
                            ? 'Origin-spanning primer-design targets are not supported; use Set origin in the Edit panel or choose one contiguous range.'
                            : undefined}
                        className="rounded bg-cyan-600 px-2 py-1 font-medium text-white transition-colors hover:bg-cyan-500 disabled:cursor-not-allowed disabled:bg-slate-600 disabled:text-slate-300"
                    >
                        {selectedRegion.placement.wrapsOrigin ? 'Use Set origin first' : 'Use Selection'}
                    </button>
                </div>
            )}

            <div className="space-y-3 rounded border border-slate-700 bg-slate-800 p-3">
                <div className="text-sm font-medium text-slate-300">PCR Primer Pair Design</div>
                {!designRequestProfile && <p role="status" className="text-xs text-amber-300">Primer design is unavailable until model settings arrive from the server.</p>}
                {sequenceType !== 'dna' && <p role="alert" className="text-xs text-amber-300">PCR primer design requires DNA. Supply the intended cDNA sequence for this RNA source; reverse transcription is not modeled. RNA oligo Tm and QC remain available.</p>}
                <p className="text-xs text-slate-400">Product sizes include both 5′ tails. Fixed search profile flanking_exact_v1 uses at most 48 candidates per strand and permits 4 bases of target overlap; overlapping primer footprints are excluded; on circular templates candidates may cross the origin. QC uses exact paired runs on this template, not thermodynamic or genome-wide specificity screening.</p>
                <div className="grid grid-cols-2 gap-3">
                    <SliderField label="Target start" value={designTargetStart} min={1} max={sequenceLength} onChange={onTargetStartChange} />
                    <SliderField label="Target end" value={designTargetEnd} min={1} max={sequenceLength} onChange={onTargetEndChange} />
                    <SliderField label="Primer min" value={designPrimerMinLength} min={16} max={35} onChange={onPrimerMinChange} format={(value) => `${value} nt`} />
                    <SliderField label="Primer max" value={designPrimerMaxLength} min={16} max={35} onChange={onPrimerMaxChange} format={(value) => `${value} nt`} />
                    <SliderField label="Product min" value={designProductMinLength} min={60} max={productSliderMax} step={10} onChange={onProductMinChange} format={(value) => `${value} ${unitLabel}`} />
                    <SliderField label="Product max" value={designProductMaxLength} min={60} max={productSliderMax} step={10} onChange={onProductMaxChange} format={(value) => `${value} ${unitLabel}`} />
                    <SliderField label="GC min" value={designGcMin} min={20} max={80} onChange={onGcMinChange} format={(value) => `${value}%`} />
                    <SliderField label="GC max" value={designGcMax} min={20} max={80} onChange={onGcMaxChange} format={(value) => `${value}%`} />
                    <SliderField label="Target Tm" value={designTargetTm} min={45} max={78} step={0.5} onChange={onTargetTmChange} format={(value) => `${value.toFixed(1)}°C`} />
                    <SliderField label="Max ΔTm" value={designTmDelta} min={0.5} max={10} step={0.5} onChange={onTmDeltaChange} format={(value) => `${value.toFixed(1)}°C`} />
                    <SliderField label="Flank search" value={designFlankSearch} min={20} max={250} step={5} onChange={onFlankSearchChange} format={(value) => `${value} nt`} />
                    <SliderField label="Pair count" value={designMaxPairs} min={1} max={20} onChange={onMaxPairsChange} format={(value) => `${value}`} />
                    <SliderField label="GC clamp" value={designGcClampMin} min={0} max={5} onChange={onGcClampMinChange} format={(value) => `${value} bp`} />
                    <SliderField label="Poly-X cap" value={designMaxPolyX} min={3} max={8} onChange={onMaxPolyXChange} format={(value) => `${value}`} />
                </div>

                <div className="grid grid-cols-1 gap-2">
                    <input value={designOverhangForward} onChange={(event) => onOverhangForwardChange(event.target.value.toUpperCase())} placeholder="Optional 5′ forward overhang" className="w-full rounded border border-slate-600 bg-slate-700 px-2 py-1.5 font-mono text-sm" />
                    <input value={designOverhangReverse} onChange={(event) => onOverhangReverseChange(event.target.value.toUpperCase())} placeholder="Optional 5′ reverse overhang" className="w-full rounded border border-slate-600 bg-slate-700 px-2 py-1.5 font-mono text-sm" />
                </div>

                <button
                    onClick={onRunDesign}
                    disabled={designLoading || !hasSequence || sequenceType !== 'dna' || !designRequestProfile}
                    className="w-full rounded-lg bg-violet-600 px-3 py-2 font-medium text-white transition-colors hover:bg-violet-500 disabled:opacity-50"
                >
                    {designLoading ? 'Designing…' : 'Design Primer Pairs'}
                </button>
            </div>

            {designResult && (
                <div className="space-y-3 rounded border border-slate-700 bg-slate-900/50 p-3">
                    <div className="flex items-center justify-between">
                        <div>
                            <div className="text-sm font-medium text-slate-200">Ranked Primer Pairs</div>
                            <div className="mt-1 text-xs text-slate-500">
                                Target {designResult.target_start + 1}-{designResult.target_end} • {designResult.pair_count} pair{designResult.pair_count === 1 ? '' : 's'}
                            </div>
                        </div>
                    </div>

                    {designResult.warnings.length > 0 && (
                        <div className="rounded border border-amber-700/40 bg-amber-500/10 px-3 py-2 text-xs text-amber-200">
                            {designResult.warnings.join(' ')}
                        </div>
                    )}

                    <div className="space-y-2 max-h-[28rem] overflow-y-auto">
                        {designResult.pairs.map((pair) => (
                            <div
                                key={`${pair.rank}:${pair.forward.start}:${pair.reverse.end}`}
                                className="rounded-lg border border-slate-700 bg-slate-950/70 p-3"
                                onMouseEnter={() => onHighlight([
                                    { start: pair.forward.start, end: pair.forward.end, color: '#22c55e', label: `F${pair.rank}` },
                                    { start: pair.reverse.start, end: pair.reverse.end, color: '#ef4444', label: `R${pair.rank}` },
                                    { start: pair.product_start, end: pair.product_end, color: '#8b5cf6', label: `Amplicon ${pair.product_length}` },
                                ])}
                                onMouseLeave={() => onHighlight([])}
                            >
                                <div className="flex items-center justify-between gap-3">
                                    <div>
                                        <div className="font-medium text-slate-100">Pair {pair.rank}</div>
                                        <div className="mt-1 text-xs text-slate-400">
                                            Product {pair.product_length} {unitLabel} • ΔTm {pair.tm_delta.toFixed(2)}°C • Penalty {pair.penalty.toFixed(3)}
                                            {' '}• heterodimer {pair.heterodimer_complement}
                                            {' '}• 3′ heterodimer {pair.three_prime_heterodimer}
                                        </div>
                                    </div>
                                    <button
                                        onClick={() => onAddDesignedPair(pair)}
                                        className="rounded bg-emerald-600 px-3 py-2 text-xs font-medium text-white transition-colors hover:bg-emerald-500"
                                    >
                                        Add Pair
                                    </button>
                                </div>

                                <div className="mt-3 grid grid-cols-1 gap-2">
                                    <div className="rounded border border-slate-800 bg-slate-900 px-3 py-2">
                                        <div className="text-[11px] uppercase tracking-[0.12em] text-emerald-400">Forward</div>
                                        <div className="mt-1 font-mono text-xs text-slate-200 break-all">{pair.forward.sequence}</div>
                                        <div className="mt-1 text-xs text-slate-500">
                                            {pair.forward.start + 1}-{pair.forward.end} • {pair.forward.tm.toFixed(2)}°C • GC {pair.forward.gc_percent}%
                                            {pair.forward.overhang_length > 0 ? ` • overhang ${pair.forward.overhang_length}` : ''}
                                            {pair.forward.off_target_site_count != null ? ` • off-target ${pair.forward.off_target_site_count}` : ''}
                                            {pair.forward.max_hairpin_stem > 0 ? ` • hairpin ${pair.forward.max_hairpin_stem}` : ''}
                                        </div>
                                    </div>
                                    <div className="rounded border border-slate-800 bg-slate-900 px-3 py-2">
                                        <div className="text-[11px] uppercase tracking-[0.12em] text-red-400">Reverse</div>
                                        <div className="mt-1 font-mono text-xs text-slate-200 break-all">{pair.reverse.sequence}</div>
                                        <div className="mt-1 text-xs text-slate-500">
                                            {pair.reverse.start + 1}-{pair.reverse.end} • {pair.reverse.tm.toFixed(2)}°C • GC {pair.reverse.gc_percent}%
                                            {pair.reverse.overhang_length > 0 ? ` • overhang ${pair.reverse.overhang_length}` : ''}
                                            {pair.reverse.off_target_site_count != null ? ` • off-target ${pair.reverse.off_target_site_count}` : ''}
                                            {pair.reverse.max_hairpin_stem > 0 ? ` • hairpin ${pair.reverse.max_hairpin_stem}` : ''}
                                        </div>
                                    </div>
                                </div>

                                {pair.warnings.length > 0 && (
                                    <div className="mt-2 rounded border border-amber-800/40 bg-amber-500/10 px-3 py-2 text-xs text-amber-200">
                                        {pair.warnings.join(' • ')}
                                    </div>
                                )}
                            </div>
                        ))}
                    </div>
                </div>
            )}
        </div>
    );
}
