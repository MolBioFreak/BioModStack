import { useContext, type RefObject } from 'react';
import { Circular, Linear } from 'seqviz';
import type { RestrictionLabelGroup } from '../utils/restrictionLabels';
import { getLinearBreakGeometry, getNickingMarkerGeometry } from './geometry';
import type { NickingMapAnnotation, ProjectionMode, SeqVizChildrenProps } from './types';

export function LinearBreakMarker({ circularProps }: { circularProps: SeqVizChildrenProps['circularProps'] }) {
    const { circular: centralIndex } = useContext(Circular.contextType);
    const { center, radius, size, seq, yDiff } = circularProps;
    if (!seq.length || size.width <= 0 || size.height <= 0) return null;
    const g = getLinearBreakGeometry({ center, radius, size, centralIndex, sequenceLength: seq.length, yDiff });
    return (
        <svg
            data-linear-circular-projection="true"
            data-linear-break-marker="true"
            data-linear-break-central-index={centralIndex}
            className="pointer-events-none absolute top-0 z-20"
            style={{ left: 0 }}
            width={size.width}
            height={size.height}
            viewBox={`0 0 ${size.width} ${size.height}`}
            role="img"
            aria-label={`Linear molecule boundary: ${seq.length.toLocaleString()} to 1. Stored topology remains linear.`}
        >
            <title>Linear projection break: end → 1; display only, stored molecule remains linear</title>
            <path d={`M${g.lineX} ${g.lineY} L${g.x} ${g.y}`} fill="none" stroke="#fcd34d" strokeWidth="2" />
            <path
                d={`M${g.x - g.tangentX * 5} ${g.y - g.tangentY * 5} L${g.x + g.tangentX * 5} ${g.y + g.tangentY * 5}`}
                stroke="var(--bg-secondary, #151e33)"
                strokeWidth="7"
            />
            <circle data-linear-break-boundary="true" cx={g.x} cy={g.y} r="4" fill="#fcd34d" stroke="#451a03" strokeWidth="1.5" />
            <g transform={`translate(${g.labelX}, ${g.labelY})`}>
                <rect
                    x={-g.halfWidth}
                    y={-g.halfHeight}
                    width={g.halfWidth * 2}
                    height={g.halfHeight * 2}
                    rx="5"
                    fill="#451a03"
                    stroke="#fcd34d"
                    strokeWidth="2"
                />
                <text textAnchor="middle" y="-3" fill="#fef3c7" fontSize="10" fontWeight="700">LINEAR BREAK</text>
                <text textAnchor="middle" y="11" fill="#fef3c7" fontSize="10" className="font-mono">{seq.length.toLocaleString()} → 1</text>
            </g>
        </svg>
    );
}

export function LinearProjectionViews({ native, mode }: { native: SeqVizChildrenProps; mode: ProjectionMode }) {
    const { circularProps, linearProps, handleMouseEvent, inputRef, onUnmount } = native;
    const circular = (
        <div
            data-linear-projection-pane="true"
            style={{
                position: 'relative',
                flexShrink: 0,
                margin: 'auto',
                lineHeight: 0,
                width: circularProps.size.width,
                height: circularProps.size.height,
            }}
        >
            <Circular {...circularProps} handleMouseEvent={handleMouseEvent} inputRef={inputRef} onUnmount={onUnmount} />
            <LinearBreakMarker circularProps={circularProps} />
        </div>
    );
    const linear = <Linear {...linearProps} handleMouseEvent={handleMouseEvent} inputRef={inputRef} onUnmount={onUnmount} />;
    return (
        <>
            {mode === 'both_flip' && linear}
            {circular}
            {mode === 'both' && linear}
        </>
    );
}

export function TouchRotationControls({ onRotate }: { onRotate: (direction: 'left' | 'right') => void }) {
    return (
        <div className="pointer-events-none absolute right-3 top-3 z-20 flex items-center gap-2">
            <button
                type="button"
                data-seqviz-touch-control="true"
                onClick={() => onRotate('left')}
                className="pointer-events-auto inline-flex min-h-12 min-w-12 items-center justify-center rounded-full border border-slate-600 bg-slate-900/85 px-3 py-1.5 text-sm font-medium text-slate-100 shadow-lg transition-colors hover:bg-slate-800"
                aria-label="Rotate plasmid left"
                title="Rotate plasmid left"
            >
                ↺
            </button>
            <button
                type="button"
                data-seqviz-touch-control="true"
                onClick={() => onRotate('right')}
                className="pointer-events-auto inline-flex min-h-12 min-w-12 items-center justify-center rounded-full border border-slate-600 bg-slate-900/85 px-3 py-1.5 text-sm font-medium text-slate-100 shadow-lg transition-colors hover:bg-slate-800"
                aria-label="Rotate plasmid right"
                title="Rotate plasmid right"
            >
                ↻
            </button>
        </div>
    );
}

