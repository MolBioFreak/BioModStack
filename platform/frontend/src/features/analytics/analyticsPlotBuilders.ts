import type { Data, Layout } from 'plotly.js';
import type { CorrelationMatrix, Design, JobAnalytics, PersistedAnalysisRun } from '../../lib/api';
import type { AnalysisLens } from '../../components/designOutputSource';
import { histogramTraceFromStored } from '../../lib/cohortAnalytics';
import {
    AXIS_COLOR,
    CHART_BG,
    FONT_COLOR,
    getPpiflowScopeLabel,
    GRID_COLOR,
    PLOT_BG,
    type MetricOption,
} from './analyticsTypes';

interface CreateAnalyticsPlotBuildersArgs {
    designs: Design[];
    getMetricValue: (design: Design, key: string) => number | null;
    getMetricLabel: (key: string) => string;
    metricLookup: Map<string, MetricOption>;
    resolvedColorScale: string;
    pointSize: number;
    jobAnalyticsData: JobAnalytics | null | undefined;
    storedCorrelationRun: PersistedAnalysisRun<CorrelationMatrix> | null | undefined;
    designLensById: Map<string, AnalysisLens | null>;
}

export function createAnalyticsPlotBuilders({
    designs,
    getMetricValue,
    getMetricLabel,
    metricLookup,
    resolvedColorScale,
    pointSize,
    jobAnalyticsData,
    storedCorrelationRun,
    designLensById,
}: CreateAnalyticsPlotBuildersArgs) {
    const make2DLayout = (xKey: string, yKey: string, overrides: Partial<Layout> = {}): Partial<Layout> => ({
        paper_bgcolor: CHART_BG,
        plot_bgcolor: PLOT_BG,
        font: { color: FONT_COLOR, size: 11 },
        margin: { l: 58, r: 24, t: 24, b: 54 },
        hovermode: 'closest',
        xaxis: {
            title: { text: getMetricLabel(xKey), font: { color: AXIS_COLOR } },
            gridcolor: GRID_COLOR,
            color: AXIS_COLOR,
            zeroline: false,
        },
        yaxis: {
            title: { text: getMetricLabel(yKey), font: { color: AXIS_COLOR } },
            gridcolor: GRID_COLOR,
            color: AXIS_COLOR,
            zeroline: false,
        },
        ...overrides,
    });

    const make3DLayout = (xKey: string, yKey: string, zKey: string): Partial<Layout> => ({
        paper_bgcolor: CHART_BG,
        font: { color: FONT_COLOR, size: 11 },
        margin: { l: 0, r: 0, t: 18, b: 0 },
        scene: {
            bgcolor: CHART_BG,
            xaxis: { title: { text: getMetricLabel(xKey) }, gridcolor: GRID_COLOR, color: AXIS_COLOR },
            yaxis: { title: { text: getMetricLabel(yKey) }, gridcolor: GRID_COLOR, color: AXIS_COLOR },
            zaxis: { title: { text: getMetricLabel(zKey) }, gridcolor: GRID_COLOR, color: AXIS_COLOR },
        },
    });

    const scatterCache = new Map<string, Data[]>();
    const categoryScatterCache = new Map<string, Data[]>();
    const histogramCache = new Map<string, Data[]>();
    const correlationCache = new Map<string, { labels: string[]; matrix: number[][] } | null>();
    const scatter3dCache = new Map<string, Data[]>();
    const ppiflowScopeBoxCache = new Map<string, Data[]>();

    const buildScatter = (xKey: string, yKey: string, colorKey?: string | null): Data[] => {
        const cacheKey = `${xKey}::${yKey}::${colorKey || ''}::${resolvedColorScale}::${pointSize}`;
        const cached = scatterCache.get(cacheKey);
        if (cached) return cached;

        const xValues: number[] = [];
        const yValues: number[] = [];
        const colors: number[] = [];
        const names: string[] = [];

        for (const design of designs) {
            const x = getMetricValue(design, xKey);
            const y = getMetricValue(design, yKey);
            if (x == null || y == null) continue;
            xValues.push(x);
            yValues.push(y);
            if (colorKey) {
                colors.push(getMetricValue(design, colorKey) ?? 0);
            }
            names.push(design.name);
        }

        if (!xValues.length) {
            scatterCache.set(cacheKey, []);
            return [];
        }

        const markerColor = colorKey ? colors : (metricLookup.get(yKey)?.color || '#60a5fa');

        const result = [{
            type: 'scatter',
            mode: 'markers',
            x: xValues,
            y: yValues,
            text: names,
            hovertemplate: [
                '<b>%{text}</b>',
                `${getMetricLabel(xKey)}: %{x:.3f}`,
                `${getMetricLabel(yKey)}: %{y:.3f}`,
                colorKey ? `${getMetricLabel(colorKey)}: %{marker.color:.3f}` : '',
                '<extra></extra>',
            ].filter(Boolean).join('<br>'),
            marker: {
                size: pointSize,
                opacity: 0.82,
                color: markerColor,
                colorscale: resolvedColorScale,
                showscale: !!colorKey,
                colorbar: colorKey ? { title: { text: getMetricLabel(colorKey), font: { color: FONT_COLOR } }, tickfont: { color: AXIS_COLOR } } : undefined,
                line: { color: '#ffffff18', width: 0.8 },
            },
        } as Data];
        scatterCache.set(cacheKey, result);
        return result;
    };

    const buildCategoryScatter = (
        categoryKey: string,
        yKey: string,
        colorKey?: string | null,
        categoryLabelFormatter?: (value: number) => string,
    ): Data[] => {
        const cacheKey = `${categoryKey}::${yKey}::${colorKey || ''}::${resolvedColorScale}::${pointSize}::${categoryLabelFormatter ? 'fmt' : 'raw'}`;
        const cached = categoryScatterCache.get(cacheKey);
        if (cached) return cached;

        const points = designs
            .map((design) => {
                const categoryValue = getMetricValue(design, categoryKey);
                const yValue = getMetricValue(design, yKey);
                if (categoryValue == null || yValue == null) return null;
                const colorValue = colorKey ? (getMetricValue(design, colorKey) ?? 0) : null;
                return {
                    categoryValue,
                    xLabel: categoryLabelFormatter ? categoryLabelFormatter(categoryValue) : `${getMetricLabel(categoryKey)} ${Math.round(categoryValue)}`,
                    yValue,
                    colorValue,
                    name: design.name,
                };
            })
            .filter((point): point is {
                categoryValue: number;
                xLabel: string;
                yValue: number;
                colorValue: number | null;
                name: string;
            } => point != null)
            .sort((left, right) => left.categoryValue - right.categoryValue || left.yValue - right.yValue);

        if (!points.length) {
            categoryScatterCache.set(cacheKey, []);
            return [];
        }

        const result = [{
            type: 'scatter',
            mode: 'markers',
            x: points.map((point) => point.xLabel),
            y: points.map((point) => point.yValue),
            text: points.map((point) => point.name),
            hovertemplate: [
                '<b>%{text}</b>',
                `${getMetricLabel(categoryKey)}: %{x}`,
                `${getMetricLabel(yKey)}: %{y:.3f}`,
                colorKey ? `${getMetricLabel(colorKey)}: %{marker.color:.3f}` : '',
                '<extra></extra>',
            ].filter(Boolean).join('<br>'),
            marker: {
                size: pointSize,
                opacity: 0.78,
                color: colorKey ? points.map((point) => point.colorValue ?? 0) : (metricLookup.get(yKey)?.color || '#60a5fa'),
                colorscale: resolvedColorScale,
                showscale: !!colorKey,
                colorbar: colorKey ? { title: { text: getMetricLabel(colorKey), font: { color: FONT_COLOR } }, tickfont: { color: AXIS_COLOR } } : undefined,
                line: { color: '#ffffff18', width: 0.6 },
            },
        } as Data];
        categoryScatterCache.set(cacheKey, result);
        return result;
    };

    const buildHistogram = (key: string): Data[] => {
        const cached = histogramCache.get(key);
        if (cached) return cached;
        const dist = jobAnalyticsData?.metrics?.[key];
        if (!dist || !dist.histogram_bins?.length || !dist.histogram_counts?.length) {
            histogramCache.set(key, []);
            return [];
        }
        const result = histogramTraceFromStored(dist.histogram_bins, dist.histogram_counts, {
            label: getMetricLabel(key),
            color: metricLookup.get(key)?.color || '#60a5fa',
            lineColor: '#ffffff18',
            opacity: 0.88,
            hoverUnit: 'Count',
        });
        histogramCache.set(key, result);
        return result;
    };

    const buildCorrelationMatrix = (keys: string[]) => {
        const cacheKey = keys.join('::');
        const cached = correlationCache.get(cacheKey);
        if (cached !== undefined) return cached;
        const stored = storedCorrelationRun?.result;
        if (!stored || !Array.isArray(stored.metrics) || !Array.isArray(stored.matrix)) {
            correlationCache.set(cacheKey, null);
            return null;
        }
        const uniqueKeys = keys.filter((key, index) => keys.indexOf(key) === index && stored.metrics.includes(key));
        if (uniqueKeys.length < 2) {
            correlationCache.set(cacheKey, null);
            return null;
        }
        const indices = uniqueKeys.map((key) => stored.metrics.indexOf(key));
        const matrix = indices.map((ix) => indices.map((iy) => stored.matrix[ix]?.[iy] ?? 0));
        const result = {
            labels: uniqueKeys.map((key) => getMetricLabel(key)),
            matrix,
        };
        correlationCache.set(cacheKey, result);
        return result;
    };

    const build3DScatter = (xKey: string, yKey: string, zKey: string, colorKey: string): Data[] => {
        const cacheKey = `${xKey}::${yKey}::${zKey}::${colorKey}::${resolvedColorScale}::${pointSize}`;
        const cached = scatter3dCache.get(cacheKey);
        if (cached) return cached;
        const xValues: number[] = [];
        const yValues: number[] = [];
        const zValues: number[] = [];
        const colorValues: number[] = [];
        const names: string[] = [];

        for (const design of designs) {
            const x = getMetricValue(design, xKey);
            const y = getMetricValue(design, yKey);
            const z = getMetricValue(design, zKey);
            if (x == null || y == null || z == null) continue;
            xValues.push(x);
            yValues.push(y);
            zValues.push(z);
            colorValues.push(getMetricValue(design, colorKey) ?? 0);
            names.push(design.name);
        }

        if (!xValues.length) {
            scatter3dCache.set(cacheKey, []);
            return [];
        }

        const result = [{
            type: 'scatter3d',
            mode: 'markers',
            x: xValues,
            y: yValues,
            z: zValues,
            text: names,
            hovertemplate: [
                '<b>%{text}</b>',
                `${getMetricLabel(xKey)}: %{x:.3f}`,
                `${getMetricLabel(yKey)}: %{y:.3f}`,
                `${getMetricLabel(zKey)}: %{z:.3f}`,
                '<extra></extra>',
            ].join('<br>'),
            marker: {
                size: pointSize,
                opacity: 0.84,
                color: colorKey ? colorValues : '#60a5fa',
                colorscale: resolvedColorScale,
                showscale: !!colorKey,
                colorbar: {
                    title: { text: getMetricLabel(colorKey), font: { color: FONT_COLOR } },
                    tickfont: { color: AXIS_COLOR },
                },
                line: { width: 0 },
            },
        } as Data];
        scatter3dCache.set(cacheKey, result);
        return result;
    };

    const buildPpiflowScopeBoxPlot = (yKey: string): Data[] => {
        const cacheKey = `${yKey}::scope-box`;
        const cached = ppiflowScopeBoxCache.get(cacheKey);
        if (cached) return cached;

        const buckets = new Map<string, Array<{ value: number; name: string }>>();
        for (const design of designs) {
            if (designLensById.get(design.id) !== 'ppiflow') continue;
            const value = getMetricValue(design, yKey);
            if (value == null) continue;
            const scopeLabel = getPpiflowScopeLabel(design);
            const existing = buckets.get(scopeLabel) ?? [];
            existing.push({ value, name: design.name });
            buckets.set(scopeLabel, existing);
        }

        const result = Array.from(buckets.entries()).map(([scopeLabel, points]) => ({
            type: 'box',
            name: scopeLabel,
            y: points.map((point) => point.value),
            text: points.map((point) => point.name),
            boxpoints: 'all',
            jitter: 0.35,
            pointpos: 0,
            marker: {
                color: metricLookup.get(yKey)?.color || '#d946ef',
                opacity: 0.75,
                size: Math.max(5, pointSize),
            },
            line: {
                color: metricLookup.get(yKey)?.color || '#d946ef',
                width: 1.4,
            },
            hovertemplate: [
                '<b>%{text}</b>',
                `Scope: ${scopeLabel}`,
                `${getMetricLabel(yKey)}: %{y:.3f}`,
                '<extra></extra>',
            ].join('<br>'),
        } as Data));

        ppiflowScopeBoxCache.set(cacheKey, result);
        return result;
    };

    return {
        make2DLayout,
        make3DLayout,
        buildScatter,
        buildCategoryScatter,
        buildHistogram,
        buildCorrelationMatrix,
        build3DScatter,
        buildPpiflowScopeBoxPlot,
    };
}

export type AnalyticsPlotBuilders = ReturnType<typeof createAnalyticsPlotBuilders>;
