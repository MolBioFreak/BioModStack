/**
 * Sequence diagnostics track for GC and other practical construct QC metrics.
 */

import { useCallback, useEffect, useMemo, useState } from 'react';
import { InspectablePlot } from '../InspectablePlot';
import { useThemeColors } from '../useThemeColors';
import type { Data, Layout, PlotSelectionEvent, Shape } from 'plotly.js';
import type { SelectionInfo } from './SequenceViewer';
import type { RestrictionOccurrence } from '../../lib/restrictionAnalysis';
import {
    createSelectionSnapshot,
    selectionForPlotDisplay,
    selectionFromPlotRange,
    sequenceForPlotDisplay,
    type SelectionRange,
} from './utils/selectionActions';
import {
    buildBasePrefixSums,
    buildWindowsForRanges,
    countPositionsInRange,
    normalizeSmoothingSpan,
    resolveWindowAndStep,
    SEQUENCE_SMOOTHING_OPTIONS,
    shouldComputeRestrictionPositions,
    smoothSeries,
    windowAmbiguityFromPrefix,
    type BasePrefixSums,
    type SequenceSmoothingMethod,
} from './utils/gcTrackPolicy';
import { IUPAC_GC_WEIGHTS } from './utils/nucleotides';

interface IupacGcPrefixSums {
    weightedGc: Float64Array;
    validCount: Int32Array;
}

function buildIupacGcPrefixSums(normalizedSequence: string): IupacGcPrefixSums {
    const n = normalizedSequence.length;
    const weightedGc = new Float64Array(n + 1);
    const validCount = new Int32Array(n + 1);
    for (let i = 0; i < n; i += 1) {
        const weight = IUPAC_GC_WEIGHTS[normalizedSequence[i]];
        if (weight !== undefined) {
            weightedGc[i + 1] = weightedGc[i] + weight;
            validCount[i + 1] = validCount[i] + 1;
        } else {
            weightedGc[i + 1] = weightedGc[i];
            validCount[i + 1] = validCount[i];
        }
    }
    return { weightedGc, validCount };
}

function windowIupacGcFromPrefix(sums: IupacGcPrefixSums, start: number, end: number): number {
    const count = sums.validCount[end] - sums.validCount[start];
    if (count <= 0) return 0;
    return ((sums.weightedGc[end] - sums.weightedGc[start]) / count) * 100;
}

function breakDisjointScatterSeries(
    points: AnalyticsPoint[],
    values: number[],
    customdata?: number[][],
): { x: Array<number | null>; y: Array<number | null>; customdata?: Array<Array<number | null>> } {
    const x: Array<number | null> = [];
    const y: Array<number | null> = [];
    const outCustom: Array<Array<number | null>> = [];
    for (let i = 0; i < points.length; i += 1) {
        if (i > 0 && points[i].position < points[i - 1].position) {
            x.push(null);
            y.push(null);
            if (customdata) outCustom.push([]);
        }
        x.push(points[i].position);
        y.push(values[i]);
        if (customdata) outCustom.push(customdata[i]);
    }
    return customdata ? { x, y, customdata: outCustom } : { x, y };
}

type MetricId = 'gc' | 'restriction_density' | 'ambiguity_density' | 'homopolymer_burden';
type TrackScope = 'sequence' | 'selection';

interface AnalyticsPoint {
    position: number;
    start: number;
    end: number;
    value: number;
}

interface MetricDefinition {
    id: MetricId;
    label: string;
    shortLabel: string;
    description: string;
    range?: [number, number];
    suffix: string;
    tickFormat: string;
    decimals: number;
    summaryLabel: string;
}

interface GCContentTrackProps {
    sequence: string;
    sequenceType?: 'dna' | 'rna';
    reverseCoordinates?: boolean;
    circular?: boolean;
    selectedEnzymes?: string[];
    restrictionOccurrences?: RestrictionOccurrence[];
    onRestrictionAnalysisRequested?: () => void;
    windowSize?: number;
    stepSize?: number;
    height?: number;
    selection?: SelectionInfo | null;
    onSelectionChange?: (selection: SelectionInfo) => void;
    onClearSelection?: () => void;
}

