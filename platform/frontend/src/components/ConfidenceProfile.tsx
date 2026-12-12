// Shared owner extracted from AnalyticsDashboard's working pLDDT chart.
import { useEffect, useMemo, useRef, useState } from 'react';
import { InspectablePlot } from './InspectablePlot';
import type { Data, Layout, Legend } from 'plotly.js';
import type { AtomRef } from '../structureViewer/contracts/structureIdentity';
import type { ChainMetric } from '../lib/api';
import { useThemeColors } from './useThemeColors';

const DEFAULT_PLOT_CONFIG = {
    responsive: true,
    displayModeBar: 'hover' as const,
    displaylogo: false,
    toImageButtonOptions: { format: 'svg' as const },
};
const CHAIN_COLORS = ['#60a5fa', '#2dd4bf', '#f59e0b', '#a78bfa', '#f472b6', '#34d399'];
export type ConfidenceChainMetric = ChainMetric & {
    positionLabels?: string[];
    identities?: AtomRef[];
    label?: string;
    role?: string;
    color?: string;
};
type ConfidenceProfileProps = {
    chainMetrics: Record<string, ConfidenceChainMetric>;
    onInspect?: (ref: AtomRef) => void;
    height?: number;
    /** Atomic identity key (e.g. job:design:documentSha) so Plotly resets stale axes/zoom across alternatives. */
    selectionKey?: string;
};

