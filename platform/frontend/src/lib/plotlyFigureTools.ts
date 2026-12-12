import type { Data, Layout } from 'plotly.js';

export type FigureScaleMode = 'linear' | 'log';
export type FigureColorblindPaletteId =
    | 'okabe-ito'
    | 'viridis'
    | 'cividis'
    | 'plasma'
    | 'rdbu'
    | 'portland';
export type FigurePaletteId = 'default' | FigureColorblindPaletteId;
export type FigureExportDpi = 1 | 2 | 3;

export interface FigurePaletteSpec {
    id: FigureColorblindPaletteId;
    label: string;
    kind: 'qualitative' | 'sequential' | 'diverging';
    colors: readonly string[];
    colorscale: ReadonlyArray<readonly [number, string]>;
    divergingColorscale?: ReadonlyArray<readonly [number, string]>;
}

export interface FigureInspectorState {
    title: string;
    subtitle: string;
    xLabel: string;
    yLabel: string;
    xScale: FigureScaleMode;
    yScale: FigureScaleMode;
    palette: FigurePaletteId;
    fontSize: number;
    exportDpi: FigureExportDpi;
}

export interface FigureInspectorApplyResult {
    data: Data[];
    layout: Partial<Layout>;
    warnings: string[];
}

export const FIGURE_PALETTE_IDS: readonly FigureColorblindPaletteId[] = [
    'okabe-ito',
    'viridis',
    'cividis',
    'plasma',
    'rdbu',
    'portland',
] as const;

/** Colorblind-safe palettes matching BioModStack-StatsToolkit figureInspector.ts. */
export const FIGURE_PALETTES: Record<FigureColorblindPaletteId, FigurePaletteSpec> = {
    'okabe-ito': {
        id: 'okabe-ito',
        label: 'Okabe-Ito (Colorblind-safe)',
        kind: 'qualitative',
        colors: ['#0072B2', '#E69F00', '#009E73', '#D55E00', '#CC79A7', '#56B4E9', '#F0E442', '#332288'],
        colorscale: [
            [0.0, '#00224e'],
            [0.25, '#0072B2'],
            [0.5, '#009E73'],
            [0.75, '#E69F00'],
            [1.0, '#F0E442'],
        ],
        divergingColorscale: [
            [0.0, '#D55E00'],
            [0.25, '#E69F00'],
            [0.5, '#F4F6F8'],
            [0.75, '#56B4E9'],
            [1.0, '#0072B2'],
        ],
    },
    viridis: {
        id: 'viridis',
        label: 'Viridis',
        kind: 'sequential',
        colors: ['#440154', '#3B528B', '#21918C', '#5EC962', '#FDE725', '#2C728E', '#8FD744', '#472D7B'],
        colorscale: [
            [0.0, '#440154'],
            [0.14, '#482475'],
            [0.29, '#414487'],
            [0.43, '#2A788E'],
            [0.57, '#22A884'],
            [0.71, '#44BF70'],
            [0.86, '#7AD151'],
            [1.0, '#FDE725'],
        ],
    },
    cividis: {
        id: 'cividis',
        label: 'Cividis (CVD-optimized)',
        kind: 'sequential',
        colors: ['#00224E', '#2A406C', '#585E6F', '#7F7D75', '#ABA071', '#D9C65F', '#FEE838', '#42506E'],
        colorscale: [
            [0.0, '#00224E'],
            [0.2, '#223D6C'],
            [0.4, '#545B6E'],
            [0.6, '#7F7D75'],
            [0.8, '#B7AA6C'],
            [1.0, '#FEE838'],
        ],
    },
    plasma: {
        id: 'plasma',
        label: 'Plasma',
        kind: 'sequential',
        colors: ['#0D0887', '#5302A3', '#8B0AA5', '#B83289', '#DB5C68', '#F48849', '#FEBC2A', '#F0F921'],
        colorscale: [
            [0.0, '#0D0887'],
            [0.17, '#5302A3'],
            [0.33, '#8B0AA5'],
            [0.5, '#B83289'],
            [0.67, '#DB5C68'],
            [0.83, '#F48849'],
            [1.0, '#F0F921'],
        ],
    },
    rdbu: {
        id: 'rdbu',
        label: 'RdBu (Diverging)',
        kind: 'diverging',
        colors: ['#2166AC', '#B2182B', '#67A9CF', '#EF8A62', '#4393C3', '#D6604D', '#92C5DE', '#F4A582'],
        colorscale: [
            [0.0, '#B2182B'],
            [0.17, '#D6604D'],
            [0.33, '#F4A582'],
            [0.5, '#F7F7F7'],
            [0.67, '#92C5DE'],
            [0.83, '#4393C3'],
            [1.0, '#2166AC'],
        ],
        divergingColorscale: [
            [0.0, '#B2182B'],
            [0.17, '#D6604D'],
            [0.33, '#F4A582'],
            [0.5, '#F7F7F7'],
            [0.67, '#92C5DE'],
            [0.83, '#4393C3'],
            [1.0, '#2166AC'],
        ],
    },
    portland: {
        id: 'portland',
        label: 'Portland',
        kind: 'diverging',
        colors: ['#0C3383', '#0A88BA', '#F2D338', '#F28F38', '#D91E1E', '#3A6EA5', '#E0A800', '#C44536'],
        colorscale: [
            [0.0, '#0C3383'],
            [0.25, '#0A88BA'],
            [0.5, '#F2D338'],
            [0.75, '#F28F38'],
            [1.0, '#D91E1E'],
        ],
        divergingColorscale: [
            [0.0, '#0C3383'],
            [0.25, '#0A88BA'],
            [0.5, '#F2D338'],
            [0.75, '#F28F38'],
            [1.0, '#D91E1E'],
        ],
    },
};

