import { useEffect, useMemo, useState } from 'react';
import type {
    AssemblyFragmentInput,
    DnaWeaverQualityCheck,
    GibsonJunctionDistribution,
} from '../../../../lib/api';

export interface GibsonStairsJunctionPreview {
    left_fragment_id: string;
    right_fragment_id: string;
    left_fragment_name?: string;
    right_fragment_name?: string;
    overlap_length: number;
    overlap_tm?: number | null;
    overlap_gc?: number | null;
    overlap_sequence?: string | null;
    distribution?: string | null;
    notes?: string[];
}

export interface GibsonStairsViewProps {
    fragments: AssemblyFragmentInput[];
    circular: boolean;
    workflowLabel?: string;
    preparations?: Record<string, 'pcr' | 'ready_linear' | 'synthesis' | 'existing'>;
    junctions?: GibsonStairsJunctionPreview[];
    configuredOverlap?: number;
    targetTm?: number;
    junctionEdits?: Record<string, { overlap: string; distribution: '' | GibsonJunctionDistribution }>;
    warnings?: string[];
    validationNotes?: string[];
    qualityChecks?: DnaWeaverQualityCheck[];
    hasDesignResult?: boolean;
    candidateCount?: number;
    engineLabel?: string;
    selectedFragmentId?: string | null;
    onSelectFragment?: (fragmentId: string) => void;
    onUpdateFragment?: (fragmentId: string, patch: Partial<AssemblyFragmentInput>) => void;
    onPreparationChange?: (fragmentId: string, preparation: 'pcr' | 'ready_linear') => void;
    onMoveFragment?: (index: number, direction: -1 | 1) => void;
    onEditJunction?: (fragmentId: string, patch: { overlap?: string; distribution?: '' | GibsonJunctionDistribution }) => void;
    onPreferredOverlapChange?: (value: number) => void;
    minOverlap?: number;
    maxOverlap?: number;
    readOnly?: boolean;
}

const BAR_PALETTE = [
    { bar: 'bg-blue-500', badge: 'bg-blue-500 text-white', glow: 'shadow-[0_0_12px_rgba(59,130,246,0.35)]' },
    { bar: 'bg-teal-400', badge: 'bg-teal-400 text-slate-950', glow: 'shadow-[0_0_12px_rgba(45,212,191,0.35)]' },
    { bar: 'bg-violet-500', badge: 'bg-violet-500 text-white', glow: 'shadow-[0_0_12px_rgba(139,92,246,0.35)]' },
    { bar: 'bg-cyan-400', badge: 'bg-cyan-400 text-slate-950', glow: 'shadow-[0_0_12px_rgba(34,211,238,0.35)]' },
    { bar: 'bg-emerald-400', badge: 'bg-emerald-400 text-slate-950', glow: 'shadow-[0_0_12px_rgba(52,211,153,0.35)]' },
    { bar: 'bg-amber-400', badge: 'bg-amber-400 text-slate-950', glow: 'shadow-[0_0_12px_rgba(251,191,36,0.35)]' },
] as const;

const LINKER_MAX = 40;

function computeStaggeredSegments(fragments: AssemblyFragmentInput[]): Array<{ leftPct: number; widthPct: number }> {
    if (fragments.length === 0) return [];
    const damped = fragments.map((f) => Math.pow(Math.max(1, f.sequence.length), 0.65));
    const sum = damped.reduce((acc, value) => acc + value, 0) || 1;
    const minPct = Math.min(12, Math.floor(80 / fragments.length));
    const raw = damped.map((weight) => Math.max(minPct, (weight / sum) * 100));
    const rawSum = raw.reduce((acc, value) => acc + value, 0) || 100;
    const normalized = raw.map((pct) => (pct / rawSum) * 100);

    let cursor = 0;
    return normalized.map((widthPct, index) => {
        const leftPct = cursor;
        const clampedWidth = index === normalized.length - 1 ? Math.max(4, 100 - leftPct) : widthPct;
        cursor += clampedWidth;
        return { leftPct, widthPct: clampedWidth };
    });
}

