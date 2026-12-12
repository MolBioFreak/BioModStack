import type React from 'react';
import type {
    OntRunLive,
    OntRunLiveActivity,
    OntRunLiveCumulative,
    OntRunLiveReadLengths,
} from '../../lib/api';
import {
    ACTIVITY,
    CUMULATIVE,
    H,
    PAD,
    W,
    bases,
    count,
    percent,
    plotH,
    plotW,
    runTime,
} from './ontRunLiveHelpers';

export function Chart({ title, note, label, legend, children }: {
    title: string; note?: string; label: string;
    legend?: ReadonlyArray<{ label: string; color: string }>; children: React.ReactNode;
}) {
    return (
        <figure className="rounded-lg border border-[var(--border-primary)] bg-[var(--bg-secondary)] p-3">
            <figcaption className="flex flex-wrap items-baseline justify-between gap-2">
                <span className="font-semibold text-[var(--text-primary)]">{title}</span>
                {note ? <span>{note}</span> : null}
            </figcaption>
            <svg role="img" aria-label={label} viewBox={`0 0 ${W} ${H}`} className="mt-1 w-full">{children}</svg>
            {legend ? (
                <div className="mt-1 flex flex-wrap gap-x-3 gap-y-1">
                    {legend.map((item) => (
                        <span key={item.label} className="flex items-center gap-1">
                            <span className="inline-block h-2 w-2 rounded-sm" style={{ background: item.color }} />{item.label}
                        </span>
                    ))}
                </div>
            ) : null}
        </figure>
    );
}

export function Axes({ yTop, yBottom = '0', yLabel, xStart, xEnd }: {
    yTop: string; yBottom?: string; yLabel: string; xStart: string; xEnd: string;
}) {
    const text = { fill: 'var(--chart-axis, currentColor)', fontSize: 10 };
    return (
        <g>
            <line x1={PAD.left} y1={PAD.top} x2={PAD.left} y2={PAD.top + plotH} stroke="var(--chart-grid, currentColor)" />
            <line x1={PAD.left} y1={PAD.top + plotH} x2={W - PAD.right} y2={PAD.top + plotH} stroke="var(--chart-grid, currentColor)" />
            <text x={PAD.left - 4} y={PAD.top + 8} textAnchor="end" {...text}>{yTop}</text>
            <text x={PAD.left - 4} y={PAD.top + plotH} textAnchor="end" {...text}>{yBottom}</text>
            <text x={4} y={PAD.top + plotH / 2} {...text}>{yLabel}</text>
            <text x={PAD.left} y={H - 6} {...text}>{xStart}</text>
            <text x={W - PAD.right} y={H - 6} textAnchor="end" {...text}>{xEnd}</text>
        </g>
    );
}

export function PoreActivity({ rows }: { rows: OntRunLiveActivity[] }) {
    const width = plotW / rows.length;
    return (
        <Chart title="Pore activity" label="Pore activity over time" legend={ACTIVITY}
            note={`${percent(rows[rows.length - 1].sequencing)} sequencing now`}>
            <Axes yTop="100%" yLabel="" xStart={runTime(rows[0].start_seconds)} xEnd={runTime(rows[rows.length - 1].start_seconds)} />
            {rows.map((row, index) => {
                let top = PAD.top + plotH;
                return ACTIVITY.map((state) => {
                    const height = Math.max(0, row[state.key]) * plotH;
                    top -= height;
                    return <rect key={`${row.start_seconds}-${state.key}`} data-state={state.key} x={PAD.left + index * width} y={top}
                        width={Math.max(0.5, width - 0.5)} height={height} fill={state.color} />;
                });
            })}
        </Chart>
    );
}

