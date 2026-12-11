import { useMemo } from 'react';

import type { OntRawSignalWaveform } from '../../lib/api';

const DETAILED_PLOT = { width: 720, height: 300, left: 66, right: 12, top: 12, bottom: 30 };

export function computeWaveformMinMax(samples: readonly number[]): { min: number; max: number } | null {
    if (samples.length === 0) return null;
    let min = Infinity;
    let max = -Infinity;
    for (let i = 0; i < samples.length; i += 1) {
        const value = samples[i];
        if (value < min) min = value;
        if (value > max) max = value;
    }
    return Number.isFinite(min) && Number.isFinite(max) ? { min, max } : null;
}

export function buildWaveformPoints(
    samples: readonly number[],
    width: number,
    height: number,
    padLeft = 0,
    padTop = 0,
    padRight = 0,
    padBottom = 0,
    sampleIndices?: readonly number[] | null,
    sampleCount?: number | null,
    precision?: number,
): string {
    if (samples.length === 0) return '';
    const bounds = computeWaveformMinMax(samples);
    if (!bounds) return '';
    const { min, max } = bounds;
    const span = max - min;
    const plotWidth = Math.max(1, width - padLeft - padRight);
    const plotHeight = Math.max(1, height - padTop - padBottom);
    const useIndices = Boolean(sampleIndices && sampleIndices.length === samples.length);
    const maxIndex = useIndices
        ? Math.max(1, (sampleCount ?? sampleIndices![sampleIndices!.length - 1] + 1) - 1)
        : Math.max(1, samples.length - 1);
    const parts = new Array<string>(samples.length);
    for (let i = 0; i < samples.length; i += 1) {
        const xNorm = samples.length > 1 ? (useIndices ? sampleIndices![i] : i) / maxIndex : 0;
        const x = padLeft + xNorm * plotWidth;
        const y = span > 0
            ? padTop + plotHeight - ((samples[i] - min) * plotHeight) / span
            : padTop + plotHeight / 2;
        parts[i] = precision != null ? `${x.toFixed(precision)},${y.toFixed(precision)}` : `${x},${y}`;
    }
    return parts.join(' ');
}

export interface RawWaveformPlotProps {
    waveform: OntRawSignalWaveform & { sample_indices?: number[] | null };
    variant?: 'compact' | 'detailed';
    width?: number;
    height?: number;
    stroke?: string;
    svgClassName?: string;
    preserveAspectRatio?: string;
}

/** Shared raw electrical signal trace renderer using loop min/max (safe for arbitrarily long sample arrays). */
export function RawWaveformPlot({
    waveform,
    variant = 'compact',
    width = 600,
    height = 120,
    stroke = 'var(--accent-primary)',
    svgClassName,
    preserveAspectRatio,
}: RawWaveformPlotProps) {
    const samples = waveform.samples ?? [];
    const sampleIndices = waveform.sample_indices ?? null;
    const sampleCount = waveform.sample_count;

    const detailed = useMemo(() => {
        if (variant !== 'detailed' || samples.length < 2) return null;
        const bounds = computeWaveformMinMax(samples);
        if (!bounds) return null;
        const plotWidth = DETAILED_PLOT.width - DETAILED_PLOT.left - DETAILED_PLOT.right;
        const plotHeight = DETAILED_PLOT.height - DETAILED_PLOT.top - DETAILED_PLOT.bottom;
        const points = buildWaveformPoints(
            samples,
            DETAILED_PLOT.width,
            DETAILED_PLOT.height,
            DETAILED_PLOT.left,
            DETAILED_PLOT.top,
            DETAILED_PLOT.right,
            DETAILED_PLOT.bottom,
            sampleIndices,
            sampleCount,
            1,
        );
        return { low: bounds.min, high: bounds.max, points, plotWidth, plotHeight };
    }, [variant, samples, sampleIndices, sampleCount]);

    const compactPoints = useMemo(() => {
        if (variant !== 'compact' || samples.length === 0) return '';
        return buildWaveformPoints(samples, width, height, 0, 2, 0, 2, sampleIndices, sampleCount);
    }, [variant, samples, width, height, sampleIndices, sampleCount]);

    if (variant === 'detailed') {
        if (!detailed) return null;
        const total = sampleCount ?? samples.length;
        return (
            <svg
                role="img"
                aria-label="Raw electrical signal waveform"
                viewBox={`0 0 ${DETAILED_PLOT.width} ${DETAILED_PLOT.height}`}
                className={svgClassName ?? 'w-full'}
            >
                <rect
                    x={DETAILED_PLOT.left}
                    y={DETAILED_PLOT.top}
                    width={detailed.plotWidth}
                    height={detailed.plotHeight}
                    fill="var(--bg-primary)"
                    stroke="var(--border-primary)"
                />
                {[0.25, 0.5, 0.75].map((share) => (
                    <line
                        key={share}
                        x1={DETAILED_PLOT.left + detailed.plotWidth * share}
                        x2={DETAILED_PLOT.left + detailed.plotWidth * share}
                        y1={DETAILED_PLOT.top}
                        y2={DETAILED_PLOT.top + detailed.plotHeight}
                        stroke="var(--bg-tertiary)"
                    />
                ))}
                <polyline points={detailed.points} fill="none" stroke={stroke} strokeWidth="1" />
                <g fill="var(--text-secondary)" fontSize="14">
                    <text x={DETAILED_PLOT.left - 8} y={DETAILED_PLOT.top + 12} textAnchor="end">{detailed.high.toFixed(0)} pA</text>
                    <text x={DETAILED_PLOT.left - 8} y={DETAILED_PLOT.top + detailed.plotHeight} textAnchor="end">{detailed.low.toFixed(0)} pA</text>
                    <text x={DETAILED_PLOT.left} y={DETAILED_PLOT.height - 8}>0</text>
                    <text x={DETAILED_PLOT.left + detailed.plotWidth / 2} y={DETAILED_PLOT.height - 8} textAnchor="middle">sample</text>
                    <text x={DETAILED_PLOT.left + detailed.plotWidth} y={DETAILED_PLOT.height - 8} textAnchor="end">{total.toLocaleString('en-US')}</text>
                </g>
            </svg>
        );
    }

    if (!compactPoints) return null;
    return (
        <svg
            role="img"
            aria-label="Raw electrical signal waveform"
            viewBox={`0 0 ${width} ${height}`}
            className={svgClassName ?? 'h-24 w-full rounded bg-[var(--bg-primary)]'}
            preserveAspectRatio={preserveAspectRatio}
        >
            <polyline
                points={compactPoints}
                fill="none"
                stroke={stroke}
                strokeWidth="1"
                vectorEffect="non-scaling-stroke"
            />
        </svg>
    );
}
