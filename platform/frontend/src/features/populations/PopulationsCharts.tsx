import type { CSSProperties, KeyboardEvent } from 'react';
import { BMS_CONTROL, BMS_PANEL_SURFACE_SOFT } from '../../components/ui/bmsStyle';
import { themedInsetStyle, themedMutedInsetStyle, themedSelectedStyle } from '../../components/ProteinDesignWorkflow';
import { useThemeColors } from '../../components/useThemeColors';
import type { PopulationGroupResult, PopulationObservationRow, PopulationReconciliation } from '../../lib/api/populations';
import {
    displayUnitSymbol,
    formatContrastPp,
    formatFractionPct,
    orientContrast,
    type NormalizedOccupancyRow,
    type NormalizedReplicaTrace,
} from './populationsTypes';

interface OccupancyAndContrastChartsProps {
    rows: NormalizedOccupancyRow[];
    groupNames: string[];
    eventMode: string;
    selectedState: string | null;
    onSelectState: (state: string) => void;
    swapContrast: boolean;
    onToggleSwapContrast: () => void;
}

const GROUP_MARKERS = ['●', '◆', '■', '▲'] as const;

function stateToneCss(state: string, isOther: boolean, isUnknown: boolean): string {
    if (isUnknown) return 'var(--error)';
    if (isOther) return 'var(--warning)';
    const lower = state.toLowerCase();
    if (lower.includes('open') || lower.includes('active') || lower.includes('bound')) return 'var(--success)';
    if (lower.includes('closed') || lower.includes('inactive')) return 'var(--accent-primary)';
    return 'var(--accent-secondary)';
}

function groupColorCss(idx: number, hasInterval: boolean): string {
    if (!hasInterval) return 'var(--warning)';
    if (idx === 0) return 'var(--accent-primary)';
    if (idx === 1) return 'var(--success)';
    if (idx === 2) return 'var(--accent-secondary)';
    return 'var(--link)';
}