export const FIGURE_PALETTE_OPTIONS: ReadonlyArray<{ value: FigurePaletteId; label: string }> = [
    { value: 'default', label: 'Default' },
    ...FIGURE_PALETTE_IDS.map((id) => ({ value: id, label: FIGURE_PALETTES[id].label })),
];

export const FIGURE_EXPORT_DPI_OPTIONS: ReadonlyArray<{ value: FigureExportDpi; label: string; dpi: number }> = [
    { value: 1, label: '1x (100 DPI)', dpi: 100 },
    { value: 2, label: '2x (200 DPI)', dpi: 200 },
    { value: 3, label: '3x (300 DPI)', dpi: 300 },
];

export const DEFAULT_FIGURE_INSPECTOR_STATE: Readonly<FigureInspectorState> = Object.freeze({
    title: '',
    subtitle: '',
    xLabel: '',
    yLabel: '',
    xScale: 'linear',
    yScale: 'linear',
    palette: 'default',
    fontSize: 12,
    exportDpi: 3,
});

export function createDefaultFigureInspectorState(
    overrides?: Partial<FigureInspectorState>,
): FigureInspectorState {
    return {
        ...DEFAULT_FIGURE_INSPECTOR_STATE,
        ...overrides,
    };
}

export function isFigureInspectorModified(
    state: FigureInspectorState,
    baseline: FigureInspectorState = DEFAULT_FIGURE_INSPECTOR_STATE,
): boolean {
    return (
        state.title !== baseline.title ||
        state.subtitle !== baseline.subtitle ||
        state.xLabel !== baseline.xLabel ||
        state.yLabel !== baseline.yLabel ||
        state.xScale !== baseline.xScale ||
        state.yScale !== baseline.yScale ||
        state.palette !== baseline.palette ||
        state.fontSize !== baseline.fontSize ||
        state.exportDpi !== baseline.exportDpi
    );
}

export function exportDpiToNumber(scale: FigureExportDpi): number {
    const matched = FIGURE_EXPORT_DPI_OPTIONS.find((opt) => opt.value === scale);
    return matched ? matched.dpi : 300;
}

export function getFigurePaletteColor(paletteId: FigureColorblindPaletteId, index: number): string {
    const colors = FIGURE_PALETTES[paletteId].colors;
    const safeIndex = ((Math.trunc(index) % colors.length) + colors.length) % colors.length;
    return colors[safeIndex];
}

