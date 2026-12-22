import { useMemo, useState } from 'react';

export interface VirtualGelFragment {
    fragmentIndex: number;
    lengthBp: number;
    label?: string;
}

export type GelStainMode = 'sybr_safe' | 'etbr' | 'inverted';
export type GelLadderId = '1kb_plus' | '100bp';

export interface VirtualGelCanvasProps {
    fragments: VirtualGelFragment[];
    sampleLabel?: string;
    selectedFragmentIndices?: number[];
    onToggleFragment?: (fragmentIndex: number) => void;
}

const LADDERS: Record<GelLadderId, { label: string; bands: number[]; brightBands: Set<number> }> = {
    '1kb_plus': {
        label: '1 kb Plus',
        bands: [10000, 8000, 6000, 5000, 4000, 3000, 2000, 1500, 1200, 1000, 900, 800, 700, 600, 500, 400, 300, 200, 100],
        brightBands: new Set([3000, 1000, 500]),
    },
    '100bp': {
        label: '100 bp',
        bands: [1517, 1200, 1000, 900, 800, 700, 600, 500, 400, 300, 200, 100],
        brightBands: new Set([1000, 500]),
    },
};

const STAIN_PALETTES: Record<GelStainMode, {
    label: string;
    bg: string;
    well: string;
    band: string;
    bandSelected: string;
    ladder: string;
    text: string;
}> = {
    sybr_safe: {
        label: 'SYBR Safe',
        bg: '#07111a',
        well: '#1e293b',
        band: '#4ade80',
        bandSelected: '#38bdf8',
        ladder: '#86efac',
        text: '#94a3b8',
    },
    etbr: {
        label: 'EtBr',
        bg: '#14080e',
        well: '#291522',
        band: '#fb7185',
        bandSelected: '#fbbf24',
        ladder: '#fda4af',
        text: '#cbd5e1',
    },
    inverted: {
        label: 'Inverted',
        bg: '#f8fafc',
        well: '#cbd5e1',
        band: '#0f172a',
        bandSelected: '#2563eb',
        ladder: '#334155',
        text: '#475569',
    },
};

/**
 * Computes normalized vertical migration [0.06 .. 0.94] for a fragment size at a given agarose %.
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

export function VirtualGelCanvas({
    fragments,
    sampleLabel = 'Digest',
    selectedFragmentIndices = [],
    onToggleFragment,
}: VirtualGelCanvasProps) {
    const [agarosePct, setAgarosePct] = useState(1.0);
    const [stainMode, setStainMode] = useState<GelStainMode>('sybr_safe');
    const [ladderId, setLadderId] = useState<GelLadderId>('1kb_plus');

    const palette = STAIN_PALETTES[stainMode];
    const ladder = LADDERS[ladderId];
    const selectedSet = useMemo(() => new Set(selectedFragmentIndices), [selectedFragmentIndices]);

    const svgWidth = 400;
    const svgHeight = 320;
    const gelTop = 36;
    const gelHeight = svgHeight - gelTop - 16;

    const sortedFragments = useMemo(
        () => [...fragments].sort((a, b) => b.lengthBp - a.lengthBp),
        [fragments],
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
        for (const fragment of sortedFragments) {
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
        const maxY = svgHeight - 8;
        for (let i = 1; i < groups.length; i += 1) {
            if (groups[i].labelY - groups[i - 1].labelY < MIN_GAP) {
                groups[i].labelY = groups[i - 1].labelY + MIN_GAP;
            }
        }
        if (groups.length > 0 && groups[groups.length - 1].labelY > maxY) {
            const shift = groups[groups.length - 1].labelY - maxY;
            for (const g of groups) g.labelY -= shift;
            for (let i = groups.length - 2; i >= 0; i -= 1) {
                if (groups[i + 1].labelY - groups[i].labelY < MIN_GAP) {
                    groups[i].labelY = groups[i + 1].labelY - MIN_GAP;
                }
            }
            if (groups[0].labelY < minY) {
                const upShift = minY - groups[0].labelY;
                for (const g of groups) g.labelY += upShift;
            }
        }
        const byRepIndex = new Map<number, { label: string; y: number; labelY: number; anySelected: boolean; count: number }>();
        for (const g of groups) {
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
    }, [agarosePct, gelHeight, gelTop, selectedSet, sortedFragments, svgHeight]);

    return (
        <section
            data-virtual-gel="true"
            aria-label="Virtual agarose gel"
            className="space-y-3 rounded-xl border border-slate-700 bg-slate-900/70 p-3 text-xs"
        >
            <div className="flex flex-wrap items-center justify-between gap-2">
                <div>
                    <h5 className="font-semibold text-slate-200">Virtual Agarose Gel</h5>
                    <p className="text-[11px] text-slate-400">
                        Click a band to highlight/select fragments ({agarosePct.toFixed(1)}% agarose)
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

            <div className="overflow-x-auto rounded-lg border border-slate-700">
                <svg
                    role="img"
                    aria-label={`Simulated ${agarosePct.toFixed(1)}% agarose gel with ${fragments.length} digest bands`}
                    viewBox={`0 0 ${svgWidth} ${svgHeight}`}
                    className="block h-auto w-full max-w-[440px]"
                    style={{ backgroundColor: palette.bg }}
                >
                    <title>Virtual agarose gel ({agarosePct.toFixed(1)}%, {ladder.label})</title>

                    {/* Lane labels */}
                    <text x="95" y="18" textAnchor="middle" fill={palette.text} fontSize="10" fontFamily="monospace">
                        {ladder.label}
                    </text>
                    <text x="235" y="18" textAnchor="middle" fill={palette.text} fontSize="10" fontFamily="monospace">
                        {sampleLabel.slice(0, 18)}
                    </text>

                    {/* Loading wells */}
                    <rect x="65" y="24" width="60" height="8" rx="2" fill={palette.well} />
                    <rect x="200" y="24" width="70" height="8" rx="2" fill={palette.well} />

                    {/* Ladder bands */}
                    {ladder.bands.map((bp) => {
                        const y = gelTop + computeGelMigrationFraction(bp, agarosePct) * gelHeight;
                        const isBright = ladder.brightBands.has(bp);
                        return (
                            <g key={`ladder-${bp}`} data-gel-ladder-band={bp}>
                                <rect
                                    x="68"
                                    y={y - (isBright ? 2 : 1.25)}
                                    width="54"
                                    height={isBright ? 4 : 2.5}
                                    rx="1"
                                    fill={palette.ladder}
                                    opacity={isBright ? 0.95 : 0.65}
                                />
                                {(isBright || bp === 10000 || bp === 100) && (
                                    <text x="58" y={y + 3} textAnchor="end" fill={palette.text} fontSize="9" fontFamily="monospace">
                                        {formatBandBp(bp)}
                                    </text>
                                )}
                            </g>
                        );
                    })}

                    {/* Sample digest bands */}
                    {sortedFragments.map((fragment) => {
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
                                    opacity={isSelected ? 1 : 0.88}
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
                </svg>
            </div>
        </section>
    );
}

export default VirtualGelCanvas;