function preparationBadge(prep: string | undefined): { label: string; className: string } {
    if (prep === 'ready_linear') {
        return {
            label: 'Ready Linear',
            className: 'border-cyan-500/40 bg-cyan-500/15 text-cyan-200',
        };
    }
    if (prep === 'synthesis') {
        return {
            label: 'Synthesis',
            className: 'border-teal-500/40 bg-teal-500/15 text-teal-200',
        };
    }
    if (prep === 'existing') {
        return {
            label: 'Existing',
            className: 'border-slate-500/40 bg-slate-700/40 text-slate-200',
        };
    }
    return {
        label: 'PCR',
        className: 'border-violet-500/40 bg-violet-500/15 text-violet-200',
    };
}

function fragmentRangeLabel(fragment: AssemblyFragmentInput): string | null {
    if (typeof fragment.source_start === 'number' && typeof fragment.source_end === 'number') {
        return `${fragment.source_start + 1} .. ${fragment.source_end}${fragment.source_wraps_origin ? ' ↻' : ''}`;
    }
    const coreStart = fragment.metadata?.source_core_start;
    const coreEnd = fragment.metadata?.source_core_end;
    if (typeof coreStart === 'number' && typeof coreEnd === 'number') {
        return `${coreStart + 1} .. ${coreEnd}`;
    }
    return null;
}

