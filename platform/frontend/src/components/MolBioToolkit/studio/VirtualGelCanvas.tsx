import { useId, useMemo, useState } from 'react';

export interface VirtualGelFragment {
    fragmentIndex: number;
    lengthBp: number;
    label?: string;
}

export interface VirtualGelComparisonLane {
    label: string;
    fragments: VirtualGelFragment[];
    highlight?: boolean;
}

export type GelStainMode = 'sybr_safe' | 'etbr' | 'inverted';
export type GelLadderId = '1kb_plus' | '100bp';

export interface VirtualGelCanvasProps {
    fragments: VirtualGelFragment[];
    sampleLabel?: string;
    selectedFragmentIndices?: number[];
    onToggleFragment?: (fragmentIndex: number) => void;
    comparisonLanes?: VirtualGelComparisonLane[];
    selectedBandSummary?: string;
}

const LADDERS: Record<GelLadderId, {
    label: string;
    shortBadge: string;
    bands: number[];
    brightBands: Set<number>;
    labeledBands: Set<number>;
}> = {
    '1kb_plus': {
        label: '1 kb Plus',
        shortBadge: 'NEB 1 KB PLUS',
        bands: [10000, 8000, 6000, 5000, 4000, 3000, 2000, 1500, 1200, 1000, 900, 800, 700, 600, 500, 400, 300, 200, 100],
        brightBands: new Set([3000, 1000, 500]),
        labeledBands: new Set([10000, 6000, 3000, 1500, 1000, 500, 100]),
    },
    '100bp': {
        label: '100 bp',
        shortBadge: 'NEB 100 BP',
        bands: [1517, 1200, 1000, 900, 800, 700, 600, 500, 400, 300, 200, 100],
        brightBands: new Set([1000, 500]),
        labeledBands: new Set([1517, 1000, 500, 200, 100]),
    },
};

const STAIN_PALETTES: Record<GelStainMode, {
    label: string;
    bg: string;
    well: string;
    wellHighlight: string;
    divider: string;
    band: string;
    comparisonBand: string;
    bandSelected: string;
    ladder: string;
    text: string;
    headerHighlight: string;
    dark: boolean;
}> = {
    sybr_safe: {
        label: 'SYBR Safe',
        bg: '#060e1a',
        well: '#1e293b',
        wellHighlight: '#334155',
        divider: '#1e293b',
        band: '#2dd4bf',
        comparisonBand: '#38bdf8',
        bandSelected: '#fbbf24',
        ladder: '#5eead4',
        text: '#94a3b8',
        headerHighlight: '#fbbf24',
        dark: true,
    },
    etbr: {
        label: 'EtBr',
        bg: '#14080e',
        well: '#291522',
        wellHighlight: '#472139',
        divider: '#2d1624',
        band: '#fb7185',
        comparisonBand: '#f472b6',
        bandSelected: '#fbbf24',
        ladder: '#fda4af',
        text: '#cbd5e1',
        headerHighlight: '#fbbf24',
        dark: true,
    },
    inverted: {
        label: 'Inverted',
        bg: '#f8fafc',
        well: '#cbd5e1',
        wellHighlight: '#94a3b8',
        divider: '#e2e8f0',
        band: '#0f172a',
        comparisonBand: '#334155',
        bandSelected: '#2563eb',
        ladder: '#334155',
        text: '#475569',
        headerHighlight: '#1d4ed8',
        dark: false,
    },
};

/**
 * Computes normalized vertical migration [0.08 .. 0.92] for a fragment size at a given agarose %.
 * Higher agarose % increases the retardation slope on larger fragments.
 */
export function computeGelMigrationFraction(lengthBp: number, agarosePct: number): number {
    const safeBp = Math.max(50, Math.min(25000, lengthBp));
    const logMin = Math.log10(80);
    const logMax = Math.log10(15000);
    const norm = (Math.log10(safeBp) - logMin) / (logMax - logMin); // 0 = tiny (bottom), 1 = huge (top)
    // Agarose concentration shifts resolution: higher % compresses large bands closer to wells.
    const gamma = 0.75 + (agarosePct - 0.8) * 0.45;
    const adjusted = Math.pow(Math.max(0, Math.min(1, norm)), 1 / gamma);
    return 0.08 + (1 - adjusted) * 0.84;
}

