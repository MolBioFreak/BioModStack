/**
 * SequenceViewer - Seqviz-based DNA/RNA sequence visualization
 *
 * Replaces OVE Editor with clean, modern implementation.
 */

import { Circular, Linear, SeqViz, type SeqVizProps } from "seqviz";
import './SequenceViewer.css';
import { isSequenceAnnotation } from './featureCatalog';
import { restrictionSpecialCase } from '../../lib/restrictionSpecialCases';
import {
    useCallback,
    useContext,
    useEffect,
    useMemo,
    useRef,
    useState,
    type KeyboardEvent as ReactKeyboardEvent,
    type MouseEvent as ReactMouseEvent,
} from "react";
import type { NucleotideMoleculeOrientation, NucleotideMoleculeStrandedness, PrimerTmSettings } from '../../lib/api';
import type { RestrictionAnalysisBatch, RestrictionOccurrence } from '../../lib/restrictionAnalysis';
import { groupRestrictionLabels } from './utils/restrictionLabels';
import {
    getSeqVizTouchRotationWheelDelta,
    installSeqVizTouchBridge,
    shouldEnableSeqVizTouchBridge,
} from './utils/seqVizTouch';
import { useSequencePalette } from './useSequencePalette';
import { applyCircularMapSettings } from './circularMapGeometry';
import { DEFAULT_MAP_SETTINGS, type MapSettings } from './mapSettings';
import {
    displayStrandForMoleculeOrientation,
    sequenceForDisplayStrand,
    shouldReverseComplementForDisplay,
    transformDirectionForDisplayStrand,
    transformRangeForDisplayStrand,
    type NucleotideDisplayStrand,
} from './utils/nucleotides';
import {
    getPrimerRenderableSites,
    getSelectionRanges,
    mapSeqVizSelectionToSource,
} from './utils/selectionActions';

function isSeqVizRenderTarget(target: EventTarget | null): target is Element {
    return target instanceof Element
        && Boolean(target.closest('.la-vz-viewer-event-router'))
        && !target.closest('button, input, select, textarea, a, [contenteditable="true"], [role="dialog"], [data-seqviz-touch-control]');
}

// ═══════════════════════════════════════════════════════════════════════════════
// COLOR PALETTES
// ═══════════════════════════════════════════════════════════════════════════════

/**
 * SeqViz cuts the circular-map name into fixed 30-character slices (mid-word, orphaning a trailing ")").
 * Wrap the full name at separators into lines of at most `maxChars` and pad each line to the 30-character
 * slice so the slices fall exactly on the line breaks. Nothing is dropped.
 */
export const CIRCULAR_CAPTION_MAX = 30;
export const circularCaptionName = (name: string, maxChars: number = CIRCULAR_CAPTION_MAX): string => {
    const limit = Math.max(8, Math.min(CIRCULAR_CAPTION_MAX, Math.floor(maxChars)));
    if (name.length <= limit) return name;
    const tokens: string[] = [];
    for (const t of name.match(/[^ \-_,|]+[ \-_,|]*|[ \-_,|]+/g) ?? [name]) {
        for (let i = 0; i < t.length; i += limit) tokens.push(t.slice(i, i + limit));
    }
    const fill = (width: number): string[] => {
        const out: string[] = [];
        let cur = '';
        for (const t of tokens) {
            if (cur && (cur + t).trimEnd().length > width) { out.push(cur); cur = t; } else cur += t;
        }
        if (cur) out.push(cur);
        return out;
    };
    // fewest lines at the full limit, then the narrowest width that still fits in that many lines (balanced lines)
    const need = fill(limit).length;
    let lo = 1;
    let hi = limit;
    while (lo < hi) {
        const mid = (lo + hi) >> 1;
        if (fill(mid).length <= need) hi = mid; else lo = mid + 1;
    }
    const lines = fill(lo);
    return lines.map((line, i) => (i < lines.length - 1 ? line.trimEnd().padEnd(CIRCULAR_CAPTION_MAX, ' ') : line.trimEnd())).join('');
};

type SeqVizChildrenProps = Parameters<NonNullable<SeqVizProps['children']>>[0];
type ProjectionMode = 'circular' | 'both' | 'both_flip';

export function getLinearBreakGeometry({ center, radius, size, centralIndex, sequenceLength, yDiff = 0 }: {
    center: { x: number; y: number };
    radius: number;
    size: { width: number; height: number };
    centralIndex: number;
    sequenceLength: number;
    yDiff?: number;
}) {
    // Use SeqViz's own circle geometry and central index. Boundary zero is
    // between the last and first displayed base, independent of selection.
    const radians = -centralIndex / Math.max(1, sequenceLength) * Math.PI * 2 - Math.PI / 2;
    const dx = Math.cos(radians), dy = Math.sin(radians);
    const x = center.x + dx * radius, y = center.y + dy * radius + yDiff;
    const halfWidth = Math.min(53, Math.max(1, size.width / 2 - 8));
    const halfHeight = 18;
    const clampLabel = (direction: number) => ({
        x: Math.max(halfWidth + 8, Math.min(size.width - halfWidth - 8, x + dx * 72 * direction)),
        y: Math.max(halfHeight + 8, Math.min(size.height - halfHeight - 8, y + dy * 72 * direction)),
    });
    let label = clampLabel(1);
    if (Math.abs(x - label.x) <= halfWidth + 4 && Math.abs(y - label.y) <= halfHeight + 4) label = clampLabel(-1);
    const vx = x - label.x, vy = y - label.y;
    const intersection = 1 / Math.max(Math.abs(vx) / halfWidth, Math.abs(vy) / halfHeight, 1);
    return {
        x, y, labelX: label.x, labelY: label.y, halfWidth, halfHeight,
        lineX: label.x + vx * intersection, lineY: label.y + vy * intersection,
        tangentX: -dy, tangentY: dx,
    };
}