export function getFigurePaletteColorscale(
    paletteId: FigureColorblindPaletteId,
    diverging = false,
): Array<[number, string]> {
    const spec = FIGURE_PALETTES[paletteId];
    const source = diverging && spec.divergingColorscale ? spec.divergingColorscale : spec.colorscale;
    return source.map(([stop, hex]) => [stop, hex]);
}

export function sanitizeFigureFilename(label: string, fallback = 'bms-figure'): string {
    const cleaned = String(label ?? '')
        .toLowerCase()
        .replace(/[^a-z0-9]+/g, '-')
        .replace(/^-+|-+$/g, '')
        .slice(0, 64);
    return cleaned || fallback;
}

function escapeHtml(text: string): string {
    return text.replaceAll('&', '&amp;').replaceAll('<', '&lt;').replaceAll('>', '&gt;');
}

function asRecord(value: unknown): Record<string, unknown> {
    return value !== null && typeof value === 'object' && !Array.isArray(value)
        ? (value as Record<string, unknown>)
        : {};
}

function clampFontSize(fontSize: number): number {
    if (!Number.isFinite(fontSize)) return DEFAULT_FIGURE_INSPECTOR_STATE.fontSize;
    return Math.min(32, Math.max(8, Math.round(fontSize)));
}

const CONTINUOUS_TRACE_TYPES = new Set([
    'heatmap',
    'contour',
    'surface',
    'histogram2d',
    'histogram2dcontour',
    'choropleth',
]);

const NON_CARTESIAN_TRACE_TYPES = new Set(['pie', 'sunburst', 'treemap', 'icicle', 'indicator']);
const THREE_D_TRACE_TYPES = new Set(['scatter3d', 'surface', 'mesh3d', 'cone', 'streamtube', 'volume', 'isosurface']);
const DIVERGING_COLORSCALE_PATTERN = /^(rdbu|bluered|picnic|portland|rdylbu|rdylgn|spectral)$/i;
const MUTED_GRAY_HEX = '#94a3b8';

function isDivergingTrace(trace: Record<string, unknown>): boolean {
    if (trace.zmid === 0) return true;
    if (typeof trace.zmin === 'number' && typeof trace.zmax === 'number' && trace.zmin < 0 && trace.zmax > 0) {
        return true;
    }
    if (typeof trace.colorscale === 'string' && DIVERGING_COLORSCALE_PATTERN.test(trace.colorscale)) {
        return true;
    }
    return false;
}

function extractTitleText(title: unknown): string {
    if (typeof title === 'string') return title;
    const rec = asRecord(title);
    return typeof rec.text === 'string' ? rec.text : '';
}

