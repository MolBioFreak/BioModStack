import { useMemo } from 'react';
import type {
    OntRunLiveBiasVoltagePoint,
    OntRunLiveBoxplotPoint,
    OntRunLiveChannelMap,
    OntRunLiveHistogram,
    OntRunLiveTemperaturePoint,
} from '../../lib/api';
import { Axes, Chart } from './OntRunLivePrimaryCharts';
import {
    CHANNEL_LEGEND,
    PAD,
    classifyChannelColor,
    count,
    plotH,
    plotW,
    runTime,
} from './ontRunLiveHelpers';

export function SimpleHistogram({
    title,
    label,
    histogram,
    color,
    xFormat,
}: {
    title: string;
    label: string;
    histogram: OntRunLiveHistogram;
    color: string;
    xFormat: (val: number) => string;
}) {
    const buckets = histogram.buckets;
    const top = Math.max(1, ...buckets.map((b) => b.value));
    const total = buckets.reduce((sum, b) => sum + b.value, 0);
    const width = plotW / buckets.length;
    const modalNote = typeof histogram.modal_q_score === 'number' && Number.isFinite(histogram.modal_q_score)
        ? `Modal Q${histogram.modal_q_score.toFixed(1)} · `
        : typeof histogram.modal_q_accuracy === 'number' && Number.isFinite(histogram.modal_q_accuracy)
            ? `Modal ${histogram.modal_q_accuracy.toFixed(1)}% · `
            : '';
    return (
        <Chart title={title} label={label} note={`${modalNote}${count(total)} reads`}>
            <Axes
                yTop={count(top)}
                yLabel=""
                xStart={xFormat(buckets[0].start)}
                xEnd={xFormat(buckets[buckets.length - 1].end)}
            />
            {buckets.map((bucket, index) => {
                const height = (bucket.value / top) * plotH;
                const x = PAD.left + index * width;
                return (
                    <g key={`${bucket.start}-${index}`}>
                        <title>{`${xFormat(bucket.start)}–${xFormat(bucket.end)}: ${count(bucket.value)}`}</title>
                        <rect
                            x={x}
                            y={PAD.top + plotH - height}
                            width={Math.max(0.5, width - 1)}
                            height={height}
                            fill={color}
                        />
                    </g>
                );
            })}
        </Chart>
    );
}

export function BoxplotTimeline({
    title,
    label,
    points,
    unit,
    color,
}: {
    title: string;
    label: string;
    points: OntRunLiveBoxplotPoint[];
    unit: string;
    color: string;
}) {
    const minVal = Math.min(...points.map((p) => p.min));
    const maxVal = Math.max(...points.map((p) => p.max));
    const yLow = Math.max(0, Math.floor(minVal * 0.9));
    const yHigh = Math.max(yLow + 1, Math.ceil(maxVal * 1.05));
    const span = yHigh - yLow;
    const toY = (v: number) => PAD.top + plotH - ((v - yLow) / span) * plotH;
    const slotW = plotW / Math.max(1, points.length);
    const boxW = Math.min(14, Math.max(3, slotW * 0.6));
    const latest = points[points.length - 1];
    return (
        <Chart
            title={title}
            label={label}
            note={`Latest median ${latest.median.toFixed(1)}${unit}`}
            legend={[{ label: 'IQR (Q25–Q75)', color }, { label: 'Median', color: '#ffffff' }]}
        >
            <Axes
                yTop={`${yHigh}${unit}`}
                yBottom={`${yLow}${unit}`}
                yLabel=""
                xStart={runTime(points[0].seconds)}
                xEnd={runTime(latest.seconds)}
            />
            {points.map((pt, index) => {
                const cx = PAD.left + index * slotW + slotW / 2;
                const yMin = toY(pt.min);
                const yMax = toY(pt.max);
                const y25 = toY(pt.q25);
                const y75 = toY(pt.q75);
                const yMed = toY(pt.median);
                return (
                    <g key={`${pt.seconds}-${index}`}>
                        <title>{`${runTime(pt.seconds)} — min ${pt.min.toFixed(1)}, Q25 ${pt.q25.toFixed(1)}, med ${pt.median.toFixed(1)}, Q75 ${pt.q75.toFixed(1)}, max ${pt.max.toFixed(1)} ${unit}`}</title>
                        <line x1={cx} y1={yMax} x2={cx} y2={yMin} stroke={color} strokeWidth={1.2} opacity={0.75} />
                        <rect
                            x={cx - boxW / 2}
                            y={Math.min(y75, y25)}
                            width={boxW}
                            height={Math.max(1.5, Math.abs(y25 - y75))}
                            fill={color}
                            opacity={0.85}
                            rx={1}
                        />
                        <line x1={cx - boxW / 2} y1={yMed} x2={cx + boxW / 2} y2={yMed} stroke="#ffffff" strokeWidth={1.5} />
                    </g>
                );
            })}
        </Chart>
    );
}