export function OccupancyAndContrastCharts({
    rows,
    groupNames,
    eventMode,
    selectedState,
    onSelectState,
    swapContrast,
    onToggleSwapContrast,
}: OccupancyAndContrastChartsProps) {
    const colors = useThemeColors();

    const maxAbsContrastPp = Math.max(
        40,
        ...rows.flatMap((row) => {
            if (!row.contrast) return [];
            const oriented = orientContrast(row.contrast, swapContrast);
            const vals = [oriented.difference, oriented.low, oriented.high]
                .filter((v): v is number => v !== null && Number.isFinite(v))
                .map((v) => Math.abs(v * 100));
            return vals;
        }),
    );
    const contrastLimit = Math.min(100, Math.ceil(maxAbsContrastPp / 10) * 10);

    const primaryContrast = rows.find((r) => r.contrast)?.contrast;
    const orientedHeaderContrast = primaryContrast ? orientContrast(primaryContrast, swapContrast) : null;
    const contrastDirectionLabel = orientedHeaderContrast
        ? `${orientedHeaderContrast.rightGroup} − ${orientedHeaderContrast.leftGroup} (pp)`
        : 'Right − Left (pp)';

    const handleRowKeyDown = (event: KeyboardEvent<HTMLButtonElement>, index: number) => {
        if (event.key === 'ArrowDown') {
            event.preventDefault();
            const next = rows[(index + 1) % rows.length];
            if (next) onSelectState(next.key);
        } else if (event.key === 'ArrowUp') {
            event.preventDefault();
            const prev = rows[(index - 1 + rows.length) % rows.length];
            if (prev) onSelectState(prev.key);
        }
    };

    if (rows.length === 0) {
        return (
            <div
                className={`p-4 text-xs text-[var(--text-secondary)] ${BMS_PANEL_SURFACE_SOFT}`}
                data-testid="populations-empty-charts"
            >
                No persisted state occupancy rows available for this view.
            </div>
        );
    }

    return (
        <div
            className="grid grid-cols-1 gap-3 xl:grid-cols-[minmax(0,1.48fr)_minmax(0,1fr)]"
            data-testid="populations-occupancy-contrast-grid"
        >
            {/* Fixed 0-100% State Occupancy Panel */}
            <section
                aria-label="State Occupancy (0-100%)"
                className={`flex flex-col p-3 ${BMS_PANEL_SURFACE_SOFT}`}
            >
                <div className="mb-1 flex items-center justify-between gap-2">
                    <h3 className="text-xs font-bold text-[var(--text-primary)]">State Occupancy (0–100%)</h3>
                    <span className="text-[11px] text-[var(--text-muted)]">
                        {eventMode === 'overlapping' ? 'Overlapping binary events' : eventMode === 'binary' ? 'Binary question' : 'Exclusive partition'}
                    </span>
                </div>
                <div className="mb-2 flex flex-wrap items-center gap-3 text-[11px] text-[var(--text-secondary)]">
                    {groupNames.map((g, idx) => {
                        const samplePoint = rows.find((r) => !r.isUnknown)?.groups[idx];
                        const hasCi = Boolean(samplePoint && samplePoint.low !== null && samplePoint.high !== null);
                        const methodLabel = samplePoint?.method ? ` (${samplePoint.method})` : hasCi ? '' : ' (descriptive · no CI)';
                        return (
                            <span key={g} className="inline-flex items-center gap-1">
                                <span style={{ color: groupColorCss(idx, hasCi) }} aria-hidden="true">
                                    {GROUP_MARKERS[idx % GROUP_MARKERS.length]}
                                </span>
                                <span>{g}{methodLabel}</span>
                            </span>
                        );
                    })}
                </div>

                {/* Fixed 0-100% scale header */}
                <div
                    className="mb-1 grid grid-cols-[minmax(76px,98px)_minmax(0,1fr)_minmax(96px,128px)] items-center gap-2 px-1.5 text-[10px] tabular-nums text-[var(--text-muted)]"
                    data-testid="occupancy-axis-0-100"
                >
                    <span>State</span>
                    <div className="relative h-3.5">
                        <span className="absolute left-0 top-0">0%</span>
                        <span className="absolute left-1/4 top-0 hidden -translate-x-1/2 sm:inline">25%</span>
                        <span className="absolute left-1/2 top-0 -translate-x-1/2">50%</span>
                        <span className="absolute left-3/4 top-0 hidden -translate-x-1/2 sm:inline">75%</span>
                        <span className="absolute right-0 top-0">100%</span>
                    </div>
                    <span className="text-right">Estimate · n/N</span>
                </div>

                <div className="space-y-1">
                    {rows.map((row, rowIndex) => {
                        const isSelected = selectedState === row.key;
                        const rowStyle: CSSProperties = isSelected
                            ? themedSelectedStyle('var(--accent-primary)')
                            : { backgroundColor: 'transparent', borderColor: 'transparent' };
                        return (
                            <button
                                key={row.key}
                                type="button"
                                aria-pressed={isSelected}
                                data-testid={`occupancy-row-${row.key}`}
                                data-state-kind={row.isUnknown ? 'unknown' : row.isOther ? 'other' : 'named'}
                                onClick={() => onSelectState(row.key)}
                                onKeyDown={(e) => handleRowKeyDown(e, rowIndex)}
                                className="grid min-h-[48px] w-full grid-cols-[minmax(76px,98px)_minmax(0,1fr)_minmax(96px,128px)] items-center gap-2 rounded-lg border px-1.5 py-1.5 text-left transition-colors focus-visible:outline-2"
                                style={rowStyle}
                            >
                                <div className="min-w-0">
                                    <div className="flex items-center gap-1 text-xs font-semibold text-[var(--text-primary)]">
                                        <span className="truncate">{row.label}</span>
                                        {row.isOther && (
                                            <span
                                                className="rounded-full border px-1 text-[9px] font-semibold"
                                                style={themedMutedInsetStyle}
                                            >
                                                Other
                                            </span>
                                        )}
                                        {row.isUnknown && (
                                            <span
                                                className="rounded-full border px-1 text-[9px] font-semibold"
                                                style={{
                                                    borderColor: 'color-mix(in srgb, var(--error) 48%, var(--border-primary))',
                                                    backgroundColor: 'color-mix(in srgb, var(--error) 12%, transparent)',
                                                    color: 'var(--error)',
                                                }}
                                            >
                                                Excluded
                                            </span>
                                        )}
                                    </div>
                                    <div className="truncate text-[10px] text-[var(--text-muted)]" title={row.ruleSummary}>
                                        {row.ruleSummary}
                                    </div>
                                </div>

                                {/* Fixed 0-100% horizontal track */}
                                {row.isUnknown ? (
                                    <div
                                        className="flex h-7 items-center justify-center rounded-md border border-dashed px-2 text-[10px] text-[var(--text-muted)]"
                                        style={{
                                            borderColor: 'color-mix(in srgb, var(--error) 42%, var(--border-primary))',
                                            backgroundColor: 'color-mix(in srgb, var(--error) 8%, var(--bg-primary))',
                                        }}
                                    >
                                        Not evaluable (excluded from eligible denominator; Unknown ≠ Other)
                                    </div>
                                ) : (
                                    <div
                                        className="relative h-7 rounded-md border"
                                        style={{
                                            borderColor: 'var(--border-primary)',
                                            backgroundColor: 'color-mix(in srgb, var(--bg-tertiary) 55%, var(--bg-primary))',
                                        }}
                                    >
                                        {[25, 50, 75].map((pct) => (
                                            <div
                                                key={pct}
                                                className="pointer-events-none absolute bottom-0 top-0 w-px"
                                                style={{ left: `${pct}%`, backgroundColor: 'color-mix(in srgb, var(--border-secondary) 55%, transparent)' }}
                                            />
                                        ))}
                                        {row.groups.map((pt, gIdx) => {
                                            if (pt.fraction === null || !Number.isFinite(pt.fraction)) return null;
                                            const hasCi = pt.low !== null && pt.high !== null && Number.isFinite(pt.low) && Number.isFinite(pt.high);
                                            const color = groupColorCss(gIdx, hasCi);
                                            const pct = Math.max(0, Math.min(100, pt.fraction * 100));
                                            const loPct = hasCi ? Math.max(0, Math.min(100, (pt.low as number) * 100)) : null;
                                            const hiPct = hasCi ? Math.max(0, Math.min(100, (pt.high as number) * 100)) : null;
                                            const laneTop = row.groups.length <= 1 ? 12 : (gIdx === 0 ? 7 : Math.min(20, 7 + gIdx * 8));
                                            return (
                                                <div key={pt.group}>
                                                    {hasCi && loPct !== null && hiPct !== null && (
                                                        <div
                                                            data-testid={`ci-bar-${row.key}-${pt.group}`}
                                                            className="pointer-events-none absolute h-[3px] rounded-sm"
                                                            style={{
                                                                left: `${loPct}%`,
                                                                width: `${Math.max(0.8, hiPct - loPct)}%`,
                                                                top: `${laneTop}px`,
                                                                backgroundColor: color,
                                                            }}
                                                        />
                                                    )}
                                                    <div
                                                        data-testid={`point-${row.key}-${pt.group}`}
                                                        className="pointer-events-none absolute h-2.5 w-2.5 -translate-x-1/2 -translate-y-1/2"
                                                        style={{
                                                            left: `${pct}%`,
                                                            top: `${laneTop + 1.5}px`,
                                                            backgroundColor: color,
                                                            border: `1.5px solid ${colors.bgPrimary}`,
                                                            borderRadius: gIdx === 0 ? '9999px' : '2px',
                                                            transform: gIdx === 1
                                                                ? 'translate(-50%, -50%) rotate(45deg)'
                                                                : 'translate(-50%, -50%)',
                                                        }}
                                                    />
                                                </div>
                                            );
                                        })}
                                    </div>
                                )}

                                <div className="text-right text-[10.5px] tabular-nums">
                                    {row.isUnknown ? (
                                        <>
                                            <div className="font-semibold text-[var(--error)]">
                                                {row.groups.reduce((acc, g) => acc + (g.excludedCount ?? 0), 0)} excluded
                                            </div>
                                            <div className="text-[10px] text-[var(--text-muted)]">No occupancy CI</div>
                                        </>
                                    ) : (
                                        <>
                                            <div className="flex flex-wrap justify-end gap-x-1.5 font-semibold">
                                                {row.groups.map((pt, gIdx) => {
                                                    const hasCi = pt.low !== null && pt.high !== null;
                                                    return (
                                                        <span key={pt.group} style={{ color: groupColorCss(gIdx, hasCi) }}>
                                                            {GROUP_MARKERS[gIdx % GROUP_MARKERS.length]} {formatFractionPct(pt.fraction)}
                                                        </span>
                                                    );
                                                })}
                                            </div>
                                            <div className="truncate text-[10px] text-[var(--text-muted)]">
                                                {row.groups.map((pt) => {
                                                    const hasCi = pt.low !== null && pt.high !== null;
                                                    const countPart = pt.positiveCount !== null && pt.eligibleCount !== null
                                                        ? `${pt.positiveCount}/${pt.eligibleCount}`
                                                        : pt.replicaCount !== null
                                                            ? `${pt.replicaCount} repl`
                                                            : pt.group;
                                                    return hasCi ? countPart : `${countPart} · CI N/A`;
                                                }).join(' · ')}
                                            </div>
                                        </>
                                    )}
                                </div>
                            </button>
                        );
                    })}
                </div>
            </section>

            {/* Row-aligned Zero-Centered Signed Contrast Panel */}
            <section
                aria-label="Signed Contrast (percentage points)"
                className={`flex flex-col p-3 ${BMS_PANEL_SURFACE_SOFT}`}
            >
                <div className="mb-1 flex items-center justify-between gap-2">
                    <h3 className="text-xs font-bold text-[var(--text-primary)]">Signed Contrast</h3>
                    <button
                        type="button"
                        data-testid="btn-swap-contrast"
                        onClick={onToggleSwapContrast}
                        className={`px-2 py-0.5 text-[11px] font-medium text-[var(--text-primary)] transition-colors ${BMS_CONTROL}`}
                    >
                        Swap ⇄
                    </button>
                </div>
                <div
                    className="mb-2 flex items-center justify-between text-[11px] text-[var(--text-secondary)]"
                    data-testid="contrast-direction-label"
                >
                    <span>{contrastDirectionLabel}</span>
                    <span className="text-[10px] text-[var(--text-muted)]">[L, U] → [−U, −L]</span>
                </div>

                {/* Zero-centered axis header */}
                <div
                    className="mb-1 grid grid-cols-[minmax(60px,78px)_minmax(0,1fr)_minmax(78px,98px)] items-center gap-2 px-1.5 text-[10px] tabular-nums text-[var(--text-muted)]"
                    data-testid="contrast-axis-zero-centered"
                >
                    <span>State</span>
                    <div className="relative h-3.5">
                        <span className="absolute left-0 top-0">−{contrastLimit}</span>
                        <span className="absolute left-1/2 top-0 -translate-x-1/2 font-semibold text-[var(--text-primary)]">0</span>
                        <span className="absolute right-0 top-0">+{contrastLimit}</span>
                    </div>
                    <span className="text-right">Δ pp [CI]</span>
                </div>

                <div className="space-y-1">
                    {rows.map((row, rowIndex) => {
                        const isSelected = selectedState === row.key;
                        const rowStyle: CSSProperties = isSelected
                            ? themedSelectedStyle('var(--accent-primary)')
                            : { backgroundColor: 'transparent', borderColor: 'transparent' };
                        const oriented = row.contrast ? orientContrast(row.contrast, swapContrast) : null;
                        const hasEstimate = oriented !== null && oriented.difference !== null && Number.isFinite(oriented.difference);
                        const hasCi = Boolean(hasEstimate && oriented && oriented.low !== null && oriented.high !== null);
                        const mapX = (frac: number) => {
                            const pp = frac * 100;
                            return Math.max(0, Math.min(100, ((pp + contrastLimit) / (2 * contrastLimit)) * 100));
                        };
                        const diffColor = hasEstimate && (oriented!.difference as number) >= 0
                            ? 'var(--success)'
                            : 'var(--error)';

                        return (
                            <button
                                key={row.key}
                                type="button"
                                aria-pressed={isSelected}
                                data-testid={`contrast-row-${row.key}`}
                                onClick={() => onSelectState(row.key)}
                                onKeyDown={(e) => handleRowKeyDown(e, rowIndex)}
                                className="grid min-h-[48px] w-full grid-cols-[minmax(60px,78px)_minmax(0,1fr)_minmax(78px,98px)] items-center gap-2 rounded-lg border px-1.5 py-1.5 text-left transition-colors focus-visible:outline-2"
                                style={rowStyle}
                            >
                                <div className="truncate text-xs font-semibold text-[var(--text-primary)]">
                                    {row.label}
                                </div>

                                {!hasEstimate ? (
                                    <div
                                        className="col-span-2 flex h-7 items-center justify-center rounded-md border border-dashed px-2 text-[10px] text-[var(--text-muted)]"
                                        style={themedMutedInsetStyle}
                                    >
                                        {row.isUnknown
                                            ? 'Excluded rows (no contrast)'
                                            : (oriented?.unavailableReason || 'Inference unavailable')}
                                    </div>
                                ) : (
                                    <>
                                        <div
                                            className="relative h-7 rounded-md border"
                                            style={{
                                                borderColor: 'var(--border-primary)',
                                                backgroundColor: 'color-mix(in srgb, var(--bg-tertiary) 55%, var(--bg-primary))',
                                            }}
                                        >
                                            <div
                                                className="pointer-events-none absolute bottom-0 top-0 w-px"
                                                style={{ left: '25%', backgroundColor: 'color-mix(in srgb, var(--border-secondary) 45%, transparent)' }}
                                            />
                                            <div
                                                data-testid="contrast-zero-line"
                                                className="pointer-events-none absolute bottom-0 top-0 w-[1.5px]"
                                                style={{ left: '50%', backgroundColor: 'color-mix(in srgb, var(--text-primary) 45%, transparent)' }}
                                            />
                                            <div
                                                className="pointer-events-none absolute bottom-0 top-0 w-px"
                                                style={{ left: '75%', backgroundColor: 'color-mix(in srgb, var(--border-secondary) 45%, transparent)' }}
                                            />
                                            {hasCi && oriented!.low !== null && oriented!.high !== null && (
                                                <div
                                                    data-testid={`contrast-ci-${row.key}`}
                                                    className="pointer-events-none absolute h-[3px] rounded-sm"
                                                    style={{
                                                        left: `${mapX(oriented!.low)}%`,
                                                        width: `${Math.max(1, mapX(oriented!.high) - mapX(oriented!.low))}%`,
                                                        top: '12px',
                                                        backgroundColor: diffColor,
                                                    }}
                                                />
                                            )}
                                            <div
                                                className="pointer-events-none absolute h-2.5 w-2.5"
                                                style={{
                                                    left: `${mapX(oriented!.difference as number)}%`,
                                                    top: '13.5px',
                                                    backgroundColor: diffColor,
                                                    border: `1.5px solid ${colors.bgPrimary}`,
                                                    borderRadius: '2px',
                                                    transform: 'translate(-50%, -50%) rotate(45deg)',
                                                }}
                                            />
                                        </div>
                                        <div className="text-right text-[10.5px] tabular-nums">
                                            <div className="font-bold" style={{ color: diffColor }}>
                                                {formatContrastPp(oriented!.difference)}
                                            </div>
                                            <div className="text-[10px] text-[var(--text-muted)]">
                                                {hasCi && oriented!.low !== null && oriented!.high !== null
                                                    ? `[${(oriented!.low * 100).toFixed(1)}, ${(oriented!.high * 100).toFixed(1)}]`
                                                    : 'CI unavailable'}
                                            </div>
                                        </div>
                                    </>
                                )}
                            </button>
                        );
                    })}
                </div>
            </section>
        </div>
    );
}