function LinearBreakMarker({ circularProps }: { circularProps: SeqVizChildrenProps['circularProps'] }) {
    const { circular: centralIndex } = useContext(Circular.contextType);
    const { center, radius, size, seq, yDiff } = circularProps;
    if (!seq.length || size.width <= 0 || size.height <= 0) return null;
    const g = getLinearBreakGeometry({ center, radius, size, centralIndex, sequenceLength: seq.length, yDiff });
    return <svg data-linear-circular-projection="true" data-linear-break-marker="true"
        data-linear-break-central-index={centralIndex}
        className="pointer-events-none absolute top-0 z-20"
        style={{ left: 0 }}
        width={size.width} height={size.height} viewBox={`0 0 ${size.width} ${size.height}`}
        role="img" aria-label={`Linear molecule boundary: ${seq.length.toLocaleString()} to 1. Stored topology remains linear.`}>
        <title>Linear projection break: end → 1; display only, stored molecule remains linear</title>
        <path d={`M${g.lineX} ${g.lineY} L${g.x} ${g.y}`} fill="none" stroke="#fcd34d" strokeWidth="2" />
        <path d={`M${g.x - g.tangentX * 5} ${g.y - g.tangentY * 5} L${g.x + g.tangentX * 5} ${g.y + g.tangentY * 5}`}
            stroke="var(--bg-secondary, #151e33)" strokeWidth="7" />
        <circle data-linear-break-boundary="true" cx={g.x} cy={g.y} r="4" fill="#fcd34d" stroke="#451a03" strokeWidth="1.5" />
        <g transform={`translate(${g.labelX}, ${g.labelY})`}>
            <rect x={-g.halfWidth} y={-g.halfHeight} width={g.halfWidth * 2} height={g.halfHeight * 2}
                rx="5" fill="#451a03" stroke="#fcd34d" strokeWidth="2" />
            <text textAnchor="middle" y="-3" fill="#fef3c7" fontSize="10" fontWeight="700">LINEAR BREAK</text>
            <text textAnchor="middle" y="11" fill="#fef3c7" fontSize="10" className="font-mono">{seq.length.toLocaleString()} → 1</text>
        </g>
    </svg>;
}

function LinearProjectionViews({ native, mode }: { native: SeqVizChildrenProps; mode: ProjectionMode }) {
    const { circularProps, linearProps, handleMouseEvent, inputRef, onUnmount } = native;
    // SeqViz gives the SVG automatic margins. Keep the marker in the same
    // positioned pane so those margins never introduce an overlay offset.
    const circular = <div data-linear-projection-pane="true" style={{
        position: 'relative', flexShrink: 0, margin: 'auto', lineHeight: 0,
        width: circularProps.size.width, height: circularProps.size.height,
    }}>
        <Circular {...circularProps} handleMouseEvent={handleMouseEvent} inputRef={inputRef} onUnmount={onUnmount} />
        <LinearBreakMarker circularProps={circularProps} />
    </div>;
    const linear = <Linear {...linearProps} handleMouseEvent={handleMouseEvent} inputRef={inputRef} onUnmount={onUnmount} />;
    return <>
        {mode === 'both_flip' && linear}
        {circular}
        {mode === 'both' && linear}
    </>;
}

export type ColorPaletteName =
    | 'classic'      // Traditional 4-color scheme
    | 'gc_at'        // GC vs AT grouping (blue/red)
    | 'purine_pyrimidine'  // Purines vs Pyrimidines
    | 'muted'        // Softer, less saturated
    | 'vivid'        // High contrast, saturated
    | 'monochrome'   // Grayscale for printing
    | 'colorblind'   // Deuteranopia-safe
    | 'rasmol';      // RasMol/Jmol convention

export interface BpColors {
    A: string;
    T: string;
    G: string;
    C: string;
    U?: string;
    [key: string]: string | undefined;
}

interface NickingMapAnnotation {
    name: string;
    description: string;
    start: number;
    end: number;
    direction: 1 | -1;
    color: string;
    type: 'nickase';
}

export function buildNickingMapAnnotations({
    occurrences,
    selectedEnzymes,
    sequenceLength,
    sourceDisplayStrand,
    resolvedDisplayStrand,
    groupSameSiteLabels = true,
}: {
    occurrences: RestrictionOccurrence[];
    selectedEnzymes: string[];
    sequenceLength: number;
    sourceDisplayStrand: NucleotideDisplayStrand;
    resolvedDisplayStrand: NucleotideDisplayStrand;
    groupSameSiteLabels?: boolean;
}): NickingMapAnnotation[] {
    return groupRestrictionLabels(occurrences, selectedEnzymes, groupSameSiteLabels).flatMap((group) => {
        const occurrence = group.representative;
        return occurrence.nicks
            .filter((nick) => nick.status === 'complete' && nick.boundary !== null)
            .map((nick) => {
                const sourceDirection = (nick.strand === 'top'
                    ? (occurrence.orientation === 'forward' ? 1 : -1)
                    : (occurrence.orientation === 'forward' ? -1 : 1)) as 1 | -1;
                const displayDirection = transformDirectionForDisplayStrand(
                    sourceDirection,
                    sourceDisplayStrand,
                    resolvedDisplayStrand,
                );
                const displayRange = transformRangeForDisplayStrand(
                    nick.boundary!,
                    Math.min(sequenceLength, nick.boundary! + 1),
                    sequenceLength,
                    sourceDisplayStrand,
                    resolvedDisplayStrand,
                );
                return {
                    name: group.name,
                    description: group.description,
                    start: displayRange.start,
                    end: displayRange.end,
                    direction: displayDirection,
                    color: displayDirection === 1 ? '#f472b6' : '#a78bfa',
                    type: 'nickase' as const,
                };
            });
    });
}

export function buildRestrictionMapAnnotations({ occurrences, selectedEnzymes, sequenceLength, sourceDisplayStrand, resolvedDisplayStrand, groupSameSiteLabels = true }: {
    occurrences: RestrictionOccurrence[];
    selectedEnzymes: string[];
    sequenceLength: number;
    sourceDisplayStrand: NucleotideDisplayStrand;
    resolvedDisplayStrand: NucleotideDisplayStrand;
    groupSameSiteLabels?: boolean;
}) {
    return groupRestrictionLabels(occurrences, selectedEnzymes, groupSameSiteLabels).flatMap((group) => {
        const occurrence = group.representative;
        return occurrence.site_segments.map(([start, end], segmentIndex) => {
            const range = transformRangeForDisplayStrand(start, end, sequenceLength, sourceDisplayStrand, resolvedDisplayStrand);
            const sourceDirection = occurrence.orientation === 'forward' ? 1 : -1;
            const special = restrictionSpecialCase(occurrence.enzyme_id);
            const semantic = occurrence.nicks.length > 0 ? 'nick' : occurrence.double_strand_events.length > 0 ? 'DSB' : 'recognition';
            return {
                name: group.name,
                description: `${occurrence.canonical_name} · ${occurrence.certainty} ${special ? 'motif match (special case)' : semantic} · ${occurrence.orientation} · recognition ${start}–${end} (0-based, end-exclusive)${special ? ` · ${special}` : ''}${group.description ? ` · ${group.description}` : ''}`,
                labelLane: true,
                start: range.start,
                end: range.end,
                direction: transformDirectionForDisplayStrand(sourceDirection, sourceDisplayStrand, resolvedDisplayStrand),
                color: special || occurrence.certainty === 'possible' ? '#f59e0b' : semantic === 'nick' ? '#f472b6' : '#22d3ee',
                type: special ? 'restriction_special_case' : `restriction_${semantic}`,
                id: `${occurrence.occurrence_id}:segment:${segmentIndex}`,
            };
        });
    });
}

