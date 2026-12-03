import { useMemo, useState } from 'react';
import type { CmBioEmu2MdsSummary, CmBioEmu2PropagationCoordinates } from './conformationalMappingApi';
import {
    formatPropagationTimeNs,
    isBioEmu2PropagationCoordinate,
    type CmCandidate,
} from './conformationalMappingSemantics';
import {
    formatCandidateHumanLabel,
    formatRolloutLaneHumanLabel,
    hasMultipleX0Sources,
    resolveRolloutPointCandidateId,
    type BioEmu2RolloutRmsdPayload,
} from './bioemu2VisualHelpers';

const CLUSTER_COLORS = [
    '#38bdf8', // sky-400
    '#34d399', // emerald-400
    '#c084fc', // purple-400
    '#fbbf24', // amber-400
    '#fb7185', // rose-400
    '#2dd4bf', // teal-400
    '#60a5fa', // blue-400
    '#f472b6', // pink-400
];

const UNCLUSTERED_COLOR = '#94a3b8'; // slate-400
const SELECTED_HALO_COLOR = '#fb923c'; // orange-400

export function clusterColorForId(clusterId: number | string | null | undefined, clusterKeys: string[]): string {
    if (clusterId == null) return UNCLUSTERED_COLOR;
    const key = String(clusterId);
    if (key === '-1') return UNCLUSTERED_COLOR;
    const idx = clusterKeys.indexOf(key);
    if (idx >= 0) return CLUSTER_COLORS[idx % CLUSTER_COLORS.length];
    const num = Number(key);
    if (Number.isInteger(num) && num >= 0) {
        return CLUSTER_COLORS[(num > 0 ? num - 1 : 0) % CLUSTER_COLORS.length];
    }
    return CLUSTER_COLORS[0];
}

function buildTicks(min: number, max: number, count = 5): number[] {
    if (!Number.isFinite(min) || !Number.isFinite(max)) return [0];
    if (Math.abs(max - min) < 1e-12) return [min];
    const ticks: number[] = [];
    for (let i = 0; i < count; i += 1) {
        ticks.push(min + ((max - min) * i) / (count - 1));
    }
    return ticks;
}

function formatTick(value: number): string {
    if (Math.abs(value) < 1e-9) return '0';
    const abs = Math.abs(value);
    if (abs >= 100) return value.toFixed(0);
    if (abs >= 10) return Number(value.toFixed(1)).toString();
    return Number(value.toFixed(2)).toString();
}

function paddedExtent(values: number[], options?: { floorZero?: boolean }): [number, number] {
    if (!values.length) return [0, 1];
    let min = Math.min(...values);
    let max = Math.max(...values);
    if (options?.floorZero) {
        min = 0;
        max = Math.max(max, 0.25);
        const pad = max * 0.14;
        return [0, max + pad];
    }
    const span = max - min;
    if (span < 1e-6) {
        const pad = Math.max(Math.abs(min) * 0.2, 0.5);
        return [min - pad, max + pad];
    }
    const pad = span * 0.14;
    return [min - pad, max + pad];
}

function spreadOverlappingPixels<T extends { rawPx: number; rawPy: number }>(
    items: T[],
    radiusPx = 7,
): Array<T & { px: number; py: number; overlapCount: number }> {
    const clusters: number[][] = [];
    const assigned = new Set<number>();
    for (let i = 0; i < items.length; i += 1) {
        if (assigned.has(i)) continue;
        const group = [i];
        assigned.add(i);
        for (let j = i + 1; j < items.length; j += 1) {
            if (assigned.has(j)) continue;
            const dx = items[i].rawPx - items[j].rawPx;
            const dy = items[i].rawPy - items[j].rawPy;
            if (Math.hypot(dx, dy) <= 3.5) {
                group.push(j);
                assigned.add(j);
            }
        }
        clusters.push(group);
    }
    const out = items.map((item) => ({ ...item, px: item.rawPx, py: item.rawPy, overlapCount: 1 }));
    for (const group of clusters) {
        if (group.length <= 1) continue;
        const stepAngle = (Math.PI * 2) / group.length;
        group.forEach((idx, pos) => {
            const angle = -Math.PI / 2 + pos * stepAngle;
            out[idx].px = out[idx].rawPx + Math.cos(angle) * radiusPx;
            out[idx].py = out[idx].rawPy + Math.sin(angle) * radiusPx;
            out[idx].overlapCount = group.length;
        });
    }
    return out;
}

export interface BioEmu2MdsScatterPlotProps {
    mds: CmBioEmu2MdsSummary;
    candidates: CmCandidate[];
    selectedCandidateId: string;
    onSelectCandidate: (candidateId: string) => void;
    medoidCandidateIds: string[];
    isRollout?: boolean;
    onJumpToViewer?: () => void;
}