interface ReplicaTimeTraceAndMembersProps {
    traces: NormalizedReplicaTrace[];
    observations: PopulationObservationRow[];
    selectedState: string | null;
    focusedObservationId: string | null;
    onFocusObservation: (obs: PopulationObservationRow) => void;
    frameVsTimeSummary?: {
        state: string;
        frameFraction: number | null;
        timeFraction: number | null;
        equalReplicaFraction: number | null;
        pooledTimeFraction: number | null;
    } | null;
    unit?: string | null;
}

export function ReplicaTimeTraceAndMembers({
    traces,
    observations,
    selectedState,
    focusedObservationId,
    onFocusObservation,
    frameVsTimeSummary,
    unit,
}: ReplicaTimeTraceAndMembersProps) {
    const colors = useThemeColors();
    const globalTMin = traces.length > 0 ? Math.min(0, ...traces.map((t) => t.tMin)) : 0;
    const globalTMax = traces.length > 0 ? Math.max(...traces.map((t) => t.tMax), 1) : 1;
    const span = Math.max(1e-9, globalTMax - globalTMin);
    const timeUnit = traces[0]?.timeUnit ?? 'ns';
    const hasAnyFrameZero = traces.some((t) => t.hasFrameZero);

    const padLeft = 64;
    const padRight = 24;
    const plotWidth = 632;
    const tx = (t: number) => padLeft + ((t - globalTMin) / span) * plotWidth;
    const rowH = 24;
    const svgHeight = Math.max(88, traces.length * rowH + 34);

    const focusedObs = observations.find((o) => o.observation_id === focusedObservationId) ?? null;
    const filteredMembers = selectedState
        ? [
            ...observations.filter((o) => (o.state ?? 'Unknown') === selectedState),
            ...observations.filter((o) => (o.state ?? 'Unknown') !== selectedState),
        ].slice(0, 40)
        : observations.slice(0, 40);
    const unorderedDraws = observations.filter((o) => o.time === null);
    const unitSym = displayUnitSymbol(unit);

    return (
        <section
            aria-label="Time Trace and Member Inspection"
            className={`mt-3 p-3 ${BMS_PANEL_SURFACE_SOFT}`}
            data-testid="populations-trace-and-members"
        >
            <div className="mb-2 flex flex-wrap items-center justify-between gap-2">
                <div className="flex flex-wrap items-center gap-2">
                    <h3 className="text-xs font-bold text-[var(--text-primary)]">
                        {traces.length > 0
                            ? `Linear Multi-Replica Time Trace (${traces.length} ${traces.length === 1 ? 'replica' : 'replicas'})`
                            : 'Member Observation Strip (Unordered Index)'}
                    </h3>
                    {hasAnyFrameZero && (
                        <span
                            data-testid="frame-zero-retained-badge"
                            className="rounded-full border px-2 py-0.5 text-[10px] font-semibold"
                            style={{
                                borderColor: 'color-mix(in srgb, var(--success) 45%, var(--border-primary))',
                                backgroundColor: 'color-mix(in srgb, var(--success) 12%, transparent)',
                                color: 'var(--success)',
                            }}
                        >
                            t = 0 frame retained
                        </span>
                    )}
                </div>
                <div className="flex flex-wrap items-center gap-3 text-[10.5px] text-[var(--text-secondary)]">
                    <span><span style={{ color: 'var(--success)' }}>■</span> Named state A</span>
                    <span><span style={{ color: 'var(--accent-primary)' }}>■</span> Named state B</span>
                    <span><span style={{ color: 'var(--warning)' }}>■</span> Other</span>
                    <span><span style={{ color: 'var(--error)' }}>┄</span> Time gap / excluded</span>
                    <span>◆ End (0 dwell)</span>
                </div>
            </div>

            {frameVsTimeSummary && (frameVsTimeSummary.frameFraction !== null || frameVsTimeSummary.timeFraction !== null) && (
                <div
                    className="mb-2 grid grid-cols-1 gap-2 sm:grid-cols-2 lg:grid-cols-4"
                    data-testid="frame-vs-time-summary"
                >
                    <div className="rounded-lg border px-2.5 py-1.5 text-[11px]" style={themedInsetStyle}>
                        <div className="text-[10px] text-[var(--text-muted)]">Frame fraction ({frameVsTimeSummary.state})</div>
                        <div className="text-sm font-bold tabular-nums text-[var(--accent-primary)]">
                            {formatFractionPct(frameVsTimeSummary.frameFraction, 2)}
                        </div>
                    </div>
                    <div className="rounded-lg border px-2.5 py-1.5 text-[11px]" style={themedInsetStyle}>
                        <div className="text-[10px] text-[var(--text-muted)]">Elapsed time share ({frameVsTimeSummary.state})</div>
                        <div className="text-sm font-bold tabular-nums text-[var(--success)]">
                            {formatFractionPct(frameVsTimeSummary.timeFraction, 2)}
                        </div>
                    </div>
                    {frameVsTimeSummary.equalReplicaFraction !== null && (
                        <div className="rounded-lg border px-2.5 py-1.5 text-[11px]" style={themedInsetStyle}>
                            <div className="text-[10px] text-[var(--text-muted)]">Equal-replica estimate</div>
                            <div className="text-sm font-bold tabular-nums text-[var(--text-primary)]">
                                {formatFractionPct(frameVsTimeSummary.equalReplicaFraction, 2)}
                            </div>
                        </div>
                    )}
                    {frameVsTimeSummary.pooledTimeFraction !== null && (
                        <div className="rounded-lg border px-2.5 py-1.5 text-[11px]" style={themedInsetStyle}>
                            <div className="text-[10px] text-[var(--text-muted)]">Pooled-time estimate</div>
                            <div className="text-sm font-bold tabular-nums text-[var(--text-primary)]">
                                {formatFractionPct(frameVsTimeSummary.pooledTimeFraction, 2)}
                            </div>
                        </div>
                    )}
                </div>
            )}

            {traces.length > 0 && (
                <div className="overflow-x-auto">
                    <svg
                        viewBox={`0 0 ${padLeft + plotWidth + padRight} ${svgHeight}`}
                        className="block w-full min-w-[320px]"
                        style={{ height: `${svgHeight}px` }}
                        aria-label="Linear multi-replica state time trace"
                        data-testid="replica-time-trace-svg"
                    >
                        {/* Vertical scale guides */}
                        <line x1={tx(globalTMin)} y1={4} x2={tx(globalTMin)} y2={svgHeight - 22} stroke={colors.borderPrimary} strokeWidth={1} />
                        <line
                            x1={tx((globalTMin + globalTMax) / 2)}
                            y1={4}
                            x2={tx((globalTMin + globalTMax) / 2)}
                            y2={svgHeight - 22}
                            stroke={colors.borderPrimary}
                            strokeDasharray="2 2"
                            strokeWidth={1}
                        />
                        <line x1={tx(globalTMax)} y1={4} x2={tx(globalTMax)} y2={svgHeight - 22} stroke={colors.borderPrimary} strokeWidth={1} />

                        {traces.map((trace, idx) => {
                            const yTop = 8 + idx * rowH;
                            const yMid = yTop + 7;
                            return (
                                <g key={`${trace.group}:${trace.replicaId}`} data-testid={`trace-replica-${trace.replicaId}`}>
                                    <text x={6} y={yTop + 11} fill={colors.textSecondary} fontSize="10.5" fontWeight="600">
                                        {trace.replicaId}
                                    </text>
                                    {trace.segments.map((seg, sIdx) => {
                                        const x0 = tx(seg.start);
                                        const w = Math.max(2, tx(seg.end) - x0);
                                        const matchedObs = seg.observationId
                                            ? observations.find((o) => o.observation_id === seg.observationId)
                                            : undefined;
                                        if (seg.isGap) {
                                            return (
                                                <g key={`gap-${sIdx}`} data-testid={`trace-gap-${trace.replicaId}-${sIdx}`}>
                                                    <rect
                                                        x={x0}
                                                        y={yTop}
                                                        width={w}
                                                        height={14}
                                                        rx={2}
                                                        fill="none"
                                                        stroke={colors.error}
                                                        strokeDasharray="3 2"
                                                        strokeWidth={1.25}
                                                    />
                                                    {w >= 20 && (
                                                        <text
                                                            x={x0 + w / 2}
                                                            y={yTop + 10}
                                                            textAnchor="middle"
                                                            fill={colors.error}
                                                            fontSize="8"
                                                            fontWeight="700"
                                                        >
                                                            {seg.gapLabel ?? 'Gap'}
                                                        </text>
                                                    )}
                                                </g>
                                            );
                                        }
                                        const strokeColor = stateToneCss(seg.state, seg.state === 'Other', seg.state === 'Unknown');
                                        return (
                                            <rect
                                                key={`seg-${sIdx}`}
                                                x={x0}
                                                y={yTop}
                                                width={w}
                                                height={14}
                                                rx={3}
                                                fill={strokeColor}
                                                fillOpacity={0.28}
                                                stroke={strokeColor}
                                                strokeWidth={1}
                                                className={matchedObs ? 'cursor-pointer' : undefined}
                                                onClick={() => { if (matchedObs) onFocusObservation(matchedObs); }}
                                            />
                                        );
                                    })}
                                    {trace.hasFrameZero && (
                                        <circle
                                            cx={tx(0)}
                                            cy={yMid}
                                            r={3.5}
                                            fill={colors.textPrimary}
                                            stroke={colors.bgPrimary}
                                            strokeWidth={1.2}
                                            data-testid={`trace-frame0-${trace.replicaId}`}
                                        />
                                    )}
                                    {trace.endMarkers.map((em, emIdx) => {
                                        const ex = tx(em.time);
                                        const matchedObs = em.observationId
                                            ? observations.find((o) => o.observation_id === em.observationId)
                                            : undefined;
                                        return (
                                            <polygon
                                                key={`end-${emIdx}`}
                                                data-testid={`trace-end-marker-${trace.replicaId}-${emIdx}`}
                                                points={`${ex},${yMid - 5.5} ${ex + 5.5},${yMid} ${ex},${yMid + 5.5} ${ex - 5.5},${yMid}`}
                                                fill={colors.textPrimary}
                                                stroke={colors.bgPrimary}
                                                strokeWidth={1.2}
                                                className={matchedObs ? 'cursor-pointer' : undefined}
                                                onClick={() => { if (matchedObs) onFocusObservation(matchedObs); }}
                                            />
                                        );
                                    })}
                                </g>
                            );
                        })}

                        {/* Synchronized linear focus cursor */}
                        {focusedObs && focusedObs.time !== null && (() => {
                            const fx = tx(focusedObs.time);
                            const tIdx = traces.findIndex((t) => t.replicaId === (focusedObs.replica_id || focusedObs.source_id));
                            const fy = tIdx >= 0 ? 15 + tIdx * rowH : 15;
                            return (
                                <g data-testid="trace-focus-cursor">
                                    <line
                                        x1={fx}
                                        y1={4}
                                        x2={fx}
                                        y2={svgHeight - 20}
                                        stroke={colors.textPrimary}
                                        strokeWidth={1.4}
                                        strokeDasharray="3 2"
                                    />
                                    <circle cx={fx} cy={fy} r={4.2} fill={colors.success} stroke={colors.textPrimary} strokeWidth={1.4} />
                                </g>
                            );
                        })()}

                        {/* Axis captions */}
                        <text x={tx(globalTMin)} y={svgHeight - 6} textAnchor="start" fill={colors.textMuted} fontSize="9.5">
                            {globalTMin} {timeUnit} {globalTMin === 0 ? '(post-prep t=0)' : ''}
                        </text>
                        {focusedObs && focusedObs.time !== null && (
                            <text x={tx(focusedObs.time)} y={svgHeight - 6} textAnchor="middle" fill={colors.textPrimary} fontSize="9.5" fontWeight="700">
                                {focusedObs.time} {timeUnit} (focused)
                            </text>
                        )}
                        <text x={tx(globalTMax)} y={svgHeight - 6} textAnchor="end" fill={colors.textMuted} fontSize="9.5">
                            {globalTMax} {timeUnit} (end)
                        </text>
                    </svg>
                </div>
            )}

            {unorderedDraws.length > 0 && (
                <div className="mb-2 mt-2 flex flex-wrap items-center gap-1.5 text-[11px] text-[var(--text-secondary)]">
                    <span className="text-[10px] font-semibold uppercase tracking-wide text-[var(--text-muted)]">
                        Unordered draws ({unorderedDraws.length}, no timeline invented):
                    </span>
                    {unorderedDraws.slice(0, 12).map((obs) => {
                        const isFocused = obs.observation_id === focusedObservationId;
                        return (
                            <button
                                key={obs.observation_id}
                                type="button"
                                onClick={() => onFocusObservation(obs)}
                                className="rounded-md border px-2 py-0.5 font-mono text-[10.5px] transition-colors"
                                style={isFocused ? themedSelectedStyle('var(--accent-primary)') : themedInsetStyle}
                            >
                                {obs.observation_id} · {obs.state ?? 'Unknown'}
                            </button>
                        );
                    })}
                </div>
            )}

            {/* Bounded Member Inspection Table */}
            {filteredMembers.length > 0 && (
                <div className="mt-2 overflow-x-auto">
                    <table className="w-full border-collapse text-left text-[11px] tabular-nums">
                        <thead>
                            <tr className="border-b border-[var(--border-primary)] text-[10px] uppercase tracking-wider text-[var(--text-muted)]">
                                <th className="py-1.5 pr-3 font-semibold">Source / Group</th>
                                <th className="py-1.5 pr-3 font-semibold">Observation</th>
                                <th className="py-1.5 pr-3 text-right font-semibold">Measured</th>
                                <th className="py-1.5 pr-3 font-semibold">State</th>
                                <th className="py-1.5 pr-3 font-semibold">Inclusion</th>
                                <th className="py-1.5 font-semibold">Reason</th>
                            </tr>
                        </thead>
                        <tbody>
                            {filteredMembers.map((row) => {
                                const isFocused = row.observation_id === focusedObservationId;
                                const stateName = row.state ?? 'Unknown';
                                const tone = stateToneCss(stateName, stateName === 'Other', stateName === 'Unknown' || Boolean(row.exclusion_reason));
                                const coordLabel = row.time !== null
                                    ? `${row.replica_id ? `${row.replica_id} · ` : ''}${row.time} ${row.time_unit ?? timeUnit}`
                                    : row.observation_id;
                                return (
                                    <tr
                                        key={row.observation_id}
                                        data-testid={`member-row-${row.observation_id}`}
                                        data-focused={isFocused ? 'true' : 'false'}
                                        onClick={() => onFocusObservation(row)}
                                        className="cursor-pointer border-b border-[var(--border-primary)]/60 transition-colors"
                                        style={isFocused ? {
                                            backgroundColor: 'color-mix(in srgb, var(--success) 13%, transparent)',
                                        } : undefined}
                                    >
                                        <td className="py-1.5 pr-3 text-[var(--text-primary)]">
                                            <button
                                                type="button"
                                                onClick={(e) => {
                                                    e.stopPropagation();
                                                    onFocusObservation(row);
                                                }}
                                                className="text-left font-medium hover:underline"
                                            >
                                                {row.source_label || row.group || row.source_id}
                                            </button>
                                        </td>
                                        <td className="py-1.5 pr-3 font-mono text-[var(--text-secondary)]">
                                            {coordLabel}
                                            {row.is_representative ? ' (Rep)' : ''}
                                        </td>
                                        <td className="py-1.5 pr-3 text-right text-[var(--text-primary)]">
                                            {row.value !== null && Number.isFinite(row.value)
                                                ? `${row.value.toFixed(2)}${unitSym ? ` ${unitSym}` : ''}`
                                                : '—'}
                                        </td>
                                        <td className="py-1.5 pr-3">
                                            <span
                                                className="inline-flex rounded-full border px-2 py-0.5 text-[10px] font-semibold"
                                                style={{
                                                    borderColor: `color-mix(in srgb, ${tone} 45%, var(--border-primary))`,
                                                    backgroundColor: `color-mix(in srgb, ${tone} 13%, transparent)`,
                                                    color: tone,
                                                }}
                                            >
                                                {stateName}
                                            </span>
                                        </td>
                                        <td className="py-1.5 pr-3 text-[var(--text-secondary)]">
                                            {row.exclusion_reason ? 'Excluded' : 'Eligible'}
                                        </td>
                                        <td className="py-1.5 text-[var(--text-muted)]">
                                            {row.exclusion_reason ?? '—'}
                                        </td>
                                    </tr>
                                );
                            })}
                        </tbody>
                    </table>
                </div>
            )}
        </section>
    );
}