export function getNickingMarkerGeometry({
    position,
    direction,
    sequenceLength,
    centralIndex,
    width,
    height,
    viewerMode,
}: {
    position: number;
    direction: 1 | -1;
    sequenceLength: number;
    centralIndex: number;
    width: number;
    height: number;
    viewerMode: 'circular' | 'both' | 'both_flip';
}) {
    const paneWidth = viewerMode === 'circular' ? width : width / 2;
    const paneOffsetX = viewerMode === 'both_flip' ? width / 2 : 0;
    const centerX = paneOffsetX + paneWidth / 2;
    const centerY = height / 2;
    const plasmidRadius = Math.min(height, paneWidth) * 0.34;
    const radius = direction === 1
        ? plasmidRadius + 36
        : Math.max(8, plasmidRadius - 18);
    const adjustedPosition = position - centralIndex;
    const radians = (adjustedPosition / Math.max(1, sequenceLength)) * Math.PI * 2 - Math.PI / 2;
    const lineStartX = centerX + Math.cos(radians) * plasmidRadius;
    const lineStartY = centerY + Math.sin(radians) * plasmidRadius;
    const textX = centerX + Math.cos(radians) * radius;
    const textY = centerY + Math.sin(radians) * radius;
    return {
        x: textX,
        y: textY,
        textX,
        textY,
        lineStartX,
        lineStartY,
        textAnchor: textX < centerX ? 'end' as const : 'start' as const,
        centerX,
        centerY,
        radius,
        plasmidRadius,
    };
}

export interface LabelRectangle {
    x: number;
    y: number;
    width: number;
    height: number;
}

export function rectanglesOverlap(a: LabelRectangle, b: LabelRectangle, padding = 0): boolean {
    return a.x < b.x + b.width + padding
        && a.x + a.width + padding > b.x
        && a.y < b.y + b.height + padding
        && a.y + a.height + padding > b.y;
}

export function resolveNickingLabelCollisionOffset({
    label,
    obstacles,
    tangent,
    radial,
    bounds,
    acceptOffset,
}: {
    label: LabelRectangle;
    obstacles: LabelRectangle[];
    tangent: { x: number; y: number };
    radial: { x: number; y: number };
    bounds: { width: number; height: number };
    acceptOffset?: (offset: { x: number; y: number }) => boolean;
}) {
    const candidates = [{ x: 0, y: 0 }];
    for (let step = 1; step <= 16; step += 1) {
        const tangentDistance = step * 18;
        candidates.push(
            { x: tangent.x * tangentDistance, y: tangent.y * tangentDistance },
            { x: -tangent.x * tangentDistance, y: -tangent.y * tangentDistance },
        );
        if (step <= 8) {
            const radialDistance = step * 14;
            candidates.push(
                { x: radial.x * radialDistance, y: radial.y * radialDistance },
                {
                    x: radial.x * radialDistance + tangent.x * tangentDistance,
                    y: radial.y * radialDistance + tangent.y * tangentDistance,
                },
                {
                    x: radial.x * radialDistance - tangent.x * tangentDistance,
                    y: radial.y * radialDistance - tangent.y * tangentDistance,
                },
            );
        }
    }

    return candidates.find((offset) => {
        const shifted = {
            ...label,
            x: label.x + offset.x,
            y: label.y + offset.y,
        };
        const withinBounds = shifted.x >= 4
            && shifted.y >= 4
            && shifted.x + shifted.width <= bounds.width - 4
            && shifted.y + shifted.height <= bounds.height - 4;
        return withinBounds
            && (acceptOffset?.(offset) ?? true)
            && !obstacles.some((obstacle) => rectanglesOverlap(shifted, obstacle, 4));
    }) || { x: 0, y: 0 };
}



// ═══════════════════════════════════════════════════════════════════════════════
// TYPES
// ═══════════════════════════════════════════════════════════════════════════════

export interface Feature {
    id: string;
    name: string;
    type: string;
    start: number;
    end: number;
    strand: 1 | -1;
    color?: string;
    description?: string;
    notes?: Record<string, unknown>;
    qualifiers?: Record<string, unknown>;
    provenance?: Record<string, unknown>;
    segments?: Array<{
        start: number;
        end: number;
    }>;
}

export interface Primer {
    id: string;
    name: string;
    sequence: string;
    sequenceType?: 'dna' | 'rna';
    start: number;
    end: number;
    strand: 1 | -1;
    binding_status?: 'needs_review';
    binding_warning?: string;
    tm?: number;
    gc_percent?: number;
    tm_algorithm?: string;
    tm_salt_correction?: string;
    tm_settings?: PrimerTmSettings;
    notes?: Record<string, unknown>;
    provenance?: Record<string, unknown>;
    sites?: Array<{
        start: number;
        end: number;
        strand: 1 | -1;
        tm?: number;
        note?: string;
    }>;
}

export interface Translation {
    start: number;
    end: number;
    strand: 1 | -1;
    frame?: 1 | 2 | 3;  // Reading frame (1-3 for both + and - strand)
    length?: number;
    segments?: Array<{ start: number; end: number }>;
}

export interface AnalysisTrack {
    id: string;
    name: string;
    kind: 'reactivity' | 'coverage' | 'mismatch' | 'custom';
    description?: string;
    color?: string;
    sourceFormat?: string;
    sourceName?: string;
    sourceUrl?: string;
    normalization?: string;
    values: Array<number | null>;
    minValue?: number | null;
    maxValue?: number | null;
    createdAt?: string;
}

export interface SequenceData {
    digestFragment?: import('../../lib/restrictionAnalysis').RestrictionDigestFragment;
    name: string;
    description?: string;
    sequence: string;
    circular: boolean;
    sequenceType: 'dna' | 'rna' | 'protein';
    moleculeStrandedness?: NucleotideMoleculeStrandedness;
    moleculeOrientation?: NucleotideMoleculeOrientation;
    moleculeLabel?: string;
    features: Feature[];
    primers?: Primer[];
    translations?: Translation[];
    analysisTracks?: AnalysisTrack[];
    organism?: string;
    accession?: string;
    sourceFile?: string;
    parentId?: string | null;
    operation?: string | null;
    operationParams?: Record<string, unknown> | null;
    version?: number | null;
}

export interface VisibilityState {
    features: boolean;
    primers: boolean;
    cutsites: boolean;
    translations: boolean;
    reverseComplement: boolean;
}

export interface SelectionInfo {
    start: number;
    end: number;
    clockwise?: boolean;
    type?: string;
    name?: string;
    annotationId?: string;
}