export function CumulativeOutput({ points }: { points: OntRunLiveCumulative[] }) {
    const top = Math.max(1, ...points.flatMap((point) => CUMULATIVE.map((series) => point[series.key])));
    const last = points[points.length - 1].seconds || 1;
    const path = (key: typeof CUMULATIVE[number]['key']) => points.map((point, index) =>
        `${index ? 'L' : 'M'}${(PAD.left + (point.seconds / last) * plotW).toFixed(1)},${(PAD.top + plotH - (point[key] / top) * plotH).toFixed(1)}`).join(' ');
    return (
        <Chart title="Cumulative output" label="Cumulative output over time" legend={CUMULATIVE} note={`${count(points[points.length - 1].read_count)} reads`}>
            <Axes yTop={bases(top)} yLabel="" xStart="0m" xEnd={runTime(last)} />
            {CUMULATIVE.map((series) => <path key={series.key} data-series={series.key} d={path(series.key)} fill="none" stroke={series.color} strokeWidth={1.8} />)}
        </Chart>
    );
}

export function ReadLengths({ lengths }: { lengths: OntRunLiveReadLengths }) {
    const buckets = lengths.buckets;
    const top = Math.max(1, ...buckets.map((bucket) => bucket.value));
    const width = plotW / buckets.length;
    const split = buckets.some((bucket) => (bucket.rejected ?? 0) > 0);
    return (
        <Chart title="Read length" label="Read length histogram" note={`Estimated N50 ${bases(Math.round(lengths.n50))}`}
            legend={split ? [{ label: 'Kept', color: '#7ed321' }, { label: 'Ejected by adaptive sampling', color: '#c026d3' }] : undefined}>
            <Axes yTop={bases(top)} yLabel="" xStart={bases(buckets[0].start)} xEnd={bases(buckets[buckets.length - 1].end)} />
            {buckets.map((bucket, index) => {
                const rejected = Math.min(bucket.rejected ?? 0, bucket.value);
                const keptHeight = ((bucket.value - rejected) / top) * plotH;
                const rejectedHeight = (rejected / top) * plotH;
                const x = PAD.left + index * width;
                return (
                    <g key={bucket.start}>
                        <rect data-kind="kept" x={x} y={PAD.top + plotH - keptHeight} width={Math.max(0.5, width - 0.5)} height={keptHeight} fill="#7ed321" />
                        {rejected ? <rect data-kind="rejected" x={x} y={PAD.top + plotH - keptHeight - rejectedHeight} width={Math.max(0.5, width - 0.5)} height={rejectedHeight} fill="#c026d3" /> : null}
                    </g>
                );
            })}
        </Chart>
    );
}

export function BarcodeReads({ barcodes }: { barcodes: NonNullable<OntRunLive['barcodes']> }) {
    const top = Math.max(1, ...barcodes.map((item) => item.basecalled_pass_read_count + item.basecalled_fail_read_count));
    const width = plotW / barcodes.length;
    return (
        <Chart title="Barcode read counts" label="Reads per barcode chart"
            legend={[{ label: 'Passed', color: '#7ed321' }, { label: 'Failed', color: '#f87171' }, { label: 'Unclassified', color: '#6b7280' }]}>
            <Axes yTop={count(top)} yLabel="" xStart={barcodes[0].barcode.replace('barcode', '')} xEnd={barcodes[barcodes.length - 1].barcode.replace('barcode', '')} />
            {barcodes.map((item, index) => {
                const passed = (item.basecalled_pass_read_count / top) * plotH;
                const failed = (item.basecalled_fail_read_count / top) * plotH;
                const x = PAD.left + index * width;
                return (
                    <g key={item.barcode}>
                        <title>{`${item.alias ?? item.barcode}: ${count(item.basecalled_pass_read_count)} passed, ${count(item.basecalled_fail_read_count)} failed`}</title>
                        <rect data-barcode={item.barcode} x={x} y={PAD.top + plotH - passed} width={Math.max(0.5, width - 1.5)} height={passed}
                            fill={item.barcode === 'unclassified' ? '#6b7280' : '#7ed321'} />
                        <rect x={x} y={PAD.top + plotH - passed - failed} width={Math.max(0.5, width - 1.5)} height={failed} fill="#f87171" />
                    </g>
                );
            })}
        </Chart>
    );
}