function formatBandBp(bp: number): string {
    return bp >= 1000 ? `${(bp / 1000).toFixed(bp % 1000 === 0 ? 0 : 1)} kb` : `${bp} bp`;
}

function truncateLaneLabel(label: string, maxLen: number): string {
    return label.length > maxLen ? `${label.slice(0, maxLen - 1)}…` : label;
}

export function VirtualGelCanvas({
    fragments,
    sampleLabel = 'Digest',
    selectedFragmentIndices = [],
    onToggleFragment,
    comparisonLanes,
    selectedBandSummary,
}: VirtualGelCanvasProps) {
    const [agarosePct, setAgarosePct] = useState(1.0);
    const [stainMode, setStainMode] = useState<GelStainMode>('sybr_safe');
    const [ladderId, setLadderId] = useState<GelLadderId>('1kb_plus');
    const filterUid = useId().replace(/:/g, '');

    const palette = STAIN_PALETTES[stainMode];
    const ladder = LADDERS[ladderId];
    const selectedSet = useMemo(() => new Set(selectedFragmentIndices), [selectedFragmentIndices]);

    const hasComparisonLanes = Boolean(comparisonLanes && comparisonLanes.length > 0);
    const highlightedLaneIndex = useMemo(() => {
        if (!comparisonLanes || comparisonLanes.length === 0) return -1;
        const explicit = comparisonLanes.findIndex((lane) => lane.highlight);
        return explicit >= 0 ? explicit : comparisonLanes.length - 1;
    }, [comparisonLanes]);

    const activeFragments = useMemo(() => {
        if (hasComparisonLanes && comparisonLanes && highlightedLaneIndex >= 0) {
            return comparisonLanes[highlightedLaneIndex]?.fragments ?? fragments;
        }
        return fragments;
    }, [comparisonLanes, fragments, hasComparisonLanes, highlightedLaneIndex]);

    const svgHeight = 324;
    const gelTop = 40;
    const gelHeight = svgHeight - gelTop - 16;

    const laneCount = hasComparisonLanes && comparisonLanes ? comparisonLanes.length : 1;
    const lanePitch = 68;
    const laneWellWidth = 52;
    const laneBandWidth = 46;
    const firstComparisonX = 122;

    const svgWidth = hasComparisonLanes
        ? Math.max(400, firstComparisonX + (laneCount - 1) * lanePitch + laneWellWidth + 124)
        : 400;

    const sortedActiveFragments = useMemo(
        () => [...activeFragments].sort((a, b) => b.lengthBp - a.lengthBp),
        [activeFragments],
    );

    // Group co-migrating identical-length fragments and stagger close band labels so SVG text never collides.
    const bandLabelLayout = useMemo(() => {
        const groups: Array<{
            lengthBp: number;
            indices: number[];
            y: number;
            labelY: number;
            anySelected: boolean;
        }> = [];
        for (const fragment of sortedActiveFragments) {
            const y = gelTop + computeGelMigrationFraction(fragment.lengthBp, agarosePct) * gelHeight;
            const last = groups[groups.length - 1];
            if (last && last.lengthBp === fragment.lengthBp) {
                last.indices.push(fragment.fragmentIndex);
                if (selectedSet.has(fragment.fragmentIndex)) last.anySelected = true;
            } else {
                groups.push({
                    lengthBp: fragment.lengthBp,
                    indices: [fragment.fragmentIndex],
                    y,
                    labelY: y,
                    anySelected: selectedSet.has(fragment.fragmentIndex),
                });
            }
        }
        const MIN_GAP = 12;
        const minY = gelTop + 6;
        const maxY = svgHeight - 10;
        const maxLabels = Math.max(4, Math.floor((maxY - minY) / MIN_GAP));
        // When a dense multi-enzyme digest produces more unique bands than fit vertically,
        // label selected bands plus the largest distinct bands so SVG text never overflows the gel.
        const labeledGroups = groups.length <= maxLabels
            ? groups
            : [
                ...groups.filter((g) => g.anySelected),
                ...groups.filter((g) => !g.anySelected).slice(0, Math.max(0, maxLabels - groups.filter((g) => g.anySelected).length)),
            ].sort((a, b) => a.y - b.y);
        for (let i = 1; i < labeledGroups.length; i += 1) {
            if (labeledGroups[i].labelY - labeledGroups[i - 1].labelY < MIN_GAP) {
                labeledGroups[i].labelY = labeledGroups[i - 1].labelY + MIN_GAP;
            }
        }
        if (labeledGroups.length > 0 && labeledGroups[labeledGroups.length - 1].labelY > maxY) {
            const shift = labeledGroups[labeledGroups.length - 1].labelY - maxY;
            for (const g of labeledGroups) g.labelY -= shift;
            for (let i = labeledGroups.length - 2; i >= 0; i -= 1) {
                if (labeledGroups[i + 1].labelY - labeledGroups[i].labelY < MIN_GAP) {
                    labeledGroups[i].labelY = labeledGroups[i + 1].labelY - MIN_GAP;
                }
            }
            if (labeledGroups[0].labelY < minY) {
                const upShift = minY - labeledGroups[0].labelY;
                for (const g of labeledGroups) g.labelY += upShift;
            }
        }
        const byRepIndex = new Map<number, { label: string; y: number; labelY: number; anySelected: boolean; count: number }>();
        for (const g of labeledGroups) {
            const sortedIdx = [...g.indices].sort((a, b) => a - b);
            const label =
                sortedIdx.length === 1
                    ? `#${sortedIdx[0] + 1} · ${g.lengthBp.toLocaleString()} bp`
                    : `${sortedIdx.length}× ${g.lengthBp.toLocaleString()} bp (#${sortedIdx[0] + 1}–#${sortedIdx[sortedIdx.length - 1] + 1})`;
            byRepIndex.set(g.indices[0], {
                label,
                y: g.y,
                labelY: g.labelY,
                anySelected: g.anySelected,
                count: sortedIdx.length,
            });
        }
        return byRepIndex;
    }, [agarosePct, gelHeight, gelTop, selectedSet, sortedActiveFragments, svgHeight]);

    // Filter ladder ruler labels so adjacent labels stay at least 11px apart.
    const visibleLadderLabels = useMemo(() => {
        const shown = new Set<number>();
        let lastY = -Infinity;
        for (const bp of ladder.bands) {
            if (!ladder.labeledBands.has(bp)) continue;
            const y = gelTop + computeGelMigrationFraction(bp, agarosePct) * gelHeight;
            if (y - lastY >= 11) {
                shown.add(bp);
                lastY = y;
            }
        }
        return shown;
    }, [agarosePct, gelHeight, gelTop, ladder]);

    const selectedFragments = useMemo(
        () => sortedActiveFragments.filter((f) => selectedSet.has(f.fragmentIndex)),
        [selectedSet, sortedActiveFragments],
    );

    const glowFilterId = `gel-glow-${filterUid}`;
    const glowSelectedFilterId = `gel-glow-sel-${filterUid}`;

    const ladderWellX = hasComparisonLanes ? 60 : 65;
    const ladderWellW = hasComparisonLanes ? 48 : 60;
    const ladderBandX = ladderWellX + 3;
    const ladderBandW = ladderWellW - 6;
    const ladderLabelX = ladderWellX - 8;
    const ladderHeaderX = ladderWellX + ladderWellW / 2;

    const rightmostLaneRight = hasComparisonLanes
        ? firstComparisonX + (laneCount - 1) * lanePitch + laneWellWidth
        : 270;
    const activeLabelX = rightmostLaneRight + 10;

    return (
        <section
            data-virtual-gel="true"
            aria-label="Virtual agarose gel"
            className="space-y-2.5 rounded-xl border border-slate-700/90 bg-slate-900/80 p-3 text-xs"
        >
            <div className="flex flex-wrap items-start justify-between gap-2">
                <div>
                    <div className="flex flex-wrap items-center gap-2">
                        <h5 className="text-[11px] font-semibold uppercase tracking-[0.08em] text-slate-200">
                            Simulated Agarose Gel ({agarosePct.toFixed(1)}% · {palette.label})
                        </h5>
                        <span className="rounded border border-cyan-500/30 bg-cyan-500/10 px-1.5 py-0.5 font-mono text-[10px] font-semibold text-cyan-300">
                            {ladder.shortBadge}
                        </span>
                    </div>
                    <p className="mt-0.5 text-[11px] text-slate-400">
                        Click a band to inspect physical ends &amp; select fragments
                    </p>
                </div>
                <div className="flex flex-wrap items-center gap-2">
                    <label className="flex items-center gap-1.5 text-slate-300">
                        <span>Ladder</span>
                        <select
                            aria-label="Gel ladder"
                            value={ladderId}
                            onChange={(event) => setLadderId(event.target.value as GelLadderId)}
                            className="rounded border border-slate-600 bg-slate-800 px-2 py-1 text-xs text-slate-200"
                        >
                            <option value="1kb_plus">1 kb Plus</option>
                            <option value="100bp">100 bp</option>
                        </select>
                    </label>
                    <label className="flex items-center gap-1.5 text-slate-300">
                        <span>Stain</span>
                        <select
                            aria-label="Gel stain mode"
                            value={stainMode}
                            onChange={(event) => setStainMode(event.target.value as GelStainMode)}
                            className="rounded border border-slate-600 bg-slate-800 px-2 py-1 text-xs text-slate-200"
                        >
                            <option value="sybr_safe">SYBR Safe</option>
                            <option value="etbr">EtBr</option>
                            <option value="inverted">Inverted</option>
                        </select>
                    </label>
                </div>
            </div>

            <label className="flex items-center gap-3 text-slate-300">
                <span className="shrink-0">Agarose %</span>
                <input
                    aria-label="Agarose percentage"
                    type="range"
                    min={0.8}
                    max={2.0}
                    step={0.1}
                    value={agarosePct}
                    onChange={(event) => setAgarosePct(Number(event.target.value))}
                    className="flex-1 accent-cyan-500"
                />
                <span className="w-10 text-right font-mono">{agarosePct.toFixed(1)}%</span>
            </label>

            <div className="overflow-x-auto rounded-lg border border-slate-700/90">
                <svg
                    role="img"
                    aria-label={`Simulated ${agarosePct.toFixed(1)}% agarose gel with ${activeFragments.length} digest bands`}
                    viewBox={`0 0 ${svgWidth} ${svgHeight}`}
                    className={hasComparisonLanes ? 'block h-auto w-full min-w-[380px]' : 'block h-auto w-full max-w-[440px]'}
                    style={{ backgroundColor: palette.bg }}
                >
                    <title>Virtual agarose gel ({agarosePct.toFixed(1)}%, {ladder.label})</title>
                    {palette.dark && (
                        <defs>
                            <filter id={glowFilterId} x="-25%" y="-80%" width="150%" height="260%">
                                <feGaussianBlur stdDeviation="1.8" result="blur" />
                                <feMerge>
                                    <feMergeNode in="blur" />
                                    <feMergeNode in="SourceGraphic" />
                                </feMerge>
                            </filter>
                            <filter id={glowSelectedFilterId} x="-35%" y="-110%" width="170%" height="320%">
                                <feGaussianBlur stdDeviation="2.8" result="blur" />
                                <feMerge>
                                    <feMergeNode in="blur" />
                                    <feMergeNode in="SourceGraphic" />
                                </feMerge>
                            </filter>
                        </defs>
                    )}

                    {/* Ladder header & well */}
                    <text
                        x={ladderHeaderX}
                        y="18"
                        textAnchor="middle"
                        fill={palette.text}
                        fontSize="10"
                        fontFamily="monospace"
                    >
                        {hasComparisonLanes ? 'Ladder' : ladder.label}
                    </text>
                    <rect x={ladderWellX} y="25" width={ladderWellW} height="7" rx="2" fill={palette.well} />

                    {/* Ladder bands */}
                    {ladder.bands.map((bp) => {
                        const y = gelTop + computeGelMigrationFraction(bp, agarosePct) * gelHeight;
                        const isBright = ladder.brightBands.has(bp);
                        return (
                            <g key={`ladder-${bp}`} data-gel-ladder-band={bp}>
                                <rect
                                    x={ladderBandX}
                                    y={y - (isBright ? 2 : 1.25)}
                                    width={ladderBandW}
                                    height={isBright ? 4 : 2.5}
                                    rx="1.2"
                                    fill={palette.ladder}
                                    opacity={isBright ? 0.95 : 0.58}
                                    filter={palette.dark && isBright ? `url(#${glowFilterId})` : undefined}
                                />
                                {visibleLadderLabels.has(bp) && (
                                    <text
                                        x={ladderLabelX}
                                        y={y + 3}
                                        textAnchor="end"
                                        fill={palette.text}
                                        fontSize="9"
                                        fontFamily="monospace"
                                    >
                                        {formatBandBp(bp)}
                                    </text>
                                )}
                            </g>
                        );
                    })}

                    {/* Single-lane default mode (100% backward compatible) */}
                    {!hasComparisonLanes && (
                        <>
                            <text x="235" y="18" textAnchor="middle" fill={palette.headerHighlight} fontSize="10" fontFamily="monospace" fontWeight="600">
                                {truncateLaneLabel(sampleLabel, 18)}
                            </text>
                            <rect x="200" y="25" width="70" height="7" rx="2" fill={palette.wellHighlight} />
                            {sortedActiveFragments.map((fragment) => {
                                const y = gelTop + computeGelMigrationFraction(fragment.lengthBp, agarosePct) * gelHeight;
                                const isSelected = selectedSet.has(fragment.fragmentIndex);
                                const thickness = Math.max(2.5, Math.min(6, 2 + Math.log10(Math.max(100, fragment.lengthBp)) * 0.8));
                                return (
                                    <g
                                        key={`frag-${fragment.fragmentIndex}`}
                                        data-gel-band={fragment.fragmentIndex}
                                        data-band-bp={fragment.lengthBp}
                                        data-selected={isSelected ? 'true' : 'false'}
                                        role="button"
                                        tabIndex={0}
                                        aria-label={`Fragment #${fragment.fragmentIndex + 1}, ${fragment.lengthBp} bp`}
                                        onClick={() => onToggleFragment?.(fragment.fragmentIndex)}
                                        onKeyDown={(event) => {
                                            if (event.key === 'Enter' || event.key === ' ') {
                                                event.preventDefault();
                                                onToggleFragment?.(fragment.fragmentIndex);
                                            }
                                        }}
                                        style={{ cursor: onToggleFragment ? 'pointer' : 'default' }}
                                    >
                                        <rect
                                            x="202"
                                            y={y - thickness / 2}
                                            width="66"
                                            height={thickness}
                                            rx="1.5"
                                            fill={isSelected ? palette.bandSelected : palette.band}
                                            opacity={isSelected ? 1 : 0.9}
                                            filter={palette.dark ? `url(#${isSelected ? glowSelectedFilterId : glowFilterId})` : undefined}
                                        />
                                        {(() => {
                                            const meta = bandLabelLayout.get(fragment.fragmentIndex);
                                            if (!meta) return null;
                                            const displaced = Math.abs(meta.labelY - meta.y) > 1.5;
                                            return (
                                                <>
                                                    {displaced && (
                                                        <line
                                                            x1="270"
                                                            y1={meta.y}
                                                            x2="278"
                                                            y2={meta.labelY}
                                                            stroke={meta.anySelected ? palette.bandSelected : palette.text}
                                                            strokeOpacity="0.45"
                                                            strokeWidth="0.9"
                                                        />
                                                    )}
                                                    <text
                                                        x="280"
                                                        y={meta.labelY + 3}
                                                        fill={meta.anySelected ? palette.bandSelected : palette.text}
                                                        fontSize="9"
                                                        fontFamily="monospace"
                                                    >
                                                        {meta.label}
                                                    </text>
                                                </>
                                            );
                                        })()}
                                    </g>
                                );
                            })}
                        </>
                    )}

                    {/* Multi-lane comparison mode (Ladder | Uncut | Enz 1 | ... | Combined) */}
                    {hasComparisonLanes && comparisonLanes && comparisonLanes.map((lane, laneIdx) => {
                        const isHighlighted = laneIdx === highlightedLaneIndex;
                        const laneX = firstComparisonX + laneIdx * lanePitch;
                        const laneCenterX = laneX + laneWellWidth / 2;
                        const bandX = laneX + (laneWellWidth - laneBandWidth) / 2;
                        const laneRight = laneX + laneWellWidth;
                        const laneSorted = isHighlighted
                            ? sortedActiveFragments
                            : [...lane.fragments].sort((a, b) => b.lengthBp - a.lengthBp);

                        return (
                            <g
                                key={`lane-${laneIdx}-${lane.label}`}
                                data-gel-comparison-lane={!isHighlighted ? lane.label : undefined}
                                data-gel-active-lane={isHighlighted ? lane.label : undefined}
                            >
                                {/* Subtle column divider */}
                                <line
                                    x1={laneX - 7}
                                    y1="24"
                                    x2={laneX - 7}
                                    y2={svgHeight - 10}
                                    stroke={palette.divider}
                                    strokeWidth="1"
                                    strokeOpacity="0.6"
                                />
                                {/* Subtle lane track tint on highlighted combined lane */}
                                {isHighlighted && (
                                    <rect
                                        x={laneX - 4}
                                        y="22"
                                        width={laneWellWidth + 8}
                                        height={svgHeight - 30}
                                        rx="4"
                                        fill={palette.headerHighlight}
                                        fillOpacity={palette.dark ? '0.04' : '0.05'}
                                    />
                                )}
                                {/* Lane header */}
                                <text
                                    x={laneCenterX}
                                    y="18"
                                    textAnchor="middle"
                                    fill={isHighlighted ? palette.headerHighlight : palette.text}
                                    fontSize="9.5"
                                    fontFamily="monospace"
                                    fontWeight={isHighlighted ? '600' : '400'}
                                >
                                    <title>{lane.label}</title>
                                    {truncateLaneLabel(lane.label, 10)}
                                </text>
                                {/* Loading well */}
                                <rect
                                    x={laneX}
                                    y="25"
                                    width={laneWellWidth}
                                    height="7"
                                    rx="2"
                                    fill={isHighlighted ? palette.wellHighlight : palette.well}
                                />

                                {/* Bands */}
                                {isHighlighted ? laneSorted.map((fragment) => {
                                    const y = gelTop + computeGelMigrationFraction(fragment.lengthBp, agarosePct) * gelHeight;
                                    const isSelected = selectedSet.has(fragment.fragmentIndex);
                                    const thickness = Math.max(2.6, Math.min(6, 2 + Math.log10(Math.max(100, fragment.lengthBp)) * 0.8));
                                    return (
                                        <g
                                            key={`frag-${fragment.fragmentIndex}`}
                                            data-gel-band={fragment.fragmentIndex}
                                            data-band-bp={fragment.lengthBp}
                                            data-selected={isSelected ? 'true' : 'false'}
                                            role="button"
                                            tabIndex={0}
                                            aria-label={`Fragment #${fragment.fragmentIndex + 1}, ${fragment.lengthBp} bp`}
                                            onClick={() => onToggleFragment?.(fragment.fragmentIndex)}
                                            onKeyDown={(event) => {
                                                if (event.key === 'Enter' || event.key === ' ') {
                                                    event.preventDefault();
                                                    onToggleFragment?.(fragment.fragmentIndex);
                                                }
                                            }}
                                            style={{ cursor: onToggleFragment ? 'pointer' : 'default' }}
                                        >
                                            <rect
                                                x={bandX}
                                                y={y - thickness / 2}
                                                width={laneBandWidth}
                                                height={thickness}
                                                rx="1.5"
                                                fill={isSelected ? palette.bandSelected : palette.band}
                                                opacity={isSelected ? 1 : 0.9}
                                                filter={palette.dark ? `url(#${isSelected ? glowSelectedFilterId : glowFilterId})` : undefined}
                                            />
                                            {(() => {
                                                const meta = bandLabelLayout.get(fragment.fragmentIndex);
                                                if (!meta) return null;
                                                const displaced = Math.abs(meta.labelY - meta.y) > 1.5 || laneIdx < laneCount - 1;
                                                return (
                                                    <>
                                                        {displaced && (
                                                            <line
                                                                x1={laneRight + 1}
                                                                y1={meta.y}
                                                                x2={activeLabelX - 3}
                                                                y2={meta.labelY}
                                                                stroke={meta.anySelected ? palette.bandSelected : palette.text}
                                                                strokeOpacity="0.45"
                                                                strokeWidth="0.9"
                                                            />
                                                        )}
                                                        <text
                                                            x={activeLabelX}
                                                            y={meta.labelY + 3}
                                                            fill={meta.anySelected ? palette.bandSelected : palette.text}
                                                            fontSize="9"
                                                            fontFamily="monospace"
                                                        >
                                                            {meta.label}
                                                        </text>
                                                    </>
                                                );
                                            })()}
                                        </g>
                                    );
                                }) : laneSorted.map((fragment, idx) => {
                                    const y = gelTop + computeGelMigrationFraction(fragment.lengthBp, agarosePct) * gelHeight;
                                    const thickness = Math.max(2.4, Math.min(5.5, 1.9 + Math.log10(Math.max(100, fragment.lengthBp)) * 0.75));
                                    return (
                                        <g
                                            key={`cmp-${laneIdx}-${idx}-${fragment.lengthBp}`}
                                            data-gel-comparison-band={fragment.lengthBp}
                                        >
                                            <title>{`${lane.label}: ${fragment.lengthBp.toLocaleString()} bp`}</title>
                                            <rect
                                                x={bandX}
                                                y={y - thickness / 2}
                                                width={laneBandWidth}
                                                height={thickness}
                                                rx="1.5"
                                                fill={palette.comparisonBand}
                                                opacity="0.82"
                                                filter={palette.dark ? `url(#${glowFilterId})` : undefined}
                                            />
                                        </g>
                                    );
                                })}
                            </g>
                        );
                    })}
                </svg>
            </div>

            {(selectedFragments.length > 0 || selectedBandSummary) && (
                <div className="flex flex-wrap items-center justify-between gap-2 rounded-lg border border-slate-800 bg-slate-950/60 px-2.5 py-1.5 text-[11px]">
                    <span className="text-slate-300">
                        <span className="text-slate-400">Selected Band: </span>
                        {selectedFragments.length > 0
                            ? selectedFragments
                                .map((f) => `${f.lengthBp.toLocaleString()} bp (#${f.fragmentIndex + 1})`)
                                .join(', ')
                            : 'Click any band to select'}
                    </span>
                    {selectedBandSummary && (
                        <span className="font-mono text-cyan-300">{selectedBandSummary}</span>
                    )}
                </div>
            )}
        </section>
    );
}

export default VirtualGelCanvas;