interface SequenceViewerProps {
    sequenceData: SequenceData;
    visibility: VisibilityState;
    selectedEnzymes?: string[];
    restrictionAnalysis?: RestrictionAnalysisBatch | null;
    groupSameSiteLabels?: boolean;
    searchQuery?: string;
    selection?: SelectionInfo | null;
    onSelection?: (sel: SelectionInfo) => void;
    onSearch?: (results: { start: number; end: number }[]) => void;
    onContextMenu?: (
        event: ReactMouseEvent<HTMLDivElement> | ReactKeyboardEvent<HTMLDivElement>
    ) => void;
    highlightedRegions?: { start: number; end: number; color: string }[];
    className?: string;
    viewMode?: 'linear' | 'circular' | 'both' | 'both_flip';
    colorPalette?: ColorPaletteName;
    visibleFrames?: Set<1 | 2 | 3 | -1 | -2 | -3>;
    activeDisplayStrand?: NucleotideDisplayStrand;
    mapSettings?: MapSettings;
}

// ═══════════════════════════════════════════════════════════════════════════════
// HELPER FUNCTIONS
// ═══════════════════════════════════════════════════════════════════════════════

/**
 * Get color based on Tm value - green for optimal range
 */
function getTmColor(tm?: number): string {
    if (!tm) return "#94a3b8";  // Gray for unknown
    if (tm >= 55 && tm <= 65) return "#22c55e";  // Green - optimal
    if (tm >= 50 && tm < 55) return "#eab308";   // Yellow - low
    if (tm > 65 && tm <= 72) return "#f97316";   // Orange - high
    return "#ef4444";  // Red - extreme
}

// ═══════════════════════════════════════════════════════════════════════════════
// COMPONENT
// ═══════════════════════════════════════════════════════════════════════════════