export function ConfidenceProfile({ chainMetrics, onInspect, height = 270, selectionKey }: ConfidenceProfileProps) {
    const colors = useThemeColors();
    const container = useRef<HTMLDivElement>(null);
    const [width, setWidth] = useState<number>();
    // Resize with the results grid / side panel as well as with the window.
    useEffect(() => {
        const element = container.current;
        if (!element || typeof ResizeObserver === 'undefined') return;
        const observer = new ResizeObserver(([entry]) => {
            const nextWidth = Math.floor(entry.contentRect.width);
            if (nextWidth > 0) setWidth(nextWidth);
        });
        observer.observe(element);
        return () => observer.disconnect();
    }, []);

    const profile = useMemo(() => {
        const chains = Object.entries(chainMetrics || {})
            .filter(([, metric]) => (
                metric.type !== 'ligand'
                && Array.isArray(metric.plddt)
                && metric.plddt.some((value) => typeof value === 'number' && Number.isFinite(value))
            ))
            .sort(([leftId, leftMetric], [rightId, rightMetric]) => {
                const order: Record<string, number> = { protein: 0, dna: 1, rna: 2, ligand: 3 };
                return (order[leftMetric.type] ?? 4) - (order[rightMetric.type] ?? 4) || leftId.localeCompare(rightId);
            });
        // Only use native numbers when the supplied labels describe those exact
        // positions. Insertion codes remain categorical, never parsed as integers.
        const categorical = chains.some(([, metric]) => metric.positionLabels?.some(
            (label, index) => label !== String(metric.residue_numbers?.[index]),
        ));
        const positional = chains.some(([, metric]) => !metric.positionLabels && !metric.residue_numbers);
        const categories: string[] = [];
        const seen = new Set<string>();
        const data = chains.map(([chainId, metric], index) => {
            const positions = metric.positionLabels ?? metric.residue_numbers
                ?? Array.from({ length: metric.length }, (_, value) => value + 1);
            const labels = positions.map(String);
            if (categorical) labels.forEach(label => {
                if (!seen.has(label)) { seen.add(label); categories.push(label); }
            });
            const baseLabel = metric.label ?? `Chain ${chainId}`;
            const traceName = metric.role && !baseLabel.toLowerCase().includes(metric.role.toLowerCase())
                ? `${baseLabel} (${metric.role})`
                : baseLabel;
            const roleTypeLabel = metric.role ? `${metric.role} · ${metric.type}` : metric.type;
            return {
                type: 'scatter' as const,
                mode: 'lines' as const,
                x: categorical ? labels : (metric.residue_numbers ?? positions),
                y: metric.plddt,
                text: labels,
                customdata: metric.identities,
                name: traceName,
                meta: [traceName, roleTypeLabel, metric.avg_plddt?.toFixed(1) ?? 'n/a'],
                line: { width: 1.8, color: metric.color ?? CHAIN_COLORS[index % CHAIN_COLORS.length], shape: 'linear' as const },
                hovertemplate: '<b>%{meta[0]}</b><br>Position %{text}<br>pLDDT: %{y}<br>%{meta[1]} · mean %{meta[2]}<extra></extra>',
            };
        });
        const numericPositions = categorical ? [] : data.flatMap(trace => trace.x.map(Number)).filter(Number.isFinite);
        const numericExtent = numericPositions.reduce(([min, max], value) => [Math.min(min, value), Math.max(max, value)], [Infinity, -Infinity]);
        const signature = [
            selectionKey ?? '',
            categorical ? 'cat' : 'num',
            ...chains.map(([cid, metric]) => `${cid}:${metric.label ?? ''}:${metric.role ?? ''}:${metric.plddt.length}:${metric.plddt[0] ?? ''}:${metric.plddt[metric.plddt.length - 1] ?? ''}`),
        ].join('|');
        return { data: data as Data[], categorical, categories, positional, numericExtent, signature };
    }, [chainMetrics, selectionKey]);

    if (profile.data.length === 0) {
        return null;
    }

    const tickCount = Math.max(3, Math.min(7, Math.floor(((width ?? 600) - 70) / 60)));
    const [firstPosition, lastPosition] = profile.numericExtent;
    const numericTicks = Number.isFinite(firstPosition) && Number.isFinite(lastPosition)
        ? [...new Set(Array.from({ length: tickCount }, (_, i) => Math.round(firstPosition + i * (lastPosition - firstPosition) / (tickCount - 1))))]
        : undefined;
    const categoryTicks = profile.categories.filter((_, index, all) =>
        index % Math.max(1, Math.ceil(all.length / tickCount)) === 0,
    );
    // Plotly also reserves legend padding beyond the 64px axis margins.
    const legendColumns = Math.max(1, Math.floor(((width ?? 600) - 80) / 125));
    const legendRows = Math.min(6, Math.ceil(profile.data.length / legendColumns));
    const legendHeight = Math.max(28, legendRows * 24);
    const plotHeight = height + Math.max(0, legendHeight - 44);
    const layout: Partial<Layout> = {
        autosize: true,
        width,
        height: plotHeight,
        datarevision: profile.signature,
        paper_bgcolor: 'transparent',
        plot_bgcolor: colors.bgSecondary,
        font: { color: colors.textPrimary, size: 12 },
        xaxis: {
            type: profile.categorical ? 'category' : 'linear',
            title: { text: profile.positional ? 'Profile position' : 'Residue number', standoff: 8 },
            ...(profile.categorical ? {
                categoryorder: 'array',
                categoryarray: profile.categories,
                tickmode: 'array',
                tickvals: categoryTicks,
                ticktext: categoryTicks.map(label => label.length > 14 ? `${label.slice(0, 12)}…` : label),
            } : { tickmode: 'array', tickvals: numericTicks, tickformat: 'd' }),
            tickangle: 0,
            automargin: true,
            showgrid: false,
            color: colors.textSecondary,
            zeroline: false,
            ticks: 'outside',
            ticklen: 5,
            tickcolor: colors.borderPrimary,
        },
        yaxis: {
            title: { text: 'pLDDT', standoff: 6 },
            gridcolor: colors.borderPrimary,
            color: colors.textSecondary,
            range: [0, 100],
            dtick: 20,
            automargin: true,
            zeroline: false,
            ticks: 'outside',
            ticklen: 5,
            tickcolor: colors.borderPrimary,
        },
        margin: { l: 48, r: 16, t: legendHeight + 40, b: 48 },
        // Reserve separate toolbar and wrapped-legend space without shrinking
        // the scientific plot. Bound only unusually large complexes.
        showlegend: true,
        legend: {
            orientation: 'h',
            entrywidth: 80,
            entrywidthmode: 'pixels',
            x: 0,
            xanchor: 'left',
            y: 1.04,
            yanchor: 'bottom',
            maxheight: legendHeight,
            font: { size: 12, color: colors.textPrimary },
            bgcolor: colors.bgSecondary,
            itemclick: 'toggle',
            itemdoubleclick: 'toggleothers',
        } as Partial<Legend> & { maxheight: number }, // Plotly 3.3 supports this; bundled declarations lag.
        shapes: [
            { type: 'rect', x0: 0, x1: 1, xref: 'paper', y0: 90, y1: 100, fillcolor: 'rgba(29,78,216,0.10)', line: { width: 0 }, layer: 'below' },
            { type: 'rect', x0: 0, x1: 1, xref: 'paper', y0: 70, y1: 90, fillcolor: 'rgba(13,148,136,0.10)', line: { width: 0 }, layer: 'below' },
            { type: 'rect', x0: 0, x1: 1, xref: 'paper', y0: 50, y1: 70, fillcolor: 'rgba(202,138,4,0.10)', line: { width: 0 }, layer: 'below' },
            { type: 'rect', x0: 0, x1: 1, xref: 'paper', y0: 0, y1: 50, fillcolor: 'rgba(220,38,38,0.10)', line: { width: 0 }, layer: 'below' },
        ],
        hovermode: 'closest',
        hoverlabel: { bgcolor: colors.bgSecondary, bordercolor: colors.borderPrimary, font: { color: colors.textPrimary }, namelength: -1 },
        dragmode: 'zoom',
    };

    return <div ref={container} data-selection-key={selectionKey} style={{ width: '100%', minWidth: 0 }}>
        <InspectablePlot
            key={profile.signature}
            figureLabel="Per-residue pLDDT profile"
            data={profile.data}
            layout={layout}
            onClick={event => {
                const ref = event.points[0]?.customdata as unknown as AtomRef | undefined;
                if (ref?.documentId) onInspect?.(ref);
            }}
            config={DEFAULT_PLOT_CONFIG}
            useResizeHandler
            style={{ width: '100%', height: plotHeight }}
        />
    </div>;
}