export function BioEmu2MdsScatterPlot({
    mds,
    candidates,
    selectedCandidateId,
    onSelectCandidate,
    medoidCandidateIds,
    isRollout = false,
    onJumpToViewer,
}: BioEmu2MdsScatterPlotProps) {
    const [hoveredId, setHoveredId] = useState<string | null>(null);
    const width = 680;
    const height = 330;
    const pad = { top: 20, right: 24, bottom: 44, left: 56 };
    const plotW = width - pad.left - pad.right;
    const plotH = height - pad.top - pad.bottom;

    const multiX0 = useMemo(() => hasMultipleX0Sources(candidates), [candidates]);
    const candidateById = useMemo(
        () => new Map(candidates.map((c) => [c.candidate_id, c])),
        [candidates],
    );
    const medoidSet = useMemo(() => new Set(medoidCandidateIds), [medoidCandidateIds]);

    const clusterKeys = useMemo(() => {
        const seen = new Set<string>();
        mds.coordinates.forEach((pt) => {
            if (pt.cluster_id != null && String(pt.cluster_id) !== '-1') {
                seen.add(String(pt.cluster_id));
            }
        });
        return Array.from(seen).sort((a, b) => {
            const na = Number(a);
            const nb = Number(b);
            if (Number.isFinite(na) && Number.isFinite(nb)) return na - nb;
            return a.localeCompare(b);
        });
    }, [mds.coordinates]);

    const { xExtent, yExtent, plottedPoints, trajectoryPolylines, overlapCenters } = useMemo(() => {
        const xs = mds.coordinates.map((pt) => pt.x);
        const ys = mds.coordinates.map((pt) => pt.y);
        const xExt = paddedExtent(xs);
        const yExt = paddedExtent(ys);
        const toPx = (x: number) => pad.left + ((x - xExt[0]) / (xExt[1] - xExt[0])) * plotW;
        const toPy = (y: number) => pad.top + plotH - ((y - yExt[0]) / (yExt[1] - yExt[0])) * plotH;

        const base = mds.coordinates.map((pt) => {
            const candidate = candidateById.get(pt.candidate_id) ?? null;
            const label = candidate
                ? formatCandidateHumanLabel(candidate, { multiX0 })
                : pt.candidate_id;
            return {
                ...pt,
                candidate,
                label,
                isMedoid: medoidSet.has(pt.candidate_id),
                isSelected: pt.candidate_id === selectedCandidateId,
                isRejected: candidate?.physicality?.status === 'rejected',
                color: clusterColorForId(pt.cluster_id, clusterKeys),
                rawPx: toPx(pt.x),
                rawPy: toPy(pt.y),
            };
        });
        const spread = spreadOverlappingPixels(base, 7.5);

        // Record unique overlap centers for subtle dashed rings
        const centersMap = new Map<string, { x: number; y: number; count: number }>();
        spread.forEach((pt) => {
            if (pt.overlapCount > 1) {
                const key = `${Math.round(pt.rawPx)}:${Math.round(pt.rawPy)}`;
                if (!centersMap.has(key)) {
                    centersMap.set(key, { x: pt.rawPx, y: pt.rawPy, count: pt.overlapCount });
                }
            }
        });

        // Optional sequential rollout trajectories connecting step 0 -> step 1 -> ...
        const polylines: Array<{ key: string; points: string; color: string }> = [];
        if (isRollout) {
            const lanes = new Map<string, Array<{ step: number; x: number; y: number }>>();
            base.forEach((pt) => {
                if (!pt.candidate || !isBioEmu2PropagationCoordinate(pt.candidate.backend_coordinates)) return;
                const coord = pt.candidate.backend_coordinates as CmBioEmu2PropagationCoordinates;
                const laneKey = `${coord.x0_index}:${coord.ordered_seed}:${coord.sample_index}`;
                const arr = lanes.get(laneKey) ?? [];
                arr.push({ step: coord.step_index, x: pt.rawPx, y: pt.rawPy });
                lanes.set(laneKey, arr);
            });
            Array.from(lanes.entries()).forEach(([laneKey, pts], laneIdx) => {
                if (pts.length < 2) return;
                pts.sort((a, b) => a.step - b.step);
                polylines.push({
                    key: laneKey,
                    points: pts.map((p) => `${p.x.toFixed(1)},${p.y.toFixed(1)}`).join(' '),
                    color: CLUSTER_COLORS[laneIdx % CLUSTER_COLORS.length],
                });
            });
        }

        // Keep plottedPoints in stable DOM order so hovering never moves SVG <g> nodes mid-click;
        // selected/hovered rings render in a dedicated non-interactive overlay layer above all points.
        return {
            xExtent: xExt,
            yExtent: yExt,
            plottedPoints: spread,
            trajectoryPolylines: polylines,
            overlapCenters: Array.from(centersMap.values()),
        };
    }, [candidateById, clusterKeys, isRollout, mds.coordinates, medoidSet, multiX0, pad.left, pad.top, plotH, plotW, selectedCandidateId]);

    const xTicks = useMemo(() => buildTicks(xExtent[0], xExtent[1], 5), [xExtent]);
    const yTicks = useMemo(() => buildTicks(yExtent[0], yExtent[1], 5), [yExtent]);
    const toPx = (x: number) => pad.left + ((x - xExtent[0]) / (xExtent[1] - xExtent[0])) * plotW;
    const toPy = (y: number) => pad.top + plotH - ((y - yExtent[0]) / (yExtent[1] - yExtent[0])) * plotH;

    const activePoint = plottedPoints.find((pt) => pt.candidate_id === hoveredId)
        ?? plottedPoints.find((pt) => pt.isSelected)
        ?? plottedPoints[0]
        ?? null;

    if (plottedPoints.length === 0) return null;

    return (
        <div
            className="rounded-xl border border-slate-800 bg-slate-950/60 p-3"
            data-cm-bioemu2-mds-plot="true"
        >
            <div className="flex flex-wrap items-center justify-between gap-2 text-xs">
                <div>
                    <div className="font-medium text-slate-200">
                        2D CA-RMSD MDS cluster map
                    </div>
                    <div className="text-[11px] text-slate-400">
                        Click any conformer point to load it in Mol*. Diamonds mark cluster medoids.
                    </div>
                </div>
                <div className="flex flex-wrap items-center gap-2">
                    {clusterKeys.map((key) => {
                        const count = mds.coordinates.filter((pt) => String(pt.cluster_id) === key).length;
                        return (
                            <span
                                key={key}
                                className="inline-flex items-center gap-1.5 rounded border border-slate-800 bg-slate-900/80 px-2 py-0.5 text-[11px] text-slate-200"
                            >
                                <span
                                    className="inline-block h-2.5 w-2.5 rounded-full"
                                    style={{ backgroundColor: clusterColorForId(key, clusterKeys) }}
                                />
                                Cluster {key} ({count})
                            </span>
                        );
                    })}
                    {onJumpToViewer && (
                        <button
                            type="button"
                            onClick={onJumpToViewer}
                            className="rounded border border-slate-700 bg-slate-900 px-2 py-0.5 text-[11px] text-slate-200 hover:border-orange-400 hover:text-white"
                        >
                            View in 3D ↑
                        </button>
                    )}
                </div>
            </div>

            <div className="mt-2 w-full overflow-x-auto">
                <svg
                    viewBox={`0 0 ${width} ${height}`}
                    className="h-auto max-h-[340px] w-full min-w-[460px] select-none"
                    role="img"
                    aria-label="Interactive 2D CA-RMSD MDS scatter plot of BioEmu2 conformers colored by cluster"
                >
                    <rect
                        x={pad.left}
                        y={pad.top}
                        width={plotW}
                        height={plotH}
                        rx={6}
                        fill="rgba(15, 23, 42, 0.72)"
                        stroke="rgba(51, 65, 85, 0.8)"
                        strokeWidth={1}
                    />

                    {xTicks.map((tick, idx) => {
                        const x = toPx(tick);
                        return (
                            <g key={`x-${idx}`}>
                                <line
                                    x1={x}
                                    y1={pad.top}
                                    x2={x}
                                    y2={pad.top + plotH}
                                    stroke="rgba(51, 65, 85, 0.45)"
                                    strokeDasharray="3 3"
                                />
                                <text
                                    x={x}
                                    y={pad.top + plotH + 16}
                                    textAnchor="middle"
                                    fill="#94a3b8"
                                    fontSize={10}
                                    fontFamily="ui-monospace, SFMono-Regular, Menlo, monospace"
                                >
                                    {formatTick(tick)}
                                </text>
                            </g>
                        );
                    })}

                    {yTicks.map((tick, idx) => {
                        const y = toPy(tick);
                        return (
                            <g key={`y-${idx}`}>
                                <line
                                    x1={pad.left}
                                    y1={y}
                                    x2={pad.left + plotW}
                                    y2={y}
                                    stroke="rgba(51, 65, 85, 0.45)"
                                    strokeDasharray="3 3"
                                />
                                <text
                                    x={pad.left - 8}
                                    y={y + 3.5}
                                    textAnchor="end"
                                    fill="#94a3b8"
                                    fontSize={10}
                                    fontFamily="ui-monospace, SFMono-Regular, Menlo, monospace"
                                >
                                    {formatTick(tick)}
                                </text>
                            </g>
                        );
                    })}

                    {xExtent[0] < 0 && xExtent[1] > 0 && (
                        <line
                            x1={toPx(0)}
                            y1={pad.top}
                            x2={toPx(0)}
                            y2={pad.top + plotH}
                            stroke="rgba(148, 163, 184, 0.35)"
                            strokeWidth={1}
                        />
                    )}
                    {yExtent[0] < 0 && yExtent[1] > 0 && (
                        <line
                            x1={pad.left}
                            y1={toPy(0)}
                            x2={pad.left + plotW}
                            y2={toPy(0)}
                            stroke="rgba(148, 163, 184, 0.35)"
                            strokeWidth={1}
                        />
                    )}

                    {trajectoryPolylines.map((line) => (
                        <polyline
                            key={line.key}
                            points={line.points}
                            fill="none"
                            stroke={line.color}
                            strokeWidth={1.5}
                            strokeOpacity={0.42}
                            strokeDasharray="4 3"
                        />
                    ))}

                    {overlapCenters.map((center, idx) => (
                        <circle
                            key={`ov-${idx}`}
                            cx={center.x}
                            cy={center.y}
                            r={12}
                            fill="none"
                            stroke="rgba(148, 163, 184, 0.35)"
                            strokeDasharray="2 2"
                        />
                    ))}

                    {plottedPoints.map((pt) => {
                        const isHovered = pt.candidate_id === hoveredId;
                        const canSelect = Boolean(pt.candidate);
                        const radius = pt.isSelected ? 7.5 : isHovered ? 7 : 6;
                        return (
                            <g
                                key={pt.candidate_id}
                                data-cm-mds-plot-point={pt.candidate_id}
                                data-selected={pt.isSelected ? 'true' : 'false'}
                                data-cluster-id={pt.cluster_id != null ? String(pt.cluster_id) : undefined}
                                role={canSelect ? 'button' : undefined}
                                tabIndex={canSelect ? 0 : undefined}
                                aria-label={`${pt.label}${pt.cluster_id != null ? `, Cluster ${String(pt.cluster_id)}` : ''}${pt.isMedoid ? ', Medoid' : ''}, MDS1 ${pt.x.toFixed(3)}, MDS2 ${pt.y.toFixed(3)}${pt.isSelected ? ', loaded in Mol*' : ''}`}
                                className={canSelect ? 'cursor-pointer focus:outline-none' : undefined}
                                onClick={() => {
                                    if (canSelect) onSelectCandidate(pt.candidate_id);
                                }}
                                onKeyDown={(event) => {
                                    if (canSelect && (event.key === 'Enter' || event.key === ' ')) {
                                        event.preventDefault();
                                        onSelectCandidate(pt.candidate_id);
                                    }
                                }}
                                onMouseEnter={() => setHoveredId(pt.candidate_id)}
                                onMouseLeave={() => setHoveredId((cur) => (cur === pt.candidate_id ? null : cur))}
                                onFocus={() => setHoveredId(pt.candidate_id)}
                                onBlur={() => setHoveredId((cur) => (cur === pt.candidate_id ? null : cur))}
                            >
                                <title>
                                    {`${pt.label}${pt.cluster_id != null ? ` · Cluster ${String(pt.cluster_id)}` : ''}${pt.isMedoid ? ' · Medoid' : ''} · MDS1 ${pt.x.toFixed(3)}, MDS2 ${pt.y.toFixed(3)}`}
                                </title>
                                {pt.isMedoid ? (
                                    <polygon
                                        points={`${pt.px},${pt.py - radius - 1.5} ${pt.px + radius + 1.5},${pt.py} ${pt.px},${pt.py + radius + 1.5} ${pt.px - radius - 1.5},${pt.py}`}
                                        fill={pt.color}
                                        stroke={pt.isRejected ? '#fbbf24' : '#0f172a'}
                                        strokeWidth={1.6}
                                    />
                                ) : (
                                    <circle
                                        cx={pt.px}
                                        cy={pt.py}
                                        r={radius}
                                        fill={pt.color}
                                        stroke={pt.isRejected ? '#fbbf24' : '#0f172a'}
                                        strokeWidth={pt.isRejected ? 2 : 1.5}
                                        strokeDasharray={pt.isRejected ? '2 1.5' : undefined}
                                    />
                                )}
                                <circle cx={pt.px} cy={pt.py} r={14} fill="transparent" />
                            </g>
                        );
                    })}

                    <g pointerEvents="none">
                        {plottedPoints.map((pt) => {
                            const isHovered = pt.candidate_id === hoveredId;
                            if (!pt.isSelected && !isHovered) return null;
                            const radius = pt.isSelected ? 7.5 : 7;
                            return (
                                <circle
                                    key={`ring:${pt.candidate_id}`}
                                    cx={pt.px}
                                    cy={pt.py}
                                    r={radius + 4.5}
                                    fill="none"
                                    stroke={pt.isSelected ? SELECTED_HALO_COLOR : '#e2e8f0'}
                                    strokeWidth={pt.isSelected ? 2.2 : 1.4}
                                />
                            );
                        })}
                    </g>

                    <text
                        x={pad.left + plotW / 2}
                        y={height - 8}
                        textAnchor="middle"
                        fill="#cbd5e1"
                        fontSize={11}
                    >
                        MDS1 (CA-RMSD, Å)
                    </text>
                    <text
                        x={16}
                        y={pad.top + plotH / 2}
                        textAnchor="middle"
                        fill="#cbd5e1"
                        fontSize={11}
                        transform={`rotate(-90 16 ${pad.top + plotH / 2})`}
                    >
                        MDS2 (CA-RMSD, Å)
                    </text>
                </svg>
            </div>

            {activePoint && (
                <div
                    className="mt-2 flex flex-wrap items-center justify-between gap-2 rounded-lg border border-slate-800/90 bg-slate-900/80 px-3 py-1.5 text-[11px]"
                    data-cm-mds-plot-readout="true"
                >
                    <div className="flex flex-wrap items-center gap-2">
                        <span
                            className="inline-block h-2.5 w-2.5 rounded-full"
                            style={{ backgroundColor: activePoint.color }}
                        />
                        <span className="font-medium text-white">{activePoint.label}</span>
                        {activePoint.cluster_id != null && (
                            <span className="rounded border border-slate-700 bg-slate-950/70 px-1.5 py-0.5 text-[10px] text-sky-200">
                                Cluster {String(activePoint.cluster_id)}
                            </span>
                        )}
                        {activePoint.isMedoid && (
                            <span className="rounded border border-emerald-500/40 bg-emerald-500/15 px-1.5 py-0.5 text-[10px] text-emerald-200">
                                Medoid
                            </span>
                        )}
                        {activePoint.isSelected && (
                            <span className="rounded border border-orange-400/40 bg-orange-500/15 px-1.5 py-0.5 text-[10px] text-orange-200">
                                Loaded in Mol*
                            </span>
                        )}
                    </div>
                    <div className="font-mono text-slate-300">
                        MDS1 {activePoint.x.toFixed(3)} · MDS2 {activePoint.y.toFixed(3)}
                    </div>
                </div>
            )}
        </div>
    );
}