function applyPaletteToTraces(traces: Record<string, unknown>[], palette: FigurePaletteId): Record<string, unknown>[] {
    if (palette === 'default' || !(palette in FIGURE_PALETTES)) {
        return traces;
    }
    const spec = FIGURE_PALETTES[palette];
    let discreteIndex = 0;

    return traces.map((rawTrace) => {
        const trace: Record<string, unknown> = { ...rawTrace };
        const type = typeof trace.type === 'string' ? trace.type.toLowerCase() : 'scatter';

        if (CONTINUOUS_TRACE_TYPES.has(type)) {
            trace.colorscale = getFigurePaletteColorscale(palette, isDivergingTrace(trace));
            return trace;
        }

        if (type === 'pie') {
            const valuesLen = Array.isArray(trace.values) ? trace.values.length : 0;
            const labelsLen = Array.isArray(trace.labels) ? trace.labels.length : 0;
            const sliceCount = Math.max(valuesLen, labelsLen, spec.colors.length);
            const colors = Array.from({ length: sliceCount }, (_, idx) => getFigurePaletteColor(palette, idx));
            trace.marker = { ...asRecord(trace.marker), colors };
            return trace;
        }

        if ((type === 'scatter' || type === 'scattergl') && trace.mode === 'text') {
            return trace;
        }

        const marker = asRecord(trace.marker);
        const markerColor = marker.color;

        const hasNumericColorArray =
            Array.isArray(markerColor) &&
            markerColor.some((item) => typeof item === 'number' && Number.isFinite(item));
        const hasContinuousMarkerScale =
            hasNumericColorArray ||
            (marker.showscale === true && (Array.isArray(markerColor) || marker.colorscale !== undefined));

        if (hasContinuousMarkerScale) {
            trace.marker = {
                ...marker,
                colorscale: getFigurePaletteColorscale(palette, false),
            };
            return trace;
        }

        if (
            typeof trace.name === 'string' &&
            trace.name.toLowerCase().includes('unavailable') &&
            typeof markerColor === 'string' &&
            markerColor.toLowerCase() === MUTED_GRAY_HEX
        ) {
            return trace;
        }

        if (Array.isArray(markerColor) && markerColor.some((item) => typeof item === 'string')) {
            const mappedLookup = new Map<string, string>();
            const nextColors = markerColor.map((entry) => {
                if (typeof entry !== 'string') return entry;
                if (entry.toLowerCase() === MUTED_GRAY_HEX) return entry;
                const existing = mappedLookup.get(entry);
                if (existing) return existing;
                const assigned = getFigurePaletteColor(palette, discreteIndex++);
                mappedLookup.set(entry, assigned);
                return assigned;
            });
            trace.marker = { ...marker, color: nextColors };
            return trace;
        }

        const assignedColor = getFigurePaletteColor(palette, discreteIndex++);
        trace.marker = { ...marker, color: assignedColor };

        const hasLines =
            trace.line !== undefined ||
            type === 'box' ||
            type === 'violin' ||
            (typeof trace.mode === 'string' && trace.mode.includes('lines'));
        if (hasLines) {
            trace.line = { ...asRecord(trace.line), color: assignedColor };
        }
        return trace;
    });
}

interface AxisInspection {
    positiveCount: number;
    nonPositiveCount: number;
    nonFiniteCount: number;
    categoricalCount: number;
}

function inspectAxisValues(traces: Record<string, unknown>[], axisKey: 'x' | 'y'): AxisInspection {
    let positiveCount = 0;
    let nonPositiveCount = 0;
    let nonFiniteCount = 0;
    let categoricalCount = 0;

    for (const trace of traces) {
        const type = typeof trace.type === 'string' ? trace.type.toLowerCase() : 'scatter';
        if (NON_CARTESIAN_TRACE_TYPES.has(type)) continue;
        const values = trace[axisKey];
        if (!Array.isArray(values)) continue;
        for (const item of values) {
            if (item === null || item === undefined) continue;
            if (typeof item === 'number') {
                if (!Number.isFinite(item)) {
                    nonFiniteCount += 1;
                } else if (item > 0) {
                    positiveCount += 1;
                } else {
                    nonPositiveCount += 1;
                }
            } else if (typeof item === 'string' && item.trim() !== '') {
                categoricalCount += 1;
            }
        }
    }

    return { positiveCount, nonPositiveCount, nonFiniteCount, categoricalCount };
}

function sanitizeAxisValuesForLog(traces: Record<string, unknown>[], axisKey: 'x' | 'y'): Record<string, unknown>[] {
    return traces.map((trace) => {
        const type = typeof trace.type === 'string' ? trace.type.toLowerCase() : 'scatter';
        if (NON_CARTESIAN_TRACE_TYPES.has(type)) return trace;
        const values = trace[axisKey];
        if (!Array.isArray(values)) return trace;
        let changed = false;
        const nextValues = values.map((item) => {
            if (typeof item === 'number' && (!Number.isFinite(item) || item <= 0)) {
                changed = true;
                return null;
            }
            return item;
        });
        return changed ? { ...trace, [axisKey]: nextValues } : trace;
    });
}