export function restrictionBoundaryPositions(
    occurrences: RestrictionOccurrence[],
    selectedEnzymes: string[],
    sequenceLength: number,
    reverseCoordinates = false,
    circular = false,
): number[] {
    if (sequenceLength <= 0) return [];
    const selected = new Set(selectedEnzymes);
    const seenDsbGroups = new Set<string>();
    const positions: number[] = [];
    for (const occurrence of occurrences) {
        if (!selected.has(occurrence.enzyme_id)) continue;
        for (const event of occurrence.double_strand_events) {
            if (event.status !== 'complete' || seenDsbGroups.has(event.contributor_group_id)) continue;
            const boundary = event.top_boundary;
            if (boundary === null || !Number.isInteger(boundary) || boundary < 0 || boundary > sequenceLength || (circular && boundary === sequenceLength)) continue;
            seenDsbGroups.add(event.contributor_group_id);
            positions.push(boundary);
        }
        for (const event of occurrence.nicks) {
            const boundary = event.boundary;
            if (event.status !== 'complete' || boundary === null || !Number.isInteger(boundary) || boundary < 0 || boundary > sequenceLength || (circular && boundary === sequenceLength)) continue;
            positions.push(boundary);
        }
    }
    const displayed = positions.map((position) => reverseCoordinates
        ? (circular ? (sequenceLength - position) % sequenceLength : sequenceLength - position)
        : position);
    return displayed.sort((left, right) => left - right);
}

const CANONICAL_BASES = new Set(['A', 'C', 'G', 'T']);
const BAR_TRACE_POINT_LIMIT = 1200;

const METRIC_DEFINITIONS: MetricDefinition[] = [
    {
        id: 'gc',
        label: 'GC Content',
        shortLabel: 'GC%',
        description: 'Measured GC percentage in each sequence window; optional smoothing available. Ambiguous bases are excluded from the GC denominator.',
        range: [0, 100],
        suffix: '%',
        tickFormat: '.0f',
        decimals: 1,
        summaryLabel: 'Whole-sequence GC',
    },
    {
        id: 'restriction_density',
        label: 'Restriction Density',
        shortLabel: 'Cuts/kb',
        description: 'Cut-site density for the currently mapped enzyme set. Useful when reviewing cloning-accessible regions.',
        suffix: '/kb',
        tickFormat: '.1f',
        decimals: 2,
        summaryLabel: 'Mean density',
    },
    {
        id: 'ambiguity_density',
        label: 'Ambiguity Load',
        shortLabel: 'Ambiguous bases %',
        description: 'Fraction of ambiguous or non-canonical bases in each window. This should usually be zero.',
        range: [0, 100],
        suffix: '%',
        tickFormat: '.0f',
        decimals: 1,
        summaryLabel: 'Ambiguous',
    },
    {
        id: 'homopolymer_burden',
        label: 'Homopolymer Burden',
        shortLabel: 'Homopolymer runs ≥4',
        description: 'Percent of bases sitting inside homopolymer runs of length 4 or more. Useful for synthesis and sequencing QC.',
        range: [0, 100],
        suffix: '%',
        tickFormat: '.0f',
        decimals: 1,
        summaryLabel: 'Run burden',
    },
];

const METRIC_INDEX = new Map(METRIC_DEFINITIONS.map((metric) => [metric.id, metric]));
const SMOOTHING_INDEX = new Map(SEQUENCE_SMOOTHING_OPTIONS.map((option) => [option.id, option]));

function normalizeSequence(sequence: string): string {
    return sequence.toUpperCase().replace(/U/g, 'T');
}

function calculateHomopolymerBurden(sequence: string, start: number, end: number, minimumRunLength: number = 4): number {
    const length = end - start;
    if (length <= 0) return 0;
    let burdenBases = 0;
    let index = start;

    while (index < end) {
        const current = sequence[index];
        let runEnd = index + 1;
        while (runEnd < end && sequence[runEnd] === current) {
            runEnd += 1;
        }

        const runLength = runEnd - index;
        if (runLength >= minimumRunLength && CANONICAL_BASES.has(current)) {
            burdenBases += runLength;
        }
        index = runEnd;
    }

    return (burdenBases / length) * 100;
}

function computeMetricValue(
    metric: MetricId,
    sequence: string,
    prefixSums: BasePrefixSums,
    iupacGcSums: IupacGcPrefixSums,
    start: number,
    end: number,
    restrictionPositions: number[],
): number {
    if (end <= start) return 0;

    switch (metric) {
        case 'gc':
            return windowIupacGcFromPrefix(iupacGcSums, start, end);
        case 'ambiguity_density':
            return windowAmbiguityFromPrefix(prefixSums, start, end);
        case 'homopolymer_burden':
            return calculateHomopolymerBurden(sequence, start, end);
        case 'restriction_density': {
            const windowLengthKb = Math.max(1, end - start) / 1000;
            return countPositionsInRange(restrictionPositions, start, end, end === sequence.length) / windowLengthKb;
        }
        default:
            return 0;
    }
}