interface DenominatorReconciliationTableProps {
    reconciliation?: PopulationReconciliation | null;
    groups: PopulationGroupResult[];
    samplingBasis?: string | null;
    unitOfIndependence?: string | null;
}

export function DenominatorReconciliationTable({
    reconciliation,
    groups,
    samplingBasis,
    unitOfIndependence,
}: DenominatorReconciliationTableProps) {
    const totalSelected = reconciliation?.selected_unique_count
        ?? ((reconciliation?.eligible_count ?? 0) + (reconciliation?.excluded_count ?? 0));
    const totalEligible = reconciliation?.eligible_count ?? 0;
    const totalExcluded = reconciliation?.excluded_count ?? 0;

    return (
        <section
            aria-label="Denominator and Reconciliation Table"
            className={`mt-3 p-3 ${BMS_PANEL_SURFACE_SOFT}`}
            data-testid="populations-reconciliation-table"
        >
            <div className="mb-2 flex flex-wrap items-center justify-between gap-2">
                <h3 className="text-xs font-bold text-[var(--text-primary)]">Denominator &amp; Reconciliation</h3>
                <span className="text-[11px] tabular-nums text-[var(--text-muted)]">
                    Selected ({totalSelected}) = Eligible ({totalEligible}) + Excluded ({totalExcluded})
                    {samplingBasis ? ` · Basis: ${samplingBasis}` : ''}
                </span>
            </div>
            <div className="overflow-x-auto">
                <table className="w-full border-collapse text-left text-[11px] tabular-nums">
                    <thead>
                        <tr className="border-b border-[var(--border-primary)] text-[10px] uppercase tracking-wider text-[var(--text-muted)]">
                            <th className="py-1.5 pr-3 font-semibold">Group</th>
                            <th className="py-1.5 pr-3 text-right font-semibold">Selected</th>
                            <th className="py-1.5 pr-3 text-right font-semibold">Eligible</th>
                            <th className="py-1.5 pr-3 text-right font-semibold">Excluded</th>
                            <th className="py-1.5 pr-3 font-semibold">Indep. Unit (Support)</th>
                            <th className="py-1.5 pr-3 font-semibold">Duration / Weighting</th>
                            <th className="py-1.5 font-semibold">Exclusions by Reason</th>
                        </tr>
                    </thead>
                    <tbody>
                        {groups.map((grp) => {
                            const elig = grp.reconciliation?.eligible_count ?? 0;
                            const excl = grp.reconciliation?.excluded_count ?? 0;
                            const sel = grp.reconciliation?.selected_unique_count ?? (elig + excl);
                            const exclReasons = Object.entries(grp.reconciliation?.excluded_by_reason ?? {})
                                .map(([k, v]) => `${k}: ${v}`)
                                .join(', ');
                            const timeUnit = grp.support?.time_unit ?? grp.reconciliation?.time_unit ?? 'ns';
                            const coveredTime = grp.support?.covered_time ?? grp.reconciliation?.covered_time;
                            const excludedDuration = grp.support?.excluded_duration ?? grp.reconciliation?.excluded_duration;
                            const weightConc = grp.weighting?.concentration_count;
                            const durationOrWeight = [
                                coveredTime !== undefined && coveredTime !== null ? `Covered ${coveredTime} ${timeUnit}` : null,
                                excludedDuration !== undefined && excludedDuration !== null ? `Excl. ${excludedDuration} ${timeUnit}` : null,
                                weightConc !== undefined && weightConc !== null ? `Neff(w) ${weightConc.toFixed(2)}` : null,
                            ].filter(Boolean).join(' · ') || '—';
                            return (
                                <tr key={grp.group} className="border-b border-[var(--border-primary)]/60">
                                    <td className="py-1.5 pr-3 font-semibold text-[var(--text-primary)]">{grp.group}</td>
                                    <td className="py-1.5 pr-3 text-right text-[var(--text-primary)]">{sel}</td>
                                    <td className="py-1.5 pr-3 text-right text-[var(--success)]">{elig}</td>
                                    <td className="py-1.5 pr-3 text-right text-[var(--warning)]">{excl}</td>
                                    <td className="py-1.5 pr-3 text-[var(--text-secondary)]">
                                        {grp.support?.independent_unit ?? unitOfIndependence ?? 'unknown'}
                                        {grp.support?.independent_unit_count != null ? ` (n=${grp.support.independent_unit_count})` : ''}
                                    </td>
                                    <td className="py-1.5 pr-3 text-[var(--text-secondary)]">{durationOrWeight}</td>
                                    <td className="py-1.5 text-[var(--text-muted)]">{exclReasons || 'None'}</td>
                                </tr>
                            );
                        })}
                    </tbody>
                </table>
            </div>
        </section>
    );
}