function updateAxisConfig(
    existingAxis: unknown,
    labelOverride: string,
    effectiveScale: 'linear' | 'log' | null,
    fontSize: number,
    fontSizeModified: boolean,
): Record<string, unknown> | undefined {
    const hasExisting = existingAxis !== undefined && existingAxis !== null && typeof existingAxis === 'object';
    const cleanLabel = labelOverride.trim();
    const existing = asRecord(existingAxis);
    const shouldTouchFont = fontSizeModified && hasExisting && existing.title !== undefined;
    if (!cleanLabel && effectiveScale === null && !shouldTouchFont) {
        return hasExisting ? { ...existing } : undefined;
    }

    const nextAxis: Record<string, unknown> = { ...existing };

    if (cleanLabel) {
        const existingTitle = typeof existing.title === 'object' && existing.title !== null
            ? asRecord(existing.title)
            : {};
        nextAxis.title = {
            ...existingTitle,
            text: escapeHtml(cleanLabel),
            font: {
                ...asRecord(existingTitle.font),
                size: fontSize,
            },
        };
    } else if (shouldTouchFont) {
        if (typeof existing.title === 'string') {
            nextAxis.title = { text: existing.title, font: { size: fontSize } };
        } else {
            const existingTitle = asRecord(existing.title);
            nextAxis.title = {
                ...existingTitle,
                font: {
                    ...asRecord(existingTitle.font),
                    size: fontSize,
                },
            };
        }
    }

    if (effectiveScale === 'log') {
        nextAxis.type = 'log';
        if (nextAxis.rangemode === 'tozero') {
            delete nextAxis.rangemode;
        }
        if (Array.isArray(nextAxis.range)) {
            const hasInvalidBound = nextAxis.range.some(
                (bound) => typeof bound === 'number' && (!Number.isFinite(bound) || bound <= 0),
            );
            if (hasInvalidBound) {
                delete nextAxis.range;
            }
        }
    } else if (effectiveScale === 'linear') {
        nextAxis.type = 'linear';
    }

    return nextAxis;
}