function computeSelectionMetricValue(
    metric: MetricId,
    sequence: string,
    ranges: SelectionRange[],
    restrictionPositions: number[],
): number {
    const totalLength = ranges.reduce((total, range) => total + (range.end - range.start), 0);
    if (totalLength <= 0) return 0;

    if (metric === 'restriction_density') {
        const cutCount = ranges.reduce(
            (total, range) => total + countPositionsInRange(restrictionPositions, range.start, range.end, range.end === sequence.length),
            0,
        );
        return cutCount / (totalLength / 1000);
    }

    const selectedSequence = ranges
        .map((range) => sequence.slice(range.start, range.end))
        .join('');
    const selectedSums = buildBasePrefixSums(selectedSequence);
    const selectedIupacSums = buildIupacGcPrefixSums(selectedSequence);
    return computeMetricValue(metric, selectedSequence, selectedSums, selectedIupacSums, 0, selectedSequence.length, []);
}

function formatMetricValue(metric: MetricDefinition, value: number): string {
    return `${value.toFixed(metric.decimals)}${metric.suffix}`;
}

function formatRange(metric: MetricDefinition, minimum: number, maximum: number): string {
    return `${minimum.toFixed(metric.decimals)}-${maximum.toFixed(metric.decimals)}${metric.suffix}`;
}

function clamp(value: number, minimum: number, maximum: number): number {
    return Math.min(maximum, Math.max(minimum, value));
}

function calculateYRange(metric: MetricDefinition, values: number[]): [number, number] {
    if (values.length === 0) {
        return metric.range ?? [0, 1];
    }

    const observedMax = Math.max(...values);

    if (metric.id === 'gc') return [0, 100];

    if (metric.id === 'ambiguity_density' || metric.id === 'homopolymer_burden') {
        const upper = clamp(Math.ceil((observedMax * 1.25) / 5) * 5, 5, 100);
        return [0, upper];
    }

    if (metric.id === 'restriction_density') {
        const upper = Math.max(1, Math.ceil(observedMax * 1.25 * 10) / 10);
        return [0, upper];
    }

    return metric.range ?? [0, Math.max(1, observedMax * 1.18)];
}