export function RestrictionGroupDetailsDialog({
    group,
    onClose,
}: {
    group: RestrictionLabelGroup;
    onClose: () => void;
}) {
    return (
        <div
            role="dialog"
            aria-label="Enzymes at this cut site"
            data-restriction-label-details="true"
            data-seqviz-touch-control="true"
            className="absolute right-3 top-3 z-30 max-h-[70%] w-80 max-w-[calc(100%_-_1.5rem)] overflow-auto rounded-xl border border-[var(--border-primary)] bg-[var(--bg-secondary)] p-4 text-sm text-[var(--text-primary)] shadow-xl"
            onPointerDown={event => event.stopPropagation()}
            onContextMenu={event => event.stopPropagation()}
            onKeyDown={event => {
                if (event.key === 'Escape') {
                    event.stopPropagation();
                    onClose();
                }
            }}
        >
            <div className="flex items-start justify-between gap-3">
                <strong>Enzymes at this cut site</strong>
                <button
                    type="button"
                    autoFocus
                    aria-label="Close enzyme details"
                    className="rounded border border-[var(--border-primary)] px-2 py-1 text-[var(--text-primary)] focus-visible:outline-2 focus-visible:outline-[var(--text-action)]"
                    onClick={onClose}
                >
                    Close
                </button>
            </div>
            <p className="mt-2 text-xs text-[var(--text-secondary)]">
                {group.representative.canonical_name} is shown on the map. These matches share the same cut positions.
            </p>
            <dl className="mt-3 space-y-2">
                {group.members.map(member => (
                    <div key={member.occurrence_id} className="flex flex-wrap items-baseline justify-between gap-x-3 gap-y-1 border-t border-[var(--border-primary)] pt-2">
                        <dt className="font-semibold">{member.canonical_name}</dt>
                        <dd className="break-all font-mono text-[var(--text-secondary)]">{String(member.recognition_pattern ?? '')}</dd>
                    </div>
                ))}
            </dl>
        </div>
    );
}

export function NickingMapOverlay({
    overlayRef,
    markers,
    sequenceLength,
    circularCentralIndex,
    viewerSize,
    resolvedViewerMode,
    nickingLabelOffsets,
}: {
    overlayRef: RefObject<SVGSVGElement | null>;
    markers: NickingMapAnnotation[];
    sequenceLength: number;
    circularCentralIndex: number;
    viewerSize: { width: number; height: number };
    resolvedViewerMode: ProjectionMode;
    nickingLabelOffsets: Record<string, { x: number; y: number }>;
}) {
    return (
        <svg
            ref={overlayRef}
            data-nicking-map-overlay="true"
            className="pointer-events-none absolute inset-0 z-10 overflow-visible"
            aria-label="Strand-aware nicking map markers"
            viewBox={`0 0 ${viewerSize.width} ${viewerSize.height}`}
            width={viewerSize.width}
            height={viewerSize.height}
        >
            {markers.map((marker, index) => {
                const geometry = getNickingMarkerGeometry({
                    position: marker.start,
                    direction: marker.direction,
                    sequenceLength,
                    centralIndex: circularCentralIndex,
                    width: viewerSize.width,
                    height: viewerSize.height,
                    viewerMode: resolvedViewerMode,
                });
                const strand = marker.direction === 1 ? 'top' : 'bottom';
                const markerKey = `${marker.name}:${marker.start}:${index}`;
                const offset = nickingLabelOffsets[markerKey] || { x: 0, y: 0 };
                const textX = geometry.textX + offset.x;
                const textY = geometry.textY + offset.y;
                return (
                    <g
                        key={markerKey}
                        data-nick-key={markerKey}
                        data-nick-index={index}
                        data-nick-strand={strand}
                        data-nick-position={marker.start}
                        aria-label={marker.name}
                    >
                        <title>{`${marker.name}: ${strand} strand nick${marker.description ? ` · ${marker.description}` : ''}`}</title>
                        <path
                            className="la-vz-label-line"
                            d={`M${geometry.lineStartX} ${geometry.lineStartY} L${textX} ${textY}`}
                            fill="none"
                            stroke="rgb(158, 170, 184)"
                            strokeWidth="1"
                            vectorEffect="non-scaling-stroke"
                        />
                        <text
                            className="la-vz-circular-label font-mono"
                            x={textX}
                            y={textY}
                            dominantBaseline="middle"
                            textAnchor={geometry.textAnchor}
                            style={{ fontSize: 12, fontWeight: 300, userSelect: 'none' }}
                        >
                            {marker.name}
                        </text>
                    </g>
                );
            })}
        </svg>
    );
}