export function applyFigureInspectorToPlot(
    data: Data[],
    layout: Partial<Layout>,
    state: FigureInspectorState,
): FigureInspectorApplyResult {
    const warnings: string[] = [];
    const fontSize = clampFontSize(state.fontSize);
    const fontSizeModified = fontSize !== DEFAULT_FIGURE_INSPECTOR_STATE.fontSize;

    let nextTraces: Record<string, unknown>[] = data.map((trace) => ({ ...asRecord(trace) }));
    const rawLayout = asRecord(layout);
    const nextLayout: Record<string, unknown> = { ...rawLayout };

    const allNonCartesian =
        nextTraces.length > 0 &&
        nextTraces.every((trace) => NON_CARTESIAN_TRACE_TYPES.has(String(trace.type ?? 'scatter').toLowerCase()));
    const hasScene =
        (rawLayout.scene !== undefined && rawLayout.scene !== null && typeof rawLayout.scene === 'object') ||
        nextTraces.some((trace) => THREE_D_TRACE_TYPES.has(String(trace.type ?? '').toLowerCase()));
    const isSceneOnly = hasScene && rawLayout.xaxis === undefined && rawLayout.yaxis === undefined;

    const resolveAxisScale = (
        axisKey: 'x' | 'y',
        requested: FigureScaleMode,
        existingAxis: unknown,
    ): 'linear' | 'log' | null => {
        const existingType = asRecord(existingAxis).type;
        if (requested === 'linear') {
            return existingType === 'log' ? 'linear' : null;
        }
        const axisName = axisKey === 'x' ? 'X-axis' : 'Y-axis';
        if (allNonCartesian) {
            warnings.push(`${axisName} log scale is not supported for this chart type; keeping default scale.`);
            return null;
        }
        if (existingType === 'category') {
            warnings.push(`${axisName} uses categorical labels; keeping categorical scale instead of log10.`);
            return null;
        }
        const stats = inspectAxisValues(nextTraces, axisKey);
        if (stats.categoricalCount > 0 && stats.positiveCount === 0 && stats.nonPositiveCount === 0) {
            warnings.push(`${axisName} uses categorical labels; keeping categorical scale instead of log10.`);
            return null;
        }
        if (stats.positiveCount === 0 && (stats.nonPositiveCount > 0 || stats.nonFiniteCount > 0)) {
            warnings.push(`${axisName} contains no positive values (> 0); keeping linear scale instead of log10.`);
            return 'linear';
        }
        if (stats.nonPositiveCount > 0 || stats.nonFiniteCount > 0) {
            const omitted = stats.nonPositiveCount + stats.nonFiniteCount;
            nextTraces = sanitizeAxisValuesForLog(nextTraces, axisKey);
            warnings.push(
                `${axisName} log10 scale omitted ${omitted} non-positive value${omitted === 1 ? '' : 's'} (<= 0).`,
            );
            return 'log';
        }
        return 'log';
    };

    if (isSceneOnly) {
        const existingScene = asRecord(rawLayout.scene);
        const xScale = resolveAxisScale('x', state.xScale, existingScene.xaxis);
        const yScale = resolveAxisScale('y', state.yScale, existingScene.yaxis);
        const nextSceneX = updateAxisConfig(existingScene.xaxis, state.xLabel, xScale, fontSize, fontSizeModified);
        const nextSceneY = updateAxisConfig(existingScene.yaxis, state.yLabel, yScale, fontSize, fontSizeModified);
        const nextSceneZ = updateAxisConfig(existingScene.zaxis, '', null, fontSize, fontSizeModified);
        nextLayout.scene = {
            ...existingScene,
            ...(nextSceneX !== undefined ? { xaxis: nextSceneX } : {}),
            ...(nextSceneY !== undefined ? { yaxis: nextSceneY } : {}),
            ...(nextSceneZ !== undefined ? { zaxis: nextSceneZ } : {}),
        };
    } else {
        const xScale = resolveAxisScale('x', state.xScale, rawLayout.xaxis);
        const yScale = resolveAxisScale('y', state.yScale, rawLayout.yaxis);
        const nextX = updateAxisConfig(rawLayout.xaxis, state.xLabel, xScale, fontSize, fontSizeModified);
        const nextY = updateAxisConfig(rawLayout.yaxis, state.yLabel, yScale, fontSize, fontSizeModified);
        if (nextX !== undefined) nextLayout.xaxis = nextX;
        if (nextY !== undefined) nextLayout.yaxis = nextY;
    }

    nextTraces = applyPaletteToTraces(nextTraces, state.palette);
    if (state.palette !== 'default' && state.palette in FIGURE_PALETTES) {
        nextLayout.colorway = [...FIGURE_PALETTES[state.palette].colors];
    }

    const existingFont = asRecord(rawLayout.font);
    nextLayout.font = {
        ...existingFont,
        ...(fontSizeModified || existingFont.size === undefined ? { size: fontSize } : {}),
    };

    const cleanTitle = state.title.trim();
    const cleanSubtitle = state.subtitle.trim();
    if (cleanTitle || cleanSubtitle) {
        const existingTitleObj = typeof rawLayout.title === 'object' && rawLayout.title !== null
            ? asRecord(rawLayout.title)
            : {};
        const existingText = extractTitleText(rawLayout.title).trim();
        let titleText = '';
        if (cleanTitle && cleanSubtitle) {
            titleText = `${escapeHtml(cleanTitle)}<br><sup>${escapeHtml(cleanSubtitle)}</sup>`;
        } else if (cleanTitle) {
            titleText = escapeHtml(cleanTitle);
        } else if (existingText) {
            titleText = `${existingText}<br><sup>${escapeHtml(cleanSubtitle)}</sup>`;
        } else {
            titleText = `<sup>${escapeHtml(cleanSubtitle)}</sup>`;
        }
        nextLayout.title = {
            ...existingTitleObj,
            text: titleText,
            font: {
                ...asRecord(existingTitleObj.font),
                size: Math.max(12, fontSize + 2),
            },
        };
        const existingMargin = asRecord(rawLayout.margin);
        const currentTop = typeof existingMargin.t === 'number' && Number.isFinite(existingMargin.t)
            ? existingMargin.t
            : 24;
        const minTop = cleanSubtitle ? 64 : 48;
        nextLayout.margin = {
            ...existingMargin,
            t: Math.max(currentTop, minTop),
        };
    } else if (rawLayout.margin && typeof rawLayout.margin === 'object') {
        nextLayout.margin = { ...asRecord(rawLayout.margin) };
    }

    return {
        data: nextTraces as Data[],
        layout: nextLayout as Partial<Layout>,
        warnings,
    };
}