export function SequenceViewer({
    sequenceData,
    visibility,
    selectedEnzymes = [],
    restrictionAnalysis = null,
    groupSameSiteLabels = true,
    searchQuery,
    selection,
    onSelection,
    onSearch,
    onContextMenu,
    highlightedRegions,
    className,
    viewMode,
    colorPalette = 'classic',
    visibleFrames = new Set([1]),
    activeDisplayStrand,
    mapSettings = DEFAULT_MAP_SETTINGS,
}: SequenceViewerProps) {
    const normalizedSequenceType = sequenceData.sequenceType.toLowerCase();
    const nucleotideSequenceType = normalizedSequenceType === 'rna' ? 'rna' : 'dna';
    const sourceDisplayStrand = normalizedSequenceType === 'protein'
        ? 'plus'
        : displayStrandForMoleculeOrientation(sequenceData.moleculeOrientation);
    const resolvedDisplayStrand = activeDisplayStrand ?? sourceDisplayStrand;
    const sequenceLength = sequenceData.sequence.length;
    const [selectedRestrictionLabel, setSelectedRestrictionLabel] = useState<string | null>(null);
    const restrictionAnnotationPointerRef = useRef<string | null>(null);
    const restrictionLabelGroups = useMemo(() => groupRestrictionLabels(
        restrictionAnalysis?.analysis.occurrences ?? [], selectedEnzymes, groupSameSiteLabels,
    ), [restrictionAnalysis, selectedEnzymes, groupSameSiteLabels]);
    const openRestrictionGroup = visibility.cutsites ? restrictionLabelGroups.find(group =>
        new Set(group.members.map(member => member.enzyme_id)).size > 1
        && group.representative.site_segments.some((_, index) => selectedRestrictionLabel === `${group.representative.occurrence_id}:segment:${index}`),
    ) : undefined;
    useEffect(() => setSelectedRestrictionLabel(null), [restrictionAnalysis, groupSameSiteLabels]);

    const featureAnnotations = useMemo(() => {
        return sequenceData.features.filter(isSequenceAnnotation).flatMap((feature) => {
            const segments = feature.segments && feature.segments.length > 0
                ? feature.segments
                : [{ start: feature.start, end: feature.end }];

            return segments.map((segment, index) => {
                const displayRange = transformRangeForDisplayStrand(
                    segment.start,
                    segment.end,
                    sequenceLength,
                    sourceDisplayStrand,
                    resolvedDisplayStrand,
                );

                return {
                    name: segments.length > 1 ? `${feature.name} [${index + 1}/${segments.length}]` : feature.name,
                    start: displayRange.start,
                    end: displayRange.end,
                    direction: transformDirectionForDisplayStrand(feature.strand, sourceDisplayStrand, resolvedDisplayStrand),
                    color: feature.color || "#3b82f6",
                    type: feature.type,
                    id: segments.length > 1 ? `${feature.id}::segment:${index}` : feature.id,
                };
            });
        });
    }, [resolvedDisplayStrand, sequenceData.features, sequenceLength, sourceDisplayStrand]);

    // Build annotations array based on visibility toggles
    const annotations = useMemo(() => {
        const result: Array<{
            name: string;
            start: number;
            end: number;
            direction: 1 | -1;
            color: string;
            type?: string;
            id?: string;
        }> = [];

        if (visibility.features) {
            result.push(...featureAnnotations);
        }

        if (visibility.primers && sequenceData.primers) {
            result.push(...sequenceData.primers.flatMap(p => getPrimerRenderableSites(
                p,
                sequenceLength,
                sequenceData.circular,
            ).map((site) => {
                const displayRange = transformRangeForDisplayStrand(
                    site.start,
                    site.end,
                    sequenceLength,
                    sourceDisplayStrand,
                    resolvedDisplayStrand,
                );

                return {
                    name: p.tm
                        ? `${p.name} (Tm: ${p.tm.toFixed(1)}°C)`
                        : p.name,
                    start: displayRange.start,
                    end: displayRange.end,
                    direction: transformDirectionForDisplayStrand(site.strand, sourceDisplayStrand, resolvedDisplayStrand),
                    color: getTmColor(site.tm ?? p.tm),
                    type: "primer"
                };
            })));
        }

        if (visibility.cutsites && restrictionAnalysis) {
            result.push(...buildRestrictionMapAnnotations({
                occurrences: restrictionAnalysis.analysis.occurrences,
                groupSameSiteLabels,
                selectedEnzymes,
                sequenceLength,
                sourceDisplayStrand,
                resolvedDisplayStrand,
            }));
        }

        return result;
    }, [featureAnnotations, groupSameSiteLabels, resolvedDisplayStrand, restrictionAnalysis, selectedEnzymes, sequenceData.primers, sequenceLength, sourceDisplayStrand, visibility.cutsites, visibility.features, visibility.primers]);

    // Build translations array if visible - filter by selected reading frames
    // Also filter overlapping ORFs to prevent visual chaos
    const translations = useMemo(() => {
        if (!visibility.translations || !sequenceData.translations) return [];

        // First filter by visible frames
        const frameFiltered = sequenceData.translations.filter(t => {
            // Compute reading frame: frame is 1, 2, or 3 based on start position mod 3
            // Combined with strand direction to get -3/-2/-1 or +1/+2/+3
            const baseFrame = (t.frame ?? ((t.start % 3) + 1)) as 1 | 2 | 3;
            const combinedFrame = (t.strand === 1 ? baseFrame : -baseFrame) as 1 | 2 | 3 | -1 | -2 | -3;
            return visibleFrames.has(combinedFrame);
        });

        // Sort by length (longest first) and filter out overlapping ORFs
        // This prevents the visual overload when many ORFs overlap
        const translationSegments = (translation: Translation) => (
            translation.segments && translation.segments.length > 0
                ? translation.segments
                : [{ start: translation.start, end: translation.end }]
        );
        const translationLength = (translation: Translation) => (
            translation.length
            ?? translationSegments(translation).reduce(
                (total, segment) => total + (segment.end - segment.start),
                0,
            )
        );
        const overlapLength = (left: Translation, right: Translation) => (
            translationSegments(left).reduce((total, leftSegment) => (
                total + translationSegments(right).reduce((subtotal, rightSegment) => (
                    subtotal + Math.max(
                        0,
                        Math.min(leftSegment.end, rightSegment.end)
                            - Math.max(leftSegment.start, rightSegment.start),
                    )
                ), 0)
            ), 0)
        );
        const sorted = [...frameFiltered].sort((a, b) => translationLength(b) - translationLength(a));
        const nonOverlapping: typeof sorted = [];

        for (const orf of sorted) {
            // Check if this ORF overlaps with unknown already selected
            const overlaps = nonOverlapping.some(existing => {
                // Same strand and positions overlap by more than 50%
                if (existing.strand !== orf.strand) return false;
                const overlapLen = overlapLength(existing, orf);
                if (overlapLen <= 0) return false;
                const shorterLen = Math.min(translationLength(existing), translationLength(orf));
                return (overlapLen / shorterLen) > 0.5;
            });

            if (!overlaps && nonOverlapping.length < 6) {
                nonOverlapping.push(orf);
            }
        }

        return nonOverlapping.flatMap((t, i) => (
            translationSegments(t).map((segment) => {
                const displayRange = transformRangeForDisplayStrand(
                    segment.start,
                    segment.end,
                    sequenceLength,
                    sourceDisplayStrand,
                    resolvedDisplayStrand,
                );

                return {
                    name: `ORF ${i + 1}`,
                    start: displayRange.start,
                    end: displayRange.end,
                    direction: transformDirectionForDisplayStrand(t.strand, sourceDisplayStrand, resolvedDisplayStrand),
                };
            })
        ));
    }, [resolvedDisplayStrand, sequenceData.translations, sequenceLength, sourceDisplayStrand, visibility.translations, visibleFrames]);

    // Build the sequence that SeqViz should render for the selected display strand.
    // Stored coordinates remain in the imported/source strand; display-only reverse
    // complementation is handled here and selection/annotation coordinates are
    // transformed at the viewer boundary.
    const displaySequence = useMemo(() => {
        if (sequenceData.sequenceType === 'protein') {
            return sequenceData.sequence;
        }

        return sequenceForDisplayStrand(
            sequenceData.sequence,
            nucleotideSequenceType,
            sourceDisplayStrand,
            resolvedDisplayStrand,
        );
    }, [nucleotideSequenceType, resolvedDisplayStrand, sequenceData.sequence, sequenceData.sequenceType, sourceDisplayStrand]);

    const viewerRef = useRef<HTMLDivElement | null>(null);
    const nickingOverlayRef = useRef<SVGSVGElement | null>(null);
    const previousSelectionRef = useRef<SelectionInfo | null | undefined>(selection);
    const selectionPointerButtonRef = useRef<number | null>(null);
    const mouseSelectionActiveRef = useRef(false);
    const pendingPointerSelectionRef = useRef<SelectionInfo | null>(null);
    const selectionCommitFrameRef = useRef<number | null>(null);
    const [selectionResetVersion, setSelectionResetVersion] = useState(0);
    const [circularCentralIndex, setCircularCentralIndex] = useState(0);
    const [viewerSize, setViewerSize] = useState({ width: 0, height: 0 });
    const [nickingLabelOffsets, setNickingLabelOffsets] = useState<Record<string, { x: number; y: number }>>({});
    const activePaletteColors = useSequencePalette(colorPalette) as Record<string, string>;

    const displayHighlightedRegions = useMemo(() => {
        if (!highlightedRegions || highlightedRegions.length === 0) {
            return highlightedRegions;
        }

        return highlightedRegions.map((region) => {
            const displayRange = transformRangeForDisplayStrand(
                region.start,
                region.end,
                sequenceLength,
                sourceDisplayStrand,
                resolvedDisplayStrand,
            );
            return {
                ...region,
                start: displayRange.start,
                end: displayRange.end,
            };
        });
    }, [highlightedRegions, resolvedDisplayStrand, sequenceLength, sourceDisplayStrand]);

    const durableSelectionHighlights = useMemo(() => (
        getSelectionRanges(selection, sequenceLength, sequenceData.circular).map((range) => {
            const displayRange = transformRangeForDisplayStrand(
                range.start,
                range.end,
                sequenceLength,
                sourceDisplayStrand,
                resolvedDisplayStrand,
            );
            return {
                start: displayRange.start,
                end: displayRange.end,
                color: '#22d3ee',
            };
        })
    ), [resolvedDisplayStrand, selection, sequenceData.circular, sequenceLength, sourceDisplayStrand]);

    const mergedHighlightedRegions = useMemo(
        () => [...(displayHighlightedRegions || []), ...durableSelectionHighlights],
        [displayHighlightedRegions, durableSelectionHighlights],
    );

    const touchBridgeEnabled = useMemo(() => {
        if (typeof navigator === 'undefined') {
            return false;
        }

        const coarsePointer = typeof window !== 'undefined'
            && typeof window.matchMedia === 'function'
            && window.matchMedia('(pointer: coarse)').matches;

        return shouldEnableSeqVizTouchBridge({
            maxTouchPoints: navigator.maxTouchPoints,
            coarsePointer,
        });
    }, []);

    const resolvedViewerMode = viewMode || 'both';
    const seqVizSeqType = normalizedSequenceType === 'protein' ? 'aa' : nucleotideSequenceType;
    const viewerSequenceKey = useMemo(() => {
        const head = displaySequence.slice(0, 24);
        const tail = displaySequence.slice(-24);
        const topology = sequenceData.circular ? 'circular' : 'linear';
        const viewerStrand = `${sourceDisplayStrand}->${resolvedDisplayStrand}`;
        return `${sequenceData.name}:${sequenceData.sequenceType}:${sequenceData.moleculeLabel || ''}:${topology}:${viewerStrand}:${displaySequence.length}:${head}:${tail}:${resolvedViewerMode}:${colorPalette}`;
    }, [colorPalette, displaySequence, resolvedDisplayStrand, resolvedViewerMode, sequenceData.circular, sequenceData.moleculeLabel, sequenceData.name, sequenceData.sequenceType, sourceDisplayStrand]);
    const showTouchRotationControls = touchBridgeEnabled
        && sequenceData.circular
        && resolvedViewerMode !== 'linear';
    const nickingMapMarkers = useMemo(() => (
        visibility.cutsites && sequenceData.circular && resolvedViewerMode !== 'linear'
            ? buildNickingMapAnnotations({
                occurrences: restrictionAnalysis?.analysis.occurrences ?? [],
                groupSameSiteLabels,
                selectedEnzymes,
                sequenceLength,
                sourceDisplayStrand,
                resolvedDisplayStrand,
            })
            : []
    ), [groupSameSiteLabels, resolvedDisplayStrand, resolvedViewerMode, restrictionAnalysis, selectedEnzymes, sequenceData.circular, sequenceLength, sourceDisplayStrand, visibility.cutsites]);

    useEffect(() => {
        const viewer = viewerRef.current;
        if (!viewer) return undefined;
        const measure = () => {
            const bounds = viewer.getBoundingClientRect();
            setViewerSize({ width: bounds.width, height: bounds.height });
        };
        measure();
        const observer = typeof ResizeObserver === 'undefined' ? null : new ResizeObserver(measure);
        observer?.observe(viewer);
        window.addEventListener('resize', measure);
        return () => {
            observer?.disconnect();
            window.removeEventListener('resize', measure);
        };
    }, [resolvedViewerMode]);

    useEffect(() => {
        const viewer = viewerRef.current;
        const overlay = nickingOverlayRef.current;
        if (!viewer || !overlay || nickingMapMarkers.length === 0 || sequenceLength === 0 || resolvedViewerMode === 'linear') {
            if (Object.keys(nickingLabelOffsets).length > 0) {
                setNickingLabelOffsets({});
            }
            return undefined;
        }

        const frame = window.requestAnimationFrame(() => {
            const viewerBounds = viewer.getBoundingClientRect();
            const obstacles: LabelRectangle[] = [...viewer.querySelectorAll<SVGTextElement>('svg text')]
                .filter((text) => !overlay.contains(text))
                .map((text) => text.getBoundingClientRect())
                .filter((bounds) => bounds.width > 0 && bounds.height > 0)
                .map((bounds) => ({
                    x: bounds.x - viewerBounds.x,
                    y: bounds.y - viewerBounds.y,
                    width: bounds.width,
                    height: bounds.height,
                }));
            const nextOffsets: Record<string, { x: number; y: number }> = {};

            [...overlay.querySelectorAll<SVGGElement>('g[data-nick-key]')].forEach((group) => {
                const key = group.dataset.nickKey;
                const markerIndex = Number(group.dataset.nickIndex);
                const marker = nickingMapMarkers[markerIndex];
                const text = group.querySelector<SVGTextElement>('text');
                if (!key || !marker || !text) return;

                const currentOffset = nickingLabelOffsets[key] || { x: 0, y: 0 };
                const bounds = text.getBoundingClientRect();
                const label = {
                    x: bounds.x - viewerBounds.x - currentOffset.x,
                    y: bounds.y - viewerBounds.y - currentOffset.y,
                    width: bounds.width,
                    height: bounds.height,
                };
                const radians = ((marker.start - circularCentralIndex) / sequenceLength) * Math.PI * 2 - Math.PI / 2;
                const tangent = { x: -Math.sin(radians), y: Math.cos(radians) };
                const radialSign = marker.direction === 1 ? 1 : -1;
                const radial = {
                    x: Math.cos(radians) * radialSign,
                    y: Math.sin(radians) * radialSign,
                };
                const geometry = getNickingMarkerGeometry({
                    position: marker.start,
                    direction: marker.direction,
                    sequenceLength,
                    centralIndex: circularCentralIndex,
                    width: viewerSize.width,
                    height: viewerSize.height,
                    viewerMode: resolvedViewerMode,
                });
                const offset = resolveNickingLabelCollisionOffset({
                    label,
                    obstacles,
                    tangent,
                    radial,
                    bounds: viewerSize,
                    acceptOffset: (candidate) => {
                        const radius = Math.hypot(
                            geometry.textX + candidate.x - geometry.centerX,
                            geometry.textY + candidate.y - geometry.centerY,
                        );
                        return marker.direction === 1
                            ? radius >= geometry.plasmidRadius + 8
                            : radius <= geometry.plasmidRadius - 8;
                    },
                });
                nextOffsets[key] = offset;
                obstacles.push({
                    ...label,
                    x: label.x + offset.x,
                    y: label.y + offset.y,
                });
            });

            const keys = Object.keys(nextOffsets);
            const unchanged = keys.length === Object.keys(nickingLabelOffsets).length
                && keys.every((key) => (
                    nextOffsets[key].x === nickingLabelOffsets[key]?.x
                    && nextOffsets[key].y === nickingLabelOffsets[key]?.y
                ));
            if (!unchanged) {
                setNickingLabelOffsets(nextOffsets);
            }
        });

        return () => window.cancelAnimationFrame(frame);
    }, [circularCentralIndex, nickingLabelOffsets, nickingMapMarkers, resolvedViewerMode, sequenceLength, viewerSize]);

    useEffect(() => {
        setCircularCentralIndex(0);
    }, [viewerSequenceKey]);

    const trackCircularRotation = useCallback((deltaY: number) => {
        if (!sequenceLength || deltaY === 0) return;
        let delta = Math.floor(sequenceLength * (deltaY / 5000));
        if (delta === 0) delta = deltaY > 0 ? 1 : -1;
        setCircularCentralIndex((current) => (current + delta + sequenceLength) % sequenceLength);
    }, [sequenceLength]);

    const flushPendingPointerSelection = useCallback(() => {
        selectionCommitFrameRef.current = null;
        const pendingSelection = pendingPointerSelectionRef.current;
        pendingPointerSelectionRef.current = null;
        if (pendingSelection) {
            onSelection?.(pendingSelection);
        }
    }, [onSelection]);

    const finishPointerSelection = useCallback(() => {
        if (selectionPointerButtonRef.current !== 0) {
            return;
        }
        if (selectionCommitFrameRef.current !== null) {
            window.cancelAnimationFrame(selectionCommitFrameRef.current);
        }
        selectionCommitFrameRef.current = window.requestAnimationFrame(() => {
            flushPendingPointerSelection();
            selectionPointerButtonRef.current = null;
        });
    }, [flushPendingPointerSelection]);

    const cancelPointerSelection = useCallback(() => {
        if (mouseSelectionActiveRef.current) {
            // SeqViz ends its internal drag on document mouseup, not pointercancel
            // or blur. Release it too, so returning to the page cannot extend an
            // abandoned selection. Keep its final callback buffered, then discard.
            mouseSelectionActiveRef.current = false;
            document.dispatchEvent(new MouseEvent('mouseup', { bubbles: true, button: 0, buttons: 0 }));
        }
        if (selectionCommitFrameRef.current !== null) {
            window.cancelAnimationFrame(selectionCommitFrameRef.current);
            selectionCommitFrameRef.current = null;
        }
        pendingPointerSelectionRef.current = null;
        selectionPointerButtonRef.current = null;
    }, []);

    useEffect(() => {
        const finishMouseSelection = () => {
            mouseSelectionActiveRef.current = false;
            finishPointerSelection();
        };
        window.addEventListener('mouseup', finishMouseSelection, true);
        window.addEventListener('pointerup', finishPointerSelection, true);
        window.addEventListener('pointercancel', cancelPointerSelection, true);
        window.addEventListener('blur', cancelPointerSelection);
        return () => {
            window.removeEventListener('mouseup', finishMouseSelection, true);
            window.removeEventListener('pointerup', finishPointerSelection, true);
            window.removeEventListener('pointercancel', cancelPointerSelection, true);
            window.removeEventListener('blur', cancelPointerSelection);
            if (selectionCommitFrameRef.current !== null) {
                window.cancelAnimationFrame(selectionCommitFrameRef.current);
            }
        };
    }, [cancelPointerSelection, finishPointerSelection]);

    useEffect(() => {
        if (!touchBridgeEnabled || !viewerRef.current) {
            return undefined;
        }

        return installSeqVizTouchBridge(viewerRef.current);
    }, [touchBridgeEnabled]);

    useEffect(() => {
        if (previousSelectionRef.current && !selection) {
            // SeqViz has no clear-selection imperative API. It remains uncontrolled
            // for reliable dragging, so remount only when the operator explicitly
            // clears the durable selection.
            setSelectionResetVersion((current) => current + 1);
        }
        previousSelectionRef.current = selection;
    }, [selection]);

    const handleRotatePlasmid = (direction: 'left' | 'right') => {
        const circularViewer = viewerRef.current?.querySelector<HTMLElement>('.la-vz-viewer-circular');
        if (!circularViewer) {
            return;
        }

        circularViewer.dispatchEvent(new WheelEvent('wheel', {
            bubbles: true,
            cancelable: true,
            deltaY: getSeqVizTouchRotationWheelDelta(direction),
        }));
    };

    // Circular-map display settings. SeqViz re-renders replace its paths, so observe and re-apply (idempotent).
    useEffect(() => {
        const viewer = viewerRef.current;
        if (!viewer || resolvedViewerMode === 'linear') return undefined;
        let frame = 0;
        const observer = typeof MutationObserver === 'undefined' ? null : new MutationObserver(() => schedule());
        const apply = () => {
            frame = 0;
            const svg = viewer.querySelector<SVGSVGElement>('svg.la-vz-viewer-circular');
            if (!svg) return;
            observer?.disconnect();
            try {
                applyCircularMapSettings(svg, mapSettings);
            } finally {
                observe();
            }
        };
        function observe() {
            observer?.observe(viewer!, { subtree: true, childList: true, attributes: true, attributeFilter: ['d', 'transform', 'startOffset'] });
        }
        function schedule() {
            if (!frame) frame = window.requestAnimationFrame(apply);
        }
        schedule();
        observe();
        return () => {
            observer?.disconnect();
            if (frame) window.cancelAnimationFrame(frame);
        };
    }, [mapSettings, resolvedViewerMode, viewerSequenceKey, viewerSize.width, viewerSize.height]);

    return (
        <div
            ref={viewerRef}
            className={`sequence-viewer ${className || ''}`}
            data-ring-bases={mapSettings.showRingBases ? 'true' : undefined}
            data-hide-linear-break={mapSettings.showLinearBreak ? undefined : 'true'}
            style={{
                height: '100%',
                width: '100%',
                position: 'relative',
                overflowY: resolvedViewerMode === 'both' ? 'auto' : 'hidden',
            }}
            tabIndex={0}
            aria-label="Molecular sequence viewer. Use Shift+F10 or the Menu key for selection actions."
            onContextMenu={onContextMenu}
            onWheelCapture={(event) => {
                const target = event.target;
                if (target instanceof Element && target.closest('.la-vz-viewer-circular')) {
                    trackCircularRotation(event.deltaY);
                }
            }}
            onKeyDown={(event) => {
                if ((event.shiftKey && event.key === 'F10') || event.key === 'ContextMenu') {
                    onContextMenu?.(event);
                }
            }}
            onPointerDownCapture={(event) => {
                if (event.target instanceof Element && event.target.closest('[data-restriction-label-details]')) return;
                if (selectionCommitFrameRef.current !== null) {
                    window.cancelAnimationFrame(selectionCommitFrameRef.current);
                    flushPendingPointerSelection();
                }
                selectionPointerButtonRef.current = event.button;
                if (event.button === 0) {
                    pendingPointerSelectionRef.current = null;
                }
            }}
            onMouseDownCapture={event => {
                if (!(event.target instanceof Element) || event.target.closest('[data-restriction-label-details]')) return;
                // SeqViz registers the native annotation ID on its paths/labels,
                // but omits it from some selection callbacks. Capture that exact
                // element rather than guessing from the displayed name or range.
                restrictionAnnotationPointerRef.current = event.target.closest('[id]')?.id ?? null;
                if (event.button !== 0 || event.ctrlKey || !isSeqVizRenderTarget(event.target)) return;
                // Prevent browser text/image dragging without stopping SeqViz's
                // own mouse handlers, annotation clicks or shift-range selection.
                event.preventDefault();
                event.target.closest<HTMLElement>('.la-vz-viewer-event-router')?.focus({ preventScroll: true });
                if (selectionCommitFrameRef.current !== null) {
                    window.cancelAnimationFrame(selectionCommitFrameRef.current);
                    flushPendingPointerSelection();
                }
                selectionPointerButtonRef.current = 0;
                pendingPointerSelectionRef.current = null;
                mouseSelectionActiveRef.current = true;
            }}
            onDragStartCapture={event => {
                if (isSeqVizRenderTarget(event.target)) event.preventDefault();
            }}
            onMouseMoveCapture={event => {
                if (mouseSelectionActiveRef.current && (event.buttons & 1) === 0) {
                    // Recover when mouseup happened outside the browser window.
                    mouseSelectionActiveRef.current = false;
                    document.dispatchEvent(new MouseEvent('mouseup', { bubbles: true, button: 0, buttons: 0 }));
                }
            }}
            onPointerUpCapture={finishPointerSelection}
            onPointerCancelCapture={cancelPointerSelection}
        >
            {showTouchRotationControls && (
                <div className="pointer-events-none absolute right-3 top-3 z-20 flex items-center gap-2">
                    <button
                        type="button"
                        data-seqviz-touch-control="true"
                        onClick={() => handleRotatePlasmid('left')}
                        className="pointer-events-auto inline-flex min-h-12 min-w-12 items-center justify-center rounded-full border border-slate-600 bg-slate-900/85 px-3 py-1.5 text-sm font-medium text-slate-100 shadow-lg transition-colors hover:bg-slate-800"
                        aria-label="Rotate plasmid left"
                        title="Rotate plasmid left"
                    >
                        ↺
                    </button>
                    <button
                        type="button"
                        data-seqviz-touch-control="true"
                        onClick={() => handleRotatePlasmid('right')}
                        className="pointer-events-auto inline-flex min-h-12 min-w-12 items-center justify-center rounded-full border border-slate-600 bg-slate-900/85 px-3 py-1.5 text-sm font-medium text-slate-100 shadow-lg transition-colors hover:bg-slate-800"
                        aria-label="Rotate plasmid right"
                        title="Rotate plasmid right"
                    >
                        ↻
                    </button>
                </div>
            )}
            <SeqViz
                key={`${viewerSequenceKey}:selection-reset-${selectionResetVersion}`}
                children={!sequenceData.circular && resolvedViewerMode !== 'linear'
                    ? (native) => <LinearProjectionViews native={native} mode={resolvedViewerMode} />
                    : undefined}
                name={circularCaptionName(sequenceData.name, viewerSize.width > 0 ? Math.floor(((resolvedViewerMode === 'both' ? viewerSize.width / 2 : viewerSize.width) - 24) / 7.8) : CIRCULAR_CAPTION_MAX)}
                seq={displaySequence}
                seqType={seqVizSeqType}
                annotations={annotations}
                translations={translations}
                enzymes={[]}
                viewer={resolvedViewerMode}
                showComplement={visibility.reverseComplement}
                rotateOnScroll
                disableExternalFonts
                zoom={{ linear: mapSettings.linearZoom }}

                // Base pair colors from selected palette
                bpColors={activePaletteColors}

                // Selection handling with type info
                onSelection={(sel) => {
                    // Keep inspection independent of the editing callback.
                    setSelectedRestrictionLabel(sel?.type === 'ANNOTATION'
                        ? sel.id ?? restrictionAnnotationPointerRef.current : null);
                    if (onSelection && sel && typeof sel.start === 'number' && typeof sel.end === 'number') {
                        const sourceSelection = mapSeqVizSelectionToSource(
                            {
                                start: sel.start,
                                end: sel.end,
                                clockwise: sel.clockwise,
                                type: sel.type,
                                name: sel.name,
                                annotationId: 'id' in sel ? String((sel as { id?: string }).id || '') || undefined : undefined,
                            },
                            sequenceLength,
                            sequenceData.circular,
                            shouldReverseComplementForDisplay(sourceDisplayStrand, resolvedDisplayStrand),
                            selectionPointerButtonRef.current,
                        );
                        if (sourceSelection) {
                            if (selectionPointerButtonRef.current === 0) {
                                pendingPointerSelectionRef.current = sourceSelection;
                            } else {
                                onSelection(sourceSelection);
                            }
                        }
                    }
                }}

                // Search capability
                search={searchQuery ? { query: searchQuery, mismatch: 0 } : undefined}
                onSearch={onSearch}

                highlights={mergedHighlightedRegions}

                // Styling - seqviz needs explicit height
                style={{ height: "100%", width: "100%" }}
            />
            {openRestrictionGroup && (
                <div role="dialog" aria-label="Enzymes at this cut site" data-restriction-label-details="true" data-seqviz-touch-control="true"
                    className="absolute right-3 top-3 z-30 max-h-[70%] w-80 max-w-[calc(100%_-_1.5rem)] overflow-auto rounded-xl border border-[var(--border-primary)] bg-[var(--bg-secondary)] p-4 text-sm text-[var(--text-primary)] shadow-xl"
                    onPointerDown={event => event.stopPropagation()}
                    onContextMenu={event => event.stopPropagation()}
                    onKeyDown={event => {
                        if (event.key === 'Escape') { event.stopPropagation(); setSelectedRestrictionLabel(null); viewerRef.current?.focus(); }
                    }}>
                    <div className="flex items-start justify-between gap-3">
                        <strong>Enzymes at this cut site</strong>
                        <button type="button" autoFocus aria-label="Close enzyme details"
                            className="rounded border border-[var(--border-primary)] px-2 py-1 text-[var(--text-primary)] focus-visible:outline-2 focus-visible:outline-[var(--text-action)]"
                            onClick={() => { setSelectedRestrictionLabel(null); viewerRef.current?.focus(); }}>Close</button>
                    </div>
                    <p className="mt-2 text-xs text-[var(--text-secondary)]">{openRestrictionGroup.representative.canonical_name} is shown on the map. These matches share the same cut positions.</p>
                    <dl className="mt-3 space-y-2">
                        {openRestrictionGroup.members.map(member => (
                            <div key={member.occurrence_id} className="flex flex-wrap items-baseline justify-between gap-x-3 gap-y-1 border-t border-[var(--border-primary)] pt-2">
                                <dt className="font-semibold">{member.canonical_name}</dt>
                                <dd className="break-all font-mono text-[var(--text-secondary)]">{String(member.recognition_pattern ?? '')}</dd>
                            </div>
                        ))}
                    </dl>
                </div>
            )}
            {nickingMapMarkers.length > 0
                && resolvedViewerMode !== 'linear'
                && viewerSize.width > 0
                && viewerSize.height > 0 && (
                <svg
                    ref={nickingOverlayRef}
                    data-nicking-map-overlay="true"
                    className="pointer-events-none absolute inset-0 z-10 overflow-visible"
                    aria-label="Strand-aware nicking map markers"
                    viewBox={`0 0 ${viewerSize.width} ${viewerSize.height}`}
                    width={viewerSize.width}
                    height={viewerSize.height}
                >
                    {nickingMapMarkers.map((marker, index) => {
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
                                    style={{
                                        fontSize: 12,
                                        fontWeight: 300,
                                        userSelect: 'none',
                                    }}
                                >
                                    {marker.name}
                                </text>
                            </g>
                        );
                    })}
                </svg>
            )}
        </div>
    );
}