export interface BioEmu2RolloutRmsdPlotProps {
    rolloutRmsd: BioEmu2RolloutRmsdPayload;
    candidates: CmCandidate[];
    selectedCandidateId: string;
    onSelectCandidate: (candidateId: string) => void;
    onJumpToViewer?: () => void;
}

export function BioEmu2RolloutRmsdPlot({
    rolloutRmsd,
    candidates,
    selectedCandidateId,
    onSelectCandidate,
    onJumpToViewer,
}: BioEmu2RolloutRmsdPlotProps) {
    const [hoveredKey, setHoveredKey] = useState<string | null>(null);
    const width = 680;
    const height = 270;
    const pad = { top: 18, right: 24, bottom: 42, left: 56 };
    const plotW = width - pad.left - pad.right;
    const plotH = height - pad.top - pad.bottom;

    const multiX0 = useMemo(() => hasMultipleX0Sources(candidates), [candidates]);
    const candidateById = useMemo(
        () => new Map(candidates.map((c) => [c.candidate_id, c])),
        [candidates],
    );

    const { xExtent, yExtent, xTicks, lanes, plottedPoints } = useMemo(() => {
        const allTimes: number[] = [];
        const allRmsd: number[] = [];
        rolloutRmsd.rollouts.forEach((r) => {
            r.time_ns.forEach((t) => allTimes.push(t));
            r.rmsd_to_x0_angstrom.forEach((v) => allRmsd.push(v));
        });
        const minTime = allTimes.length ? Math.min(...allTimes) : 0;
        const maxTime = allTimes.length ? Math.max(...allTimes) : 1;
        const xPad = maxTime > minTime ? (maxTime - minTime) * 0.06 : 1;
        const xExt: [number, number] = [Math.max(0, minTime - xPad * 0.5), maxTime + xPad];
        const yExt = paddedExtent(allRmsd, { floorZero: true });

        const uniqueTimes = Array.from(new Set(allTimes)).sort((a, b) => a - b);
        const xTickValues = uniqueTimes.length > 0 && uniqueTimes.length <= 10
            ? uniqueTimes
            : buildTicks(minTime, maxTime, 5);

        const innerPadX = 14;
        const innerPadY = 10;
        const toPx = (x: number) => pad.left + innerPadX + ((x - xExt[0]) / Math.max(xExt[1] - xExt[0], 1e-6)) * Math.max(plotW - innerPadX * 2, 1);
        const toPy = (y: number) => pad.top + plotH - innerPadY - ((y - yExt[0]) / Math.max(yExt[1] - yExt[0], 1e-6)) * Math.max(plotH - innerPadY * 2, 1);

        const laneEntries: Array<{
            rolloutId: string;
            label: string;
            color: string;
            polylinePoints: string;
        }> = [];
        const rawPoints: Array<{
            pointKey: string;
            rolloutId: string;
            laneLabel: string;
            label: string;
            candidateId: string | null;
            stepIndex: number;
            timeNs: number;
            rmsd: number;
            color: string;
            isSelected: boolean;
            isRejected: boolean;
            rawPx: number;
            rawPy: number;
        }> = [];

        rolloutRmsd.rollouts.forEach((rollout, laneIdx) => {
            const color = CLUSTER_COLORS[laneIdx % CLUSTER_COLORS.length];
            const laneLabel = formatRolloutLaneHumanLabel(
                rollout.x0_index,
                rollout.ordered_seed,
                rollout.sample_index,
                'rollout',
                { multiX0 },
            );
            const pts: string[] = [];
            rollout.time_ns.forEach((t, frameIdx) => {
                const rVal = rollout.rmsd_to_x0_angstrom[frameIdx];
                const stepIndex = rollout.step_indices?.[frameIdx] ?? frameIdx;
                const candidateId = resolveRolloutPointCandidateId(rollout, frameIdx, candidates);
                const candidate = candidateId ? candidateById.get(candidateId) ?? null : null;
                const rawPx = toPx(t);
                const rawPy = toPy(rVal);
                pts.push(`${rawPx.toFixed(1)},${rawPy.toFixed(1)}`);
                rawPoints.push({
                    pointKey: `${rollout.rollout_id}:${frameIdx}`,
                    rolloutId: rollout.rollout_id,
                    laneLabel,
                    label: candidate
                        ? formatCandidateHumanLabel(candidate, { multiX0 })
                        : `${laneLabel} · step ${stepIndex} (${formatPropagationTimeNs(t)} ns)`,
                    candidateId,
                    stepIndex,
                    timeNs: t,
                    rmsd: rVal,
                    color,
                    isSelected: Boolean(candidateId && candidateId === selectedCandidateId),
                    isRejected: candidate?.physicality?.status === 'rejected',
                    rawPx,
                    rawPy,
                });
            });
            laneEntries.push({
                rolloutId: rollout.rollout_id,
                label: laneLabel,
                color,
                polylinePoints: pts.join(' '),
            });
        });

        // Keep plottedPoints in stable DOM order so hovering never re-inserts SVG <g> nodes mid-click.
        const spread = spreadOverlappingPixels(rawPoints, 6);

        return {
            xExtent: xExt,
            yExtent: yExt,
            xTicks: xTickValues,
            lanes: laneEntries,
            plottedPoints: spread,
        };
    }, [candidateById, candidates, multiX0, pad.left, pad.top, plotH, plotW, rolloutRmsd.rollouts, selectedCandidateId]);

    const yTicks = useMemo(() => buildTicks(yExtent[0], yExtent[1], 5), [yExtent]);
    const innerPadX = 14;
    const innerPadY = 10;
    const toPx = (x: number) => pad.left + innerPadX + ((x - xExtent[0]) / Math.max(xExtent[1] - xExtent[0], 1e-6)) * Math.max(plotW - innerPadX * 2, 1);
    const toPy = (y: number) => pad.top + plotH - innerPadY - ((y - yExtent[0]) / Math.max(yExtent[1] - yExtent[0], 1e-6)) * Math.max(plotH - innerPadY * 2, 1);

    const selectedPoint = plottedPoints.find((pt) => pt.isSelected) ?? null;
    const activePoint = plottedPoints.find((pt) => pt.pointKey === hoveredKey)
        ?? selectedPoint
        ?? plottedPoints[0]
        ?? null;

    if (plottedPoints.length === 0) return null;

    return (
        <div
            className="mt-3 rounded-xl border border-slate-800 bg-slate-950/60 p-3"
            data-cm-bioemu2-rmsd-plot="true"
        >
            <div className="flex flex-wrap items-center justify-between gap-2 text-xs">
                <div>
                    <div className="font-medium text-slate-200">
                        Rollout {rolloutRmsd.atom_selection}-RMSD to x0 vs time
                    </div>
                    <div className="text-[11px] text-slate-400">
                        Click any rollout frame to load that conformer in Mol*.
                    </div>
                </div>
                <div className="flex flex-wrap items-center gap-2">
                    {lanes.map((lane) => (
                        <span
                            key={lane.rolloutId}
                            title={lane.rolloutId}
                            className="inline-flex items-center gap-1.5 rounded border border-slate-800 bg-slate-900/80 px-2 py-0.5 text-[11px] text-slate-200"
                        >
                            <span
                                className="inline-block h-0.5 w-3 rounded"
                                style={{ backgroundColor: lane.color }}
                            />
                            {lane.label}
                        </span>
                    ))}
                    {onJumpToViewer && (
                        <button
                            type="button"
                            onClick={onJumpToViewer}
                            className="rounded border border-slate-700 bg-slate-900 px-2 py-0.5 text-[11px] text-slate-200 hover:border-orange-400 hover:text-white"
                        >
                            View in 3D ↑
                        </button>
                    )}
                </div>
            </div>

            <div className="mt-2 w-full overflow-x-auto">
                <svg
                    viewBox={`0 0 ${width} ${height}`}
                    className="h-auto max-h-[280px] w-full min-w-[460px] select-none"
                    role="img"
                    aria-label="Interactive BioEmu2 rollout CA-RMSD to x0 versus time plot"
                >
                    <rect
                        x={pad.left}
                        y={pad.top}
                        width={plotW}
                        height={plotH}
                        rx={6}
                        fill="rgba(15, 23, 42, 0.72)"
                        stroke="rgba(51, 65, 85, 0.8)"
                        strokeWidth={1}
                    />

                    {xTicks.map((tick, idx) => {
                        const x = toPx(tick);
                        return (
                            <g key={`rx-${idx}`}>
                                <line
                                    x1={x}
                                    y1={pad.top}
                                    x2={x}
                                    y2={pad.top + plotH}
                                    stroke="rgba(51, 65, 85, 0.45)"
                                    strokeDasharray="3 3"
                                />
                                <text
                                    x={x}
                                    y={pad.top + plotH + 16}
                                    textAnchor="middle"
                                    fill="#94a3b8"
                                    fontSize={10}
                                    fontFamily="ui-monospace, SFMono-Regular, Menlo, monospace"
                                >
                                    {formatPropagationTimeNs(tick)}
                                </text>
                            </g>
                        );
                    })}

                    {yTicks.map((tick, idx) => {
                        const y = toPy(tick);
                        return (
                            <g key={`ry-${idx}`}>
                                <line
                                    x1={pad.left}
                                    y1={y}
                                    x2={pad.left + plotW}
                                    y2={y}
                                    stroke="rgba(51, 65, 85, 0.45)"
                                    strokeDasharray="3 3"
                                />
                                <text
                                    x={pad.left - 8}
                                    y={y + 3.5}
                                    textAnchor="end"
                                    fill="#94a3b8"
                                    fontSize={10}
                                    fontFamily="ui-monospace, SFMono-Regular, Menlo, monospace"
                                >
                                    {formatTick(tick)}
                                </text>
                            </g>
                        );
                    })}

                    {selectedPoint && (
                        <line
                            x1={selectedPoint.rawPx}
                            y1={pad.top}
                            x2={selectedPoint.rawPx}
                            y2={pad.top + plotH}
                            stroke="rgba(251, 146, 60, 0.35)"
                            strokeWidth={1.2}
                            strokeDasharray="4 3"
                        />
                    )}

                    {lanes.map((lane) => (
                        <polyline
                            key={lane.rolloutId}
                            points={lane.polylinePoints}
                            fill="none"
                            stroke={lane.color}
                            strokeWidth={2.2}
                            strokeLinejoin="round"
                            strokeLinecap="round"
                            strokeOpacity={0.9}
                        />
                    ))}

                    {plottedPoints.map((pt) => {
                        const isHovered = pt.pointKey === hoveredKey;
                        const canSelect = Boolean(pt.candidateId);
                        const radius = pt.isSelected ? 6.5 : isHovered ? 6 : 5;
                        return (
                            <g
                                key={pt.pointKey}
                                data-cm-rmsd-plot-point={pt.candidateId ?? undefined}
                                data-rollout-id={pt.rolloutId}
                                data-step-index={pt.stepIndex}
                                data-selected={pt.isSelected ? 'true' : 'false'}
                                role={canSelect ? 'button' : undefined}
                                tabIndex={canSelect ? 0 : undefined}
                                aria-label={`${pt.label}, time ${formatPropagationTimeNs(pt.timeNs)} ${rolloutRmsd.time_units}, RMSD ${pt.rmsd.toFixed(3)} Å${pt.isSelected ? ', loaded in Mol*' : ''}`}
                                className={canSelect ? 'cursor-pointer focus:outline-none' : undefined}
                                onClick={() => {
                                    if (pt.candidateId) onSelectCandidate(pt.candidateId);
                                }}
                                onKeyDown={(event) => {
                                    if (pt.candidateId && (event.key === 'Enter' || event.key === ' ')) {
                                        event.preventDefault();
                                        onSelectCandidate(pt.candidateId);
                                    }
                                }}
                                onMouseEnter={() => setHoveredKey(pt.pointKey)}
                                onMouseLeave={() => setHoveredKey((cur) => (cur === pt.pointKey ? null : cur))}
                                onFocus={() => setHoveredKey(pt.pointKey)}
                                onBlur={() => setHoveredKey((cur) => (cur === pt.pointKey ? null : cur))}
                            >
                                <title>
                                    {`${pt.label} · t=${formatPropagationTimeNs(pt.timeNs)} ${rolloutRmsd.time_units} · ${rolloutRmsd.atom_selection}-RMSD ${pt.rmsd.toFixed(3)} Å`}
                                </title>
                                <circle
                                    cx={pt.px}
                                    cy={pt.py}
                                    r={radius}
                                    fill={pt.color}
                                    stroke={pt.isRejected ? '#fbbf24' : '#0f172a'}
                                    strokeWidth={pt.isRejected ? 2 : 1.5}
                                    strokeDasharray={pt.isRejected ? '2 1.5' : undefined}
                                />
                                <circle cx={pt.px} cy={pt.py} r={14} fill="transparent" />
                            </g>
                        );
                    })}

                    <g pointerEvents="none">
                        {plottedPoints.map((pt) => {
                            const isHovered = pt.pointKey === hoveredKey;
                            if (!pt.isSelected && !isHovered) return null;
                            const radius = pt.isSelected ? 6.5 : 6;
                            return (
                                <circle
                                    key={`ring:${pt.pointKey}`}
                                    cx={pt.px}
                                    cy={pt.py}
                                    r={radius + 4}
                                    fill="none"
                                    stroke={pt.isSelected ? SELECTED_HALO_COLOR : '#e2e8f0'}
                                    strokeWidth={pt.isSelected ? 2.2 : 1.4}
                                />
                            );
                        })}
                    </g>

                    <text
                        x={pad.left + plotW / 2}
                        y={height - 7}
                        textAnchor="middle"
                        fill="#cbd5e1"
                        fontSize={11}
                    >
                        Rollout time ({rolloutRmsd.time_units})
                    </text>
                    <text
                        x={16}
                        y={pad.top + plotH / 2}
                        textAnchor="middle"
                        fill="#cbd5e1"
                        fontSize={11}
                        transform={`rotate(-90 16 ${pad.top + plotH / 2})`}
                    >
                        {rolloutRmsd.atom_selection}-RMSD to x0 (Å)
                    </text>
                </svg>
            </div>

            {activePoint && (
                <div
                    className="mt-2 flex flex-wrap items-center justify-between gap-2 rounded-lg border border-slate-800/90 bg-slate-900/80 px-3 py-1.5 text-[11px]"
                    data-cm-rmsd-plot-readout="true"
                >
                    <div className="flex flex-wrap items-center gap-2">
                        <span
                            className="inline-block h-2.5 w-2.5 rounded-full"
                            style={{ backgroundColor: activePoint.color }}
                        />
                        <span className="font-medium text-white">{activePoint.label}</span>
                        {activePoint.isSelected && (
                            <span className="rounded border border-orange-400/40 bg-orange-500/15 px-1.5 py-0.5 text-[10px] text-orange-200">
                                Loaded in Mol*
                            </span>
                        )}
                    </div>
                    <div className="font-mono text-slate-300">
                        t = {formatPropagationTimeNs(activePoint.timeNs)} {rolloutRmsd.time_units} · {rolloutRmsd.atom_selection}-RMSD {activePoint.rmsd.toFixed(3)} Å
                    </div>
                </div>
            )}
        </div>
    );
}