export function TemperatureTimeline({ points }: { points: OntRunLiveTemperaturePoint[] }) {
    const vals = points.flatMap((p) => (p.target != null ? [p.current, p.target] : [p.current]));
    const yLow = Math.floor(Math.min(...vals) - 2);
    const yHigh = Math.ceil(Math.max(...vals) + 2);
    const span = Math.max(1, yHigh - yLow);
    const minSec = points[0].seconds;
    const maxSec = Math.max(minSec + 1, points[points.length - 1].seconds);
    const toX = (s: number) => PAD.left + ((s - minSec) / (maxSec - minSec)) * plotW;
    const toY = (v: number) => PAD.top + plotH - ((v - yLow) / span) * plotH;
    const currentPath = points.map((p, i) => `${i ? 'L' : 'M'}${toX(p.seconds).toFixed(1)},${toY(p.current).toFixed(1)}`).join(' ');
    const targetPts = points.filter((p) => p.target != null);
    const targetPath = targetPts.map((p, i) => `${i ? 'L' : 'M'}${toX(p.seconds).toFixed(1)},${toY(p.target as number).toFixed(1)}`).join(' ');
    const latest = points[points.length - 1];
    return (
        <Chart
            title="Temperature"
            label="Flow cell temperature over time"
            note={`${latest.current.toFixed(1)} °C${latest.target != null ? ` (target ${latest.target.toFixed(1)} °C)` : ''}`}
            legend={[{ label: 'Current °C', color: '#f59e0b' }, ...(targetPts.length ? [{ label: 'Target °C', color: '#94a3b8' }] : [])]}
        >
            <Axes yTop={`${yHigh}°C`} yBottom={`${yLow}°C`} yLabel="" xStart={runTime(minSec)} xEnd={runTime(maxSec)} />
            {targetPath ? <path d={targetPath} fill="none" stroke="#94a3b8" strokeWidth={1.2} strokeDasharray="4 3" /> : null}
            <path d={currentPath} fill="none" stroke="#f59e0b" strokeWidth={1.8} />
        </Chart>
    );
}

export function BiasVoltageTimeline({ points }: { points: OntRunLiveBiasVoltagePoint[] }) {
    const vals = points.map((p) => p.voltage);
    const yLow = Math.floor(Math.min(...vals) - 10);
    const yHigh = Math.ceil(Math.max(...vals) + 10);
    const span = Math.max(1, yHigh - yLow);
    const minSec = points[0].seconds;
    const maxSec = Math.max(minSec + 1, points[points.length - 1].seconds);
    const toX = (s: number) => PAD.left + ((s - minSec) / (maxSec - minSec)) * plotW;
    const toY = (v: number) => PAD.top + plotH - ((v - yLow) / span) * plotH;
    const path = points.map((p, i) => `${i ? 'L' : 'M'}${toX(p.seconds).toFixed(1)},${toY(p.voltage).toFixed(1)}`).join(' ');
    const latest = points[points.length - 1];
    return (
        <Chart
            title="Bias voltage"
            label="Bias voltage over time"
            note={`${latest.voltage.toFixed(0)} mV`}
            legend={[{ label: 'Voltage (mV)', color: '#38bdf8' }]}
        >
            <Axes yTop={`${yHigh} mV`} yBottom={`${yLow} mV`} yLabel="" xStart={runTime(minSec)} xEnd={runTime(maxSec)} />
            <path d={path} fill="none" stroke="#38bdf8" strokeWidth={1.8} />
        </Chart>
    );
}

export function ChannelPoreMap({ channelMap }: { channelMap: OntRunLiveChannelMap }) {
    const cols = Math.max(1, channelMap.width || Math.max(...channelMap.channels.map((c) => c.x + 1), 1));
    const rows = Math.max(1, channelMap.height || Math.max(...channelMap.channels.map((c) => c.y + 1), 1));
    const counts = useMemo(() => {
        const map: Record<string, number> = {};
        for (const ch of channelMap.channels) {
            const cls = classifyChannelColor(ch.state, ch.group);
            map[cls.key] = (map[cls.key] ?? 0) + 1;
        }
        return map;
    }, [channelMap.channels]);

    const cellSize = cols > 48 ? 8 : 14;
    const svgW = cols * cellSize;
    const svgH = rows * cellSize;

    return (
        <div className="rounded-lg border border-[var(--border-primary)] bg-[var(--bg-secondary)] p-3">
            <div className="flex flex-wrap items-center justify-between gap-2">
                <span className="font-semibold text-[var(--text-primary)]">
                    Channel Pore Map ({channelMap.channels.length} channels)
                </span>
                <div className="flex flex-wrap gap-x-3 gap-y-1 text-[11px]">
                    {CHANNEL_LEGEND.map((item) => (
                        <span key={item.key} className="flex items-center gap-1">
                            <span className="inline-block h-2.5 w-2.5 rounded-sm" style={{ background: item.color }} />
                            <span>{item.label}: {counts[item.key] ?? 0}</span>
                        </span>
                    ))}
                </div>
            </div>
            <div className="mt-2 overflow-x-auto">
                <svg
                    role="img"
                    aria-label="Channel pore map"
                    viewBox={`0 0 ${svgW} ${svgH}`}
                    className="max-h-72 w-full"
                    style={{ minWidth: Math.min(svgW, 420) }}
                >
                    {channelMap.channels.map((ch) => {
                        const cls = classifyChannelColor(ch.state, ch.group);
                        return (
                            <rect
                                key={ch.channel}
                                x={ch.x * cellSize + 0.8}
                                y={ch.y * cellSize + 0.8}
                                width={Math.max(1, cellSize - 1.6)}
                                height={Math.max(1, cellSize - 1.6)}
                                rx={1.5}
                                fill={cls.color}
                            >
                                <title>{`Channel ${ch.channel} (${ch.x}, ${ch.y}): ${ch.state}${ch.group ? ` [${ch.group}]` : ''}`}</title>
                            </rect>
                        );
                    })}
                </svg>
            </div>
        </div>
    );
}