export function GCContentTrack({
    sequence,
    sequenceType = 'dna',
    reverseCoordinates = false,
    circular = false,
    selectedEnzymes = [],
    restrictionOccurrences = [],
    onRestrictionAnalysisRequested,
    windowSize = 60,
    stepSize,
    height = 156,
    selection,
    onSelectionChange,
    onClearSelection,
}: GCContentTrackProps) {
    const colors = useThemeColors();
    const [metricId, setMetricId] = useState<MetricId>('gc');
    const [customWindowSize, setCustomWindowSize] = useState<number | null>(null);
    const [customStepSize, setCustomStepSize] = useState<number | null>(null);
    const [smoothingMethod, setSmoothingMethod] = useState<SequenceSmoothingMethod>('none');
    const [smoothingSpan, setSmoothingSpan] = useState<number>(5);
    const [scope, setScope] = useState<TrackScope>('sequence');
    const [windowDraft, setWindowDraft] = useState<string | null>(null);
    const [stepDraft, setStepDraft] = useState<string | null>(null);
    const [spanDraft, setSpanDraft] = useState<string | null>(null);

    useEffect(() => {
        if (metricId === 'restriction_density') onRestrictionAnalysisRequested?.();
    }, [metricId, onRestrictionAnalysisRequested]);

    const metric = METRIC_INDEX.get(metricId) ?? METRIC_DEFINITIONS[0];
    const smoothingOption = SMOOTHING_INDEX.get(smoothingMethod) ?? SEQUENCE_SMOOTHING_OPTIONS[0];

    const normalizedSequence = useMemo(
        () => normalizeSequence(sequenceForPlotDisplay(sequence, sequenceType, reverseCoordinates)),
        [reverseCoordinates, sequence, sequenceType],
    );
    const prefixSums = useMemo(() => buildBasePrefixSums(normalizedSequence), [normalizedSequence]);
    const iupacGcSums = useMemo(() => buildIupacGcPrefixSums(normalizedSequence), [normalizedSequence]);

    const plotSelection = useMemo(
        () => selectionForPlotDisplay(
            selection,
            normalizedSequence.length,
            circular,
            reverseCoordinates,
        ),
        [circular, normalizedSequence.length, reverseCoordinates, selection],
    );
    const selectionSnapshot = useMemo(
        () => createSelectionSnapshot(plotSelection, normalizedSequence, circular),
        [circular, normalizedSequence, plotSelection],
    );

    const activeScope: TrackScope = scope === 'selection' && selectionSnapshot ? 'selection' : 'sequence';
    const activeRanges = useMemo<SelectionRange[]>(() => {
        if (activeScope === 'selection' && selectionSnapshot && selectionSnapshot.ranges.length > 0) {
            return selectionSnapshot.ranges;
        }
        return normalizedSequence.length > 0 ? [{ start: 0, end: normalizedSequence.length }] : [];
    }, [activeScope, normalizedSequence.length, selectionSnapshot]);

    const activeSpanLength = useMemo(
        () => activeRanges.reduce((total, range) => total + (range.end - range.start), 0),
        [activeRanges],
    );

    const {
        windowSize: effectiveWindowSize,
        requestedStepSize,
        effectiveStepSize,
        stepClamped,
    } = useMemo(() => resolveWindowAndStep({
        sequenceLength: normalizedSequence.length,
        spanLength: activeSpanLength,
        defaultWindowSize: windowSize,
        defaultStepSize: stepSize,
        customWindowSize,
        customStepSize,
    }), [activeSpanLength, customStepSize, customWindowSize, normalizedSequence.length, stepSize, windowSize]);

    const restrictionPositions = useMemo(() => {
        if (!shouldComputeRestrictionPositions(metricId)) {
            return [];
        }
        return restrictionBoundaryPositions(
            restrictionOccurrences,
            selectedEnzymes,
            normalizedSequence.length,
            reverseCoordinates,
            circular,
        );
    }, [circular, metricId, normalizedSequence.length, restrictionOccurrences, reverseCoordinates, selectedEnzymes]);

    const analyticsData = useMemo<AnalyticsPoint[]>(() => {
        if (!normalizedSequence || activeRanges.length === 0) return [];

        return buildWindowsForRanges(activeRanges, effectiveWindowSize, effectiveStepSize).map(({ start, end }) => ({
            start,
            end,
            position: start + Math.floor((end - start) / 2),
            value: computeMetricValue(metricId, normalizedSequence, prefixSums, iupacGcSums, start, end, restrictionPositions),
        }));
    }, [activeRanges, effectiveStepSize, effectiveWindowSize, iupacGcSums, metricId, normalizedSequence, prefixSums, restrictionPositions]);

    const rawValues = useMemo(() => analyticsData.map((point) => point.value), [analyticsData]);
    const smoothingClamp = useMemo<readonly [number, number] | undefined>(
        () => (metric.range ? metric.range : [0, Number.POSITIVE_INFINITY]),
        [metric.range],
    );
    const smoothedResult = useMemo(
        () => smoothSeries(rawValues, smoothingMethod, smoothingSpan, smoothingClamp),
        [rawValues, smoothingClamp, smoothingMethod, smoothingSpan],
    );
    const isSmoothed = smoothingMethod !== 'none' && smoothedResult.effectiveSpan > 1;
    const activeValues = isSmoothed ? smoothedResult.values : rawValues;

    const wholeSequenceGc = useMemo(
        () => windowIupacGcFromPrefix(iupacGcSums, 0, normalizedSequence.length),
        [iupacGcSums, normalizedSequence.length],
    );
    const ambiguousCount = prefixSums.ambiguous[normalizedSequence.length] ?? 0;

    const summary = useMemo(() => {
        if (analyticsData.length === 0) {
            return { mean: 0, minimum: 0, maximum: 0 };
        }
        return {
            mean: computeMetricValue(metricId, normalizedSequence, prefixSums, iupacGcSums, 0, normalizedSequence.length, restrictionPositions),
            minimum: Math.min(...rawValues),
            maximum: Math.max(...rawValues),
        };
    }, [analyticsData.length, iupacGcSums, metricId, normalizedSequence, prefixSums, rawValues, restrictionPositions]);

    const selectionStats = useMemo(() => {
        if (!selectionSnapshot) return null;

        return {
            value: computeSelectionMetricValue(
                metricId,
                normalizedSequence,
                selectionSnapshot.ranges,
                restrictionPositions,
            ),
            length: selectionSnapshot.length,
        };
    }, [metricId, normalizedSequence, restrictionPositions, selectionSnapshot]);

    const handleSelected = useCallback((event: PlotSelectionEvent) => {
        if (!onSelectionChange || !normalizedSequence) return;
        const mappedSelection = selectionFromPlotRange(
            event.range?.x,
            normalizedSequence.length,
            reverseCoordinates,
        );
        if (mappedSelection) {
            onSelectionChange(mappedSelection);
        }
    }, [normalizedSequence, onSelectionChange, reverseCoordinates]);

    const hasCustomAnalysis = customWindowSize !== null
        || customStepSize !== null
        || smoothingMethod !== 'none'
        || activeScope === 'selection';

    const handleResetAnalysis = useCallback(() => {
        setCustomWindowSize(null);
        setCustomStepSize(null);
        setSmoothingMethod('none');
        setSmoothingSpan(5);
        setScope('sequence');
        setWindowDraft(null);
        setStepDraft(null);
        setSpanDraft(null);
    }, []);

    const yRange = useMemo(() => calculateYRange(metric, isSmoothed ? [...rawValues, ...activeValues] : rawValues), [activeValues, isSmoothed, metric, rawValues]);
    const xRange = useMemo<[number, number]>(() => {
        if (activeScope === 'selection' && activeRanges.length === 1) {
            return [activeRanges[0].start, activeRanges[0].end];
        }
        return [0, normalizedSequence.length];
    }, [activeRanges, activeScope, normalizedSequence.length]);

    const useBars = analyticsData.length <= BAR_TRACE_POINT_LIMIT;
    const traces = useMemo<Data[]>(() => {
        const x = analyticsData.map((point) => point.position);
        if (!isSmoothed) {
            if (useBars) {
                return [{
                    x,
                    y: rawValues,
                    width: Math.max(1, effectiveStepSize * 0.88),
                    customdata: analyticsData.map((point) => [point.start + 1, point.end]),
                    type: 'bar',
                    marker: { color: colors.accentPrimary },
                    hovertemplate: `<b>${metric.label}</b><br>Bases %{customdata[0]:,.0f}–%{customdata[1]:,.0f}<br>%{y:.${metric.decimals}f}${metric.suffix}<extra></extra>`,
                    showlegend: false,
                }];
            }
            const brokenRaw = breakDisjointScatterSeries(
                analyticsData,
                rawValues,
                analyticsData.map((point) => [point.start + 1, point.end]),
            );
            return [{
                x: brokenRaw.x,
                y: brokenRaw.y,
                customdata: brokenRaw.customdata,
                type: 'scatter',
                mode: 'lines',
                connectgaps: false,
                fill: 'tozeroy',
                line: { width: 1.5, color: colors.accentPrimary },
                hovertemplate: `<b>${metric.label}</b><br>Bases %{customdata[0]:,.0f}–%{customdata[1]:,.0f}<br>%{y:.${metric.decimals}f}${metric.suffix}<extra></extra>`,
                showlegend: false,
            }];
        }

        const brokenRawForSmooth = breakDisjointScatterSeries(analyticsData, rawValues);
        const rawTrace: Data = useBars
            ? {
                x,
                y: rawValues,
                width: Math.max(1, effectiveStepSize * 0.88),
                type: 'bar',
                name: 'Measured window',
                marker: { color: colors.accentPrimary },
                opacity: 0.28,
                hoverinfo: 'skip',
                showlegend: false,
            }
            : {
                x: brokenRawForSmooth.x,
                y: brokenRawForSmooth.y,
                type: 'scatter',
                mode: 'lines',
                connectgaps: false,
                name: 'Measured window',
                line: { width: 1, color: colors.accentPrimary },
                opacity: 0.3,
                hoverinfo: 'skip',
                showlegend: false,
            };
        const brokenSmooth = breakDisjointScatterSeries(
            analyticsData,
            activeValues,
            analyticsData.map((point, index) => [point.start + 1, point.end, rawValues[index]]),
        );
        const smoothTrace: Data = {
            x: brokenSmooth.x,
            y: brokenSmooth.y,
            customdata: brokenSmooth.customdata,
            type: 'scatter',
            mode: 'lines',
            connectgaps: false,
            name: `${smoothingOption.shortLabel} (${smoothedResult.effectiveSpan}-win)`,
            line: { width: 2.2, color: colors.accentPrimary },
            hovertemplate: `<b>${metric.label}</b> (${smoothingOption.shortLabel}, ${smoothedResult.effectiveSpan}-win)<br>Bases %{customdata[0]:,.0f}–%{customdata[1]:,.0f}<br>Smoothed: %{y:.${metric.decimals}f}${metric.suffix}<br>Measured: %{customdata[2]:.${metric.decimals}f}${metric.suffix}<extra></extra>`,
            showlegend: false,
        };
        return [rawTrace, smoothTrace];
    }, [activeValues, analyticsData, colors.accentPrimary, effectiveStepSize, isSmoothed, metric, rawValues, smoothedResult.effectiveSpan, smoothingOption.shortLabel, useBars]);

    const layout = useMemo<Partial<Layout>>(() => {
        const shapes: Partial<Shape>[] = [];
        shapes.push({
            type: 'line',
            x0: xRange[0],
            x1: xRange[1],
            y0: summary.mean,
            y1: summary.mean,
            line: { color: colors.textSecondary, width: 1, dash: 'dot' },
            layer: 'below',
        });
        if (selectionSnapshot) {
            selectionSnapshot.ranges.forEach((range) => {
                shapes.push({
                    type: 'rect',
                    x0: range.start,
                    x1: range.end,
                    y0: yRange[0],
                    y1: yRange[1],
                    fillcolor: 'rgba(34, 211, 238, 0.12)',
                    line: { color: 'rgba(34, 211, 238, 0.62)', width: 1 },
                    layer: 'below',
                });
            });
        }
        return {
            height,
            margin: { l: 50, r: 14, t: 6, b: 28 },
            paper_bgcolor: 'rgba(0,0,0,0)',
            plot_bgcolor: colors.bgPrimary,
            hovermode: 'x unified',
            showlegend: false,
            dragmode: 'select',
            selectdirection: 'h',
            uirevision: `sequence-diagnostics-${metric.id}-${normalizedSequence.length}-${activeScope}-${xRange[0]}-${xRange[1]}`,
            xaxis: {
                showgrid: false,
                zeroline: false,
                tickfont: { size: 12, color: colors.textSecondary },
                range: xRange,
                tickformat: ',',
                fixedrange: false,
                title: { text: 'Position (bp)', font: { size: 12, color: colors.textSecondary } },
            },
            yaxis: {
                showgrid: true,
                gridcolor: colors.borderPrimary,
                zeroline: false,
                tickfont: { size: 12, color: colors.textSecondary },
                range: yRange,
                tickformat: metric.tickFormat,
                fixedrange: true,
                title: { text: metric.shortLabel, font: { size: 12, color: colors.textSecondary } },
            },
            shapes,
            hoverlabel: {
                bgcolor: colors.bgSecondary,
                bordercolor: colors.borderPrimary,
                font: { color: colors.textPrimary, size: 11 },
            },
        };
    }, [activeScope, colors, height, metric, normalizedSequence.length, selectionSnapshot, summary.mean, xRange, yRange]);

    if (!normalizedSequence || analyticsData.length === 0) {
        return null;
    }

    const inputClass = 'w-16 rounded border border-[var(--border-primary)] bg-[var(--bg-primary)] px-1.5 py-0.5 text-[11px] font-mono text-[var(--text-primary)] focus:border-[var(--accent-primary)] focus:outline-none';
    const selectClass = 'rounded border border-[var(--border-primary)] bg-[var(--bg-primary)] px-1.5 py-0.5 text-[11px] text-[var(--text-primary)] focus:border-[var(--accent-primary)] focus:outline-none';
    const minSpan = smoothingOption.minSpan;
    const effectiveSpanDisplay = smoothingMethod === 'none' ? 1 : normalizeSmoothingSpan(smoothingMethod, smoothingSpan);

    return (
        <div className="shrink-0 border-b border-[var(--border-primary)] bg-[var(--bg-primary)] px-2 py-1" data-molbio-analytics>
            <div className="overflow-hidden rounded-lg border border-[var(--border-primary)] bg-[var(--bg-secondary)]">
                <div className="flex min-w-0 flex-wrap items-center gap-2 border-b border-[var(--border-primary)] px-3 py-2">
                    <div className="mr-1 flex shrink-0 items-baseline gap-2">
                        <span className="text-sm font-semibold text-[var(--text-primary)]">Sequence analytics</span>
                        <span className="text-xs text-[var(--text-secondary)]">Whole-sequence GC <strong className="ml-1 text-lg font-semibold text-[var(--text-primary)]">{wholeSequenceGc.toFixed(1)}%</strong></span>
                    </div>
                    <div className="flex min-w-0 flex-1 items-center gap-1 overflow-x-auto py-0.5">
                        {METRIC_DEFINITIONS.map((definition) => (
                            <button
                                key={definition.id}
                                type="button"
                                onClick={() => setMetricId(definition.id)}
                                className={`shrink-0 rounded-full border px-2 py-0.5 text-[10px] font-medium transition-colors ${
                                    metricId === definition.id
                                        ? 'border-[var(--accent-primary)] bg-[var(--bg-tertiary)] text-[var(--text-primary)]'
                                        : 'border-[var(--border-primary)] bg-[var(--bg-primary)] text-[var(--text-secondary)] hover:text-[var(--text-primary)]'
                                }`}
                                title={definition.description}
                            >
                                {definition.shortLabel}
                            </button>
                        ))}
                    </div>
                    <div className="ml-auto flex shrink-0 items-center gap-1.5 text-[10px]">
                        {metricId !== 'gc' && <div className="rounded-full border border-[var(--border-primary)] bg-[var(--bg-primary)] px-2 py-0.5 text-[var(--text-primary)]">
                            {metric.summaryLabel}: {formatMetricValue(metric, summary.mean)}
                        </div>}
                        {selectionStats && (
                            <div className="rounded-full border border-cyan-500/30 bg-cyan-500/10 px-2 py-0.5 text-[var(--text-primary)]">
                                Selected {selectionSnapshot?.coordinateLabel}: {formatMetricValue(metric, selectionStats.value)}
                            </div>
                        )}
                    </div>
                </div>

                <div className="flex flex-wrap items-center justify-between gap-2 border-b border-[var(--border-primary)] px-3 py-1.5 text-xs text-[var(--text-secondary)]">
                    <div className="flex flex-wrap items-center gap-x-4 gap-y-1" aria-label="Sequence composition summary">
                        <span>Length <strong className="text-[var(--text-primary)]">{normalizedSequence.length.toLocaleString()} bases</strong></span>
                        <span>Ambiguous bases <strong className="text-[var(--text-primary)]">{ambiguousCount.toLocaleString()}</strong></span>
                        <span>{metric.shortLabel} window range <strong className="text-[var(--text-primary)]">{formatRange(metric, summary.minimum, summary.maximum)}</strong></span>
                    </div>
                    <div className="flex flex-wrap items-center gap-2 text-[11px]" aria-label="Sequence analytics math controls">
                        <label className="inline-flex items-center gap-1">
                            <span>Window</span>
                            <input
                                type="number"
                                aria-label="Window size (bp)"
                                min={1}
                                max={Math.max(1, activeSpanLength)}
                                step={1}
                                value={windowDraft ?? String(effectiveWindowSize)}
                                onChange={(event) => {
                                    const raw = event.target.value;
                                    setWindowDraft(raw);
                                    const parsed = Number(raw);
                                    if (raw.trim() !== '' && Number.isFinite(parsed) && parsed >= 1) {
                                        setCustomWindowSize(Math.min(activeSpanLength, Math.round(parsed)));
                                    }
                                }}
                                onBlur={() => setWindowDraft(null)}
                                className={inputClass}
                            />
                            <span>bp</span>
                        </label>
                        <label className="inline-flex items-center gap-1">
                            <span>Step</span>
                            <input
                                type="number"
                                aria-label="Step size (bp)"
                                min={1}
                                max={Math.max(1, activeSpanLength)}
                                step={1}
                                value={stepDraft ?? String(requestedStepSize)}
                                onChange={(event) => {
                                    const raw = event.target.value;
                                    setStepDraft(raw);
                                    const parsed = Number(raw);
                                    if (raw.trim() !== '' && Number.isFinite(parsed) && parsed >= 1) {
                                        setCustomStepSize(Math.min(activeSpanLength, Math.round(parsed)));
                                    }
                                }}
                                onBlur={() => setStepDraft(null)}
                                className={inputClass}
                            />
                            <span>bp</span>
                        </label>
                        <label className="inline-flex items-center gap-1">
                            <span>Smooth</span>
                            <select
                                aria-label="Smoothing method"
                                value={smoothingMethod}
                                onChange={(event) => {
                                    const next = event.target.value as SequenceSmoothingMethod;
                                    setSmoothingMethod(next);
                                    setSpanDraft(null);
                                    if (next !== 'none') {
                                        setSmoothingSpan((prev) => normalizeSmoothingSpan(next, prev));
                                    }
                                }}
                                className={selectClass}
                                title={smoothingOption.description}
                            >
                                {SEQUENCE_SMOOTHING_OPTIONS.map((option) => (
                                    <option key={option.id} value={option.id}>{option.label}</option>
                                ))}
                            </select>
                        </label>
                        {smoothingMethod !== 'none' && (
                            <label className="inline-flex items-center gap-1">
                                <span>Span</span>
                                <input
                                    type="number"
                                    aria-label="Smoothing span (windows)"
                                    min={minSpan}
                                    max={51}
                                    step={2}
                                    value={spanDraft ?? String(effectiveSpanDisplay)}
                                    onChange={(event) => {
                                        const raw = event.target.value;
                                        setSpanDraft(raw);
                                        const parsed = Number(raw);
                                        if (raw.trim() !== '' && Number.isFinite(parsed) && parsed >= minSpan) {
                                            setSmoothingSpan(normalizeSmoothingSpan(smoothingMethod, parsed));
                                        }
                                    }}
                                    onBlur={() => {
                                        if (spanDraft !== null && spanDraft.trim() !== '') {
                                            const parsed = Number(spanDraft);
                                            if (Number.isFinite(parsed)) {
                                                setSmoothingSpan(normalizeSmoothingSpan(smoothingMethod, parsed));
                                            }
                                        }
                                        setSpanDraft(null);
                                    }}
                                    className="w-14 rounded border border-[var(--border-primary)] bg-[var(--bg-primary)] px-1.5 py-0.5 text-[11px] font-mono text-[var(--text-primary)] focus:border-[var(--accent-primary)] focus:outline-none"
                                />
                                <span>win</span>
                            </label>
                        )}
                        {selectionSnapshot && (
                            <button
                                type="button"
                                onClick={() => setScope((prev) => (prev === 'selection' ? 'sequence' : 'selection'))}
                                aria-pressed={activeScope === 'selection'}
                                className={`rounded border px-2 py-0.5 text-[11px] font-medium transition-colors ${
                                    activeScope === 'selection'
                                        ? 'border-[var(--accent-primary)] bg-[var(--bg-tertiary)] text-[var(--text-primary)]'
                                        : 'border-[var(--border-primary)] bg-[var(--bg-primary)] text-[var(--text-secondary)] hover:text-[var(--text-primary)]'
                                }`}
                                title="Scope window calculation and x-axis to the selected sequence region for higher local resolution."
                            >
                                {activeScope === 'selection' ? 'Selection scope' : 'Zoom to selection'}
                            </button>
                        )}
                        {hasCustomAnalysis && (
                            <button
                                type="button"
                                onClick={handleResetAnalysis}
                                className="rounded border border-[var(--border-primary)] bg-[var(--bg-primary)] px-2 py-0.5 text-[11px] text-[var(--text-secondary)] transition-colors hover:text-[var(--text-primary)]"
                            >
                                Reset
                            </button>
                        )}
                    </div>
                </div>

                <div className="px-2 py-1">
                    <InspectablePlot
                        figureLabel={`${metric.label} track`}
                        data={traces}
                        layout={layout}
                        config={{
                            displayModeBar: false,
                            responsive: true,
                            staticPlot: false,
                            scrollZoom: false,
                        }}
                        style={{ width: '100%', height }}
                        useResizeHandler={true}
                        onSelected={handleSelected}
                        onDoubleClick={() => {
                            setScope('sequence');
                            onClearSelection?.();
                        }}
                    />
                </div>

                <div className="flex flex-wrap items-center justify-between gap-2 border-t border-[var(--border-primary)] px-3 py-1.5 text-[10px] text-[var(--text-secondary)]">
                    <div className="flex flex-wrap items-center gap-2">
                        <span>{effectiveWindowSize.toLocaleString()} bp window</span>
                        <span>•</span>
                        <span>{effectiveStepSize.toLocaleString()} bp step</span>
                        {stepClamped && (
                            <>
                                <span>•</span>
                                <span>step capped for whole-sequence view (select a region for {requestedStepSize.toLocaleString()} bp step)</span>
                            </>
                        )}
                        <span>•</span>
                        {isSmoothed ? (
                            <span>{smoothingOption.label} ({smoothedResult.effectiveSpan}-window span) over measured windows. Dotted line: whole-sequence value.</span>
                        ) : (
                            <span>{useBars ? 'Bars' : 'Line'} show measured window values; no smoothing. Dotted line: whole-sequence value.</span>
                        )}
                        {metricId === 'restriction_density' && (
                            <>
                                <span>•</span>
                                <span>{selectedEnzymes.length} mapped enzymes</span>
                            </>
                        )}
                    </div>
                    <div className="flex items-center gap-2">
                        <span>Drag horizontally to select a durable sequence range.</span>
                        {selectionSnapshot && onClearSelection && (
                            <button
                                type="button"
                                onClick={() => {
                                    setScope('sequence');
                                    onClearSelection();
                                }}
                                className="rounded border border-[var(--border-primary)] px-2 py-1 text-[var(--text-primary)] transition-colors hover:bg-[var(--bg-tertiary)]"
                            >
                                Clear range
                            </button>
                        )}
                    </div>
                </div>
            </div>
        </div>
    );
}