export function GibsonStairsView({
    fragments,
    circular,
    workflowLabel,
    preparations,
    junctions,
    configuredOverlap = 30,
    targetTm,
    junctionEdits,
    warnings = [],
    validationNotes = [],
    qualityChecks = [],
    hasDesignResult = false,
    candidateCount,
    engineLabel,
    selectedFragmentId,
    onSelectFragment,
    onUpdateFragment,
    onPreparationChange,
    onMoveFragment,
    onEditJunction,
    onPreferredOverlapChange,
    minOverlap = 15,
    maxOverlap = 80,
    readOnly = false,
}: GibsonStairsViewProps) {
    const [internalSelectedId, setInternalSelectedId] = useState<string | null>(fragments[0]?.id ?? null);

    useEffect(() => {
        if (fragments.length === 0) {
            setInternalSelectedId(null);
            return;
        }
        if (selectedFragmentId === undefined) {
            setInternalSelectedId((current) => (
                current && fragments.some((fragment) => fragment.id === current) ? current : fragments[0].id
            ));
        }
    }, [fragments, selectedFragmentId]);

    const activeId = useMemo(() => {
        const candidate = selectedFragmentId !== undefined ? selectedFragmentId : internalSelectedId;
        if (candidate && fragments.some((fragment) => fragment.id === candidate)) {
            return candidate;
        }
        return fragments[0]?.id ?? null;
    }, [fragments, internalSelectedId, selectedFragmentId]);

    const selectFragment = (fragmentId: string) => {
        if (onSelectFragment) {
            onSelectFragment(fragmentId);
        } else {
            setInternalSelectedId(fragmentId);
        }
    };

    const segments = useMemo(() => computeStaggeredSegments(fragments), [fragments]);
    const totalBp = useMemo(() => fragments.reduce((acc, fragment) => acc + fragment.sequence.length, 0), [fragments]);

    const selectedIndex = Math.max(0, fragments.findIndex((fragment) => fragment.id === activeId));
    const selectedFragment = fragments[selectedIndex] ?? null;

    const junctionByPair = useMemo(() => {
        const map = new Map<string, GibsonStairsJunctionPreview>();
        for (const junction of junctions ?? []) {
            map.set(`${junction.left_fragment_id}:${junction.right_fragment_id}`, junction);
        }
        return map;
    }, [junctions]);

    const repeatCheck = useMemo(
        () => qualityChecks.find((check) => check.check_id === 'repeat_breakpoints') ?? null,
        [qualityChecks],
    );

    const hasResultContext = hasDesignResult || Boolean(repeatCheck) || Boolean(junctions && junctions.length > 0);
    const allNotes = useMemo(
        () => [...warnings, ...validationNotes, ...(junctions ?? []).flatMap((junction) => junction.notes ?? [])],
        [junctions, validationNotes, warnings],
    );
    const hasRecutAdjusted = allNotes.some((note) => /re-?cut/i.test(note));
    const hasRepeatWarning = allNotes.some((note) => /repeat/i.test(note) && /unrestricted|refus|fallback|split|cannot/i.test(note));
    const splitRepeatGroups = typeof repeatCheck?.split_repeat_groups === 'number' ? repeatCheck.split_repeat_groups : 0;
    const containedRepeatGroups = typeof repeatCheck?.contained_repeat_groups === 'number' ? repeatCheck.contained_repeat_groups : 0;

    if (fragments.length === 0) {
        return null;
    }

    const selectedPrep = selectedFragment ? (preparations?.[selectedFragment.id] || 'pcr') : 'pcr';
    const selectedRange = selectedFragment ? fragmentRangeLabel(selectedFragment) : null;
    const selectedEdit = selectedFragment ? junctionEdits?.[selectedFragment.id] : undefined;
    const selectedNextFragment = selectedFragment
        ? (fragments[selectedIndex + 1] ?? (circular ? fragments[0] : undefined))
        : undefined;
    const selectedDownstreamJunction = selectedFragment && selectedNextFragment
        ? junctionByPair.get(`${selectedFragment.id}:${selectedNextFragment.id}`)
        : undefined;

    return (
        <div className="grid grid-cols-1 gap-4 @4xl:grid-cols-[minmax(0,1.4fr)_minmax(280px,360px)]">
            {/* LEFT: INTERACTIVE STAIRS DIAGRAM */}
            <section
                data-gibson-stairs="true"
                aria-label="Gibson interactive stairs view"
                className="flex min-w-0 flex-col gap-3 rounded-xl border border-slate-700 bg-slate-900 p-4 shadow-sm"
            >
                <div className="flex flex-wrap items-center justify-between gap-2">
                    <h5 className="text-[11px] font-bold uppercase tracking-[0.06em] text-slate-400">
                        Interactive Stairs View ({fragments.length} {fragments.length === 1 ? 'Fragment' : 'Fragments'} · {totalBp.toLocaleString()} bp {circular ? 'Circular' : 'Linear'})
                    </h5>
                    <div className="flex flex-wrap items-center gap-1.5">
                        {hasResultContext && (
                            <span
                                data-gibson-repeat-guard="true"
                                className={`inline-flex items-center rounded-full border px-2.5 py-0.5 text-[11px] font-semibold ${
                                    splitRepeatGroups > 0 || hasRepeatWarning
                                        ? 'border-amber-500/40 bg-amber-500/15 text-amber-200'
                                        : 'border-teal-500/40 bg-teal-500/15 text-teal-200'
                                }`}
                            >
                                Repeat Guard: {splitRepeatGroups > 0 ? `${splitRepeatGroups} Split` : hasRepeatWarning ? 'Advisory' : 'Active'}
                            </span>
                        )}
                        {hasResultContext && (
                            <span
                                data-gibson-recut-check="true"
                                className={`inline-flex items-center rounded-full border px-2.5 py-0.5 text-[11px] font-semibold ${
                                    hasRecutAdjusted
                                        ? 'border-amber-500/40 bg-amber-500/15 text-amber-200'
                                        : 'border-emerald-500/40 bg-emerald-500/15 text-emerald-200'
                                }`}
                            >
                                Recut Check: {hasRecutAdjusted ? 'Adjusted' : 'Clean'}
                            </span>
                        )}
                        {workflowLabel && (
                            <span className="inline-flex items-center rounded-full border border-blue-500/35 bg-blue-600/15 px-2.5 py-0.5 text-[11px] font-semibold text-blue-300">
                                {workflowLabel}
                            </span>
                        )}
                    </div>
                </div>

                <div className="space-y-1.5">
                    {fragments.map((fragment, index) => {
                        const isSelected = fragment.id === activeId;
                        const palette = BAR_PALETTE[index % BAR_PALETTE.length];
                        const seg = segments[index] ?? { leftPct: 0, widthPct: 100 };
                        const prep = preparations?.[fragment.id] || 'pcr';
                        const prepStyle = preparationBadge(prep);
                        const isReverse = fragment.orientation === 'reverse';
                        const isLinker = fragment.sequence.length <= LINKER_MAX;

                        const nextIndex = index + 1 < fragments.length ? index + 1 : (circular ? 0 : -1);
                        const nextFragment = nextIndex >= 0 ? fragments[nextIndex] : undefined;
                        const showClosure = nextFragment && (fragments.length > 1 || circular);
                        const realJunction = nextFragment
                            ? junctionByPair.get(`${fragment.id}:${nextFragment.id}`)
                            : undefined;
                        const editOverlap = junctionEdits?.[fragment.id]?.overlap?.trim();
                        const effectiveOverlap = realJunction?.overlap_length
                            ?? (editOverlap && Number.isFinite(Number(editOverlap)) ? Number(editOverlap) : configuredOverlap);
                        const isClosure = nextIndex === 0 && index === fragments.length - 1 && circular;
                        const junctionNotes = realJunction?.notes ?? [];
                        const hasJunctionRepeat = junctionNotes.some((note) => /repeat|contain|shift/i.test(note));
                        const hasJunctionWarn = junctionNotes.some((note) => /re-?cut|warn|refus/i.test(note));

                        return (
                            <div key={fragment.id} className="space-y-1.5">
                                <button
                                    type="button"
                                    onClick={() => selectFragment(fragment.id)}
                                    data-gibson-stair-item={fragment.id}
                                    data-selected={isSelected ? 'true' : 'false'}
                                    className={`grid w-full grid-cols-[28px_minmax(0,1fr)] items-center gap-3 rounded-lg border px-3 py-2.5 text-left transition-all sm:grid-cols-[28px_minmax(150px,215px)_74px_minmax(0,1fr)] ${
                                        isSelected
                                            ? 'border-teal-400/80 bg-slate-900 ring-1 ring-teal-400/25'
                                            : 'border-slate-700 bg-slate-950 hover:border-slate-500/70'
                                    }`}
                                >
                                    <span className={`flex h-6 w-6 shrink-0 items-center justify-center rounded-md text-xs font-bold ${palette.badge}`}>
                                        {index + 1}
                                    </span>

                                    <div className="min-w-0">
                                        <div className="flex flex-wrap items-center gap-1.5">
                                            <span className="truncate text-xs font-bold text-slate-100" title={fragment.name}>
                                                {fragment.name}
                                            </span>
                                            <span className={`inline-flex shrink-0 items-center rounded-full border px-1.5 py-px text-[10px] font-semibold ${prepStyle.className}`}>
                                                {prepStyle.label}
                                            </span>
                                            {isLinker && (
                                                <span className="inline-flex shrink-0 items-center rounded-full border border-amber-500/40 bg-amber-500/15 px-1.5 py-px text-[10px] font-semibold text-amber-200">
                                                    Linker
                                                </span>
                                            )}
                                        </div>
                                        <div className={`mt-0.5 text-[11px] ${isSelected ? 'text-teal-300' : 'text-slate-400'}`}>
                                            {fragment.sequence.length.toLocaleString()} bp · {isReverse ? 'Reverse (−)' : 'Forward (+)'}{isSelected ? ' · Selected' : ''}
                                        </div>
                                    </div>

                                    <div className="hidden text-right font-mono text-xs text-slate-400 sm:block">
                                        {fragment.sequence.length.toLocaleString()} bp
                                    </div>

                                    <div className="col-span-full sm:col-span-1">
                                        <div className="relative h-5 w-full overflow-hidden rounded bg-slate-800 border border-slate-800/80">
                                            <div
                                                className={`absolute top-0 bottom-0 rounded transition-all ${palette.bar} ${isSelected ? palette.glow : ''}`}
                                                style={{
                                                    left: `${seg.leftPct.toFixed(2)}%`,
                                                    width: `${seg.widthPct.toFixed(2)}%`,
                                                }}
                                            />
                                        </div>
                                    </div>
                                </button>

                                {showClosure && nextFragment && (
                                    <div className="flex flex-wrap items-center pl-4 sm:pl-10">
                                        <div
                                            data-gibson-junction-pill={`${fragment.id}:${nextFragment.id}`}
                                            className={`inline-flex max-w-full flex-wrap items-center gap-x-1.5 gap-y-0.5 rounded-md border px-2.5 py-1 text-[11px] font-semibold ${
                                                hasJunctionRepeat
                                                    ? 'border-teal-400/55 bg-teal-500/15 text-teal-200'
                                                    : hasJunctionWarn
                                                        ? 'border-amber-400/50 bg-amber-500/15 text-amber-200'
                                                        : 'border-slate-700/80 bg-slate-800 text-slate-200'
                                            }`}
                                        >
                                            <span>{realJunction ? '✓' : '◦'} {index + 1} → {nextIndex + 1}</span>
                                            <span className="text-slate-500">·</span>
                                            <span>{effectiveOverlap} bp overlap</span>
                                            {typeof realJunction?.overlap_tm === 'number' ? (
                                                <>
                                                    <span className="text-slate-500">·</span>
                                                    <span className="font-mono text-cyan-200">Tm {realJunction.overlap_tm.toFixed(1)}°C</span>
                                                </>
                                            ) : typeof targetTm === 'number' ? (
                                                <>
                                                    <span className="text-slate-500">·</span>
                                                    <span className="font-mono text-slate-400">target {targetTm}°C</span>
                                                </>
                                            ) : null}
                                            {typeof realJunction?.overlap_gc === 'number' && (
                                                <>
                                                    <span className="text-slate-500">·</span>
                                                    <span className="font-mono text-slate-300">GC {realJunction.overlap_gc.toFixed(1)}%</span>
                                                </>
                                            )}
                                            {isClosure && (
                                                <>
                                                    <span className="text-slate-500">·</span>
                                                    <span className="text-violet-300">Circular closure</span>
                                                </>
                                            )}
                                            {junctionNotes.length > 0 && (
                                                <>
                                                    <span className="text-slate-500">·</span>
                                                    <span className="truncate font-normal text-amber-200">{junctionNotes[0]}</span>
                                                </>
                                            )}
                                        </div>
                                    </div>
                                )}
                            </div>
                        );
                    })}
                </div>

                {hasResultContext && (
                    <div
                        data-gibson-guard-banner="true"
                        className="mt-auto flex flex-wrap items-center justify-between gap-3 rounded-lg border border-teal-500/40 bg-teal-500/10 px-3 py-2.5 text-xs text-teal-100"
                    >
                        <div className="min-w-0 flex-1 leading-relaxed">
                            <strong className="font-semibold text-teal-50">
                                {repeatCheck ? 'BMS Repeat-Aware Breakpoint Guard:' : 'BMS Repeat & Recut Verification:'}
                            </strong>{' '}
                            {repeatCheck?.detail
                                ? repeatCheck.detail
                                : hasRecutAdjusted
                                    ? 'Synthetic fragment overlaps were recut to satisfy requested junction bounds.'
                                    : `${engineLabel || 'pydna'} verified ${junctions?.length ?? 0} junction(s)${typeof candidateCount === 'number' ? ` across ${candidateCount} unique candidate${candidateCount === 1 ? '' : 's'}` : ''} with no recut conflicts.`}
                        </div>
                        <span className={`shrink-0 rounded-full border px-2.5 py-0.5 text-[11px] font-semibold ${
                            splitRepeatGroups > 0 || hasRepeatWarning
                                ? 'border-amber-500/40 bg-amber-500/20 text-amber-200'
                                : 'border-emerald-500/40 bg-emerald-500/20 text-emerald-200'
                        }`}>
                            {repeatCheck
                                ? splitRepeatGroups === 0
                                    ? `${containedRepeatGroups > 0 ? `${containedRepeatGroups} Contained · ` : ''}0 Repeat Junctions`
                                    : `${splitRepeatGroups} Split Repeat Group(s)`
                                : hasRecutAdjusted
                                    ? 'Recut Applied'
                                    : 'Verified Clean'}
                        </span>
                    </div>
                )}
            </section>

            {/* RIGHT: SELECTED PART INSPECTOR */}
            {selectedFragment && (
                <aside
                    data-gibson-part-inspector="true"
                    aria-label="Selected part inspector"
                    className="flex min-w-0 flex-col gap-2 rounded-xl border border-slate-700 bg-slate-900 p-4 shadow-sm"
                >
                    <div className="flex items-center justify-between gap-2">
                        <h5 className="text-[11px] font-bold uppercase tracking-[0.06em] text-slate-400">
                            Selected Part Inspector
                        </h5>
                        <span className="inline-flex items-center rounded-full border border-teal-500/40 bg-teal-500/15 px-2.5 py-0.5 text-[11px] font-semibold text-teal-200">
                            Part {selectedIndex + 1} of {fragments.length}
                        </span>
                    </div>

                    <div className="truncate text-base font-bold text-slate-100" title={selectedFragment.name}>
                        {selectedFragment.name}
                    </div>

                    <div className="divide-y divide-slate-800/80 text-xs">
                        <div className="flex items-center justify-between gap-2 py-2">
                            <span className="text-slate-400">Source</span>
                            <span className="max-w-[65%] truncate rounded-md border border-slate-700 bg-slate-950 px-2.5 py-1 text-slate-100" title={selectedFragment.source_name || 'Basket fragment'}>
                                {selectedFragment.source_name || (selectedFragment.source_sequence_id ? 'Project Construct' : 'Basket / Pasted')}
                            </span>
                        </div>

                        <div className="flex items-center justify-between gap-2 py-2">
                            <span className="text-slate-400">Length</span>
                            <span className="rounded-md border border-slate-700 bg-slate-950 px-2.5 py-1 font-mono text-slate-100">
                                {selectedFragment.sequence.length.toLocaleString()} bp
                            </span>
                        </div>

                        {selectedRange && (
                            <div className="flex items-center justify-between gap-2 py-2">
                                <span className="text-slate-400">Range (bp)</span>
                                <span className="rounded-md border border-slate-700 bg-slate-950 px-2.5 py-1 font-mono text-slate-100">
                                    {selectedRange}
                                </span>
                            </div>
                        )}

                        <div className="flex items-center justify-between gap-2 py-2">
                            <span className="text-slate-400">Strand</span>
                            <div className="flex items-center gap-1.5">
                                <span className="rounded-md border border-slate-700 bg-slate-950 px-2.5 py-1 text-slate-100">
                                    {selectedFragment.orientation === 'reverse' ? 'Reverse (−)' : 'Forward (+)'}
                                </span>
                                {!readOnly && onUpdateFragment && (
                                    <button
                                        type="button"
                                        onClick={() => onUpdateFragment(selectedFragment.id, {
                                            orientation: selectedFragment.orientation === 'reverse' ? 'forward' : 'reverse',
                                        })}
                                        className="rounded-md border border-slate-600 bg-slate-800 px-2.5 py-1 text-[11px] font-semibold text-slate-100 transition-colors hover:border-teal-400 hover:bg-slate-700"
                                    >
                                        Flip
                                    </button>
                                )}
                            </div>
                        </div>

                        <div className="flex items-center justify-between gap-2 py-2">
                            <span className="text-slate-400">Preparation</span>
                            {!readOnly && onPreparationChange ? (
                                <div className="inline-flex rounded-md border border-slate-700 bg-slate-950 p-0.5">
                                    {(['pcr', 'ready_linear'] as const).map((prepValue) => {
                                        const active = selectedPrep === prepValue;
                                        return (
                                            <button
                                                key={prepValue}
                                                type="button"
                                                aria-pressed={active}
                                                onClick={() => onPreparationChange(selectedFragment.id, prepValue)}
                                                className={`rounded px-2 py-0.5 text-[11px] font-semibold transition-colors ${
                                                    active
                                                        ? prepValue === 'pcr'
                                                            ? 'bg-violet-600 text-white'
                                                            : 'bg-cyan-600 text-white'
                                                        : 'text-slate-400 hover:text-slate-200'
                                                }`}
                                            >
                                                {prepValue === 'pcr' ? 'PCR' : 'Ready Linear'}
                                            </button>
                                        );
                                    })}
                                </div>
                            ) : (
                                <span className={`inline-flex items-center rounded-full border px-2.5 py-0.5 text-[11px] font-semibold ${preparationBadge(selectedPrep).className}`}>
                                    {preparationBadge(selectedPrep).label}
                                </span>
                            )}
                        </div>

                        <div className="flex items-center justify-between gap-2 py-2">
                            <span className="text-slate-400">Target Overlap</span>
                            {!readOnly && onEditJunction && selectedNextFragment ? (
                                <div className="flex items-center gap-1.5">
                                    <input
                                        type="number"
                                        min={15}
                                        max={80}
                                        aria-label={`Inspector overlap for ${selectedFragment.name}`}
                                        placeholder={String(configuredOverlap)}
                                        value={selectedEdit?.overlap ?? ''}
                                        onChange={(event) => onEditJunction(selectedFragment.id, { overlap: event.target.value })}
                                        className="w-16 rounded-md border border-slate-600 bg-slate-950 px-2 py-1 text-right font-mono text-xs text-slate-100"
                                    />
                                    <span className="font-mono text-[11px] text-slate-400">
                                        nt{typeof targetTm === 'number' ? ` · ${targetTm}°C` : ''}
                                    </span>
                                </div>
                            ) : !readOnly && onPreferredOverlapChange ? (
                                <div className="flex items-center gap-1.5">
                                    <input
                                        type="number"
                                        min={minOverlap}
                                        max={maxOverlap}
                                        aria-label="Inspector preferred overlap"
                                        value={configuredOverlap}
                                        onChange={(event) => onPreferredOverlapChange(Number(event.target.value))}
                                        className="w-16 rounded-md border border-slate-600 bg-slate-950 px-2 py-1 text-right font-mono text-xs text-slate-100"
                                    />
                                    <span className="font-mono text-[11px] text-slate-400">nt</span>
                                </div>
                            ) : (
                                <span className="rounded-md border border-slate-700 bg-slate-950 px-2.5 py-1 font-mono text-slate-100">
                                    {selectedDownstreamJunction?.overlap_length ?? configuredOverlap} bp{typeof targetTm === 'number' ? ` · ${targetTm}°C` : ''}
                                </span>
                            )}
                        </div>

                        {selectedDownstreamJunction && (
                            <div className="flex items-center justify-between gap-2 py-2">
                                <span className="text-slate-400">Junction Seal</span>
                                <span className="rounded-full border border-emerald-500/35 bg-emerald-500/15 px-2.5 py-0.5 text-[11px] font-semibold text-emerald-200">
                                    {selectedDownstreamJunction.overlap_length} bp
                                    {typeof selectedDownstreamJunction.overlap_tm === 'number'
                                        ? ` · ${selectedDownstreamJunction.overlap_tm.toFixed(1)}°C`
                                        : ''}
                                </span>
                            </div>
                        )}

                        <div className="flex items-center justify-between gap-2 py-2">
                            <span className="text-slate-400">Solver</span>
                            <span className="rounded-full border border-blue-500/35 bg-blue-600/15 px-2.5 py-0.5 text-[11px] font-semibold text-blue-300">
                                {engineLabel || workflowLabel || 'pydna'}
                            </span>
                        </div>
                    </div>

                    {!readOnly && onMoveFragment && fragments.length > 1 && (
                        <div className="mt-auto flex gap-2 pt-2">
                            <button
                                type="button"
                                disabled={selectedIndex === 0}
                                onClick={() => onMoveFragment(selectedIndex, -1)}
                                className="flex-1 rounded-lg border border-slate-700 bg-slate-950 px-2.5 py-1.5 text-xs font-semibold text-slate-200 transition-colors hover:bg-slate-800 disabled:opacity-35"
                            >
                                ↑ Move earlier
                            </button>
                            <button
                                type="button"
                                disabled={selectedIndex === fragments.length - 1}
                                onClick={() => onMoveFragment(selectedIndex, 1)}
                                className="flex-1 rounded-lg border border-slate-700 bg-slate-950 px-2.5 py-1.5 text-xs font-semibold text-slate-200 transition-colors hover:bg-slate-800 disabled:opacity-35"
                            >
                                ↓ Move later
                            </button>
                        </div>
                    )}
                </aside>
            )}
        </div>
    );
}
