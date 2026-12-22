import { isSequenceAnnotation } from '../featureCatalog';
import { restrictionSpecialCase } from '../../../lib/restrictionSpecialCases';
import type { RestrictionAnalysisBatch, RestrictionOccurrence } from '../../../lib/restrictionAnalysis';
import { groupRestrictionLabels } from '../utils/restrictionLabels';
import {
    shouldReverseComplementForDisplay,
    transformDirectionForDisplayStrand,
    transformRangeForDisplayStrand,
    type NucleotideDisplayStrand,
} from '../utils/nucleotides';
import { getPrimerRenderableSites } from '../utils/selectionActions';
import type {
    Feature,
    LabelRectangle,
    NickingMapAnnotation,
    Primer,
    Translation,
    VisibilityState,
} from './types';

export function isSeqVizRenderTarget(target: EventTarget | null): target is Element {
    return target instanceof Element
        && Boolean(target.closest('.la-vz-viewer-event-router'))
        && !target.closest('button, input, select, textarea, a, [contenteditable="true"], [role="dialog"], [data-seqviz-touch-control]');
}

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

export function getLinearBreakGeometry({ center, radius, size, centralIndex, sequenceLength, yDiff = 0 }: {
    center: { x: number; y: number };
    radius: number;
    size: { width: number; height: number };
    centralIndex: number;
    sequenceLength: number;
    yDiff?: number;
}) {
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
                const displayBoundary = shouldReverseComplementForDisplay(sourceDisplayStrand, resolvedDisplayStrand)
                    ? Math.max(0, Math.min(sequenceLength, sequenceLength - nick.boundary!))
                    : nick.boundary!;
                return {
                    name: group.name,
                    description: group.description,
                    start: displayBoundary,
                    end: Math.min(sequenceLength, displayBoundary + 1),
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

/**
 * Get color based on Tm value - green for optimal range
 */
export function getTmColor(tm?: number): string {
    if (!tm) return '#94a3b8';
    if (tm >= 55 && tm <= 65) return '#22c55e';
    if (tm >= 50 && tm < 55) return '#eab308';
    if (tm > 65 && tm <= 72) return '#f97316';
    return '#ef4444';
}

export function buildFeatureAnnotations(
    features: Feature[],
    sequenceLength: number,
    sourceDisplayStrand: NucleotideDisplayStrand,
    resolvedDisplayStrand: NucleotideDisplayStrand,
) {
    return features.filter(isSequenceAnnotation).flatMap((feature) => {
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
                color: feature.color || '#3b82f6',
                type: feature.type,
                id: segments.length > 1 ? `${feature.id}::segment:${index}` : feature.id,
            };
        });
    });
}

export function buildCombinedAnnotations({
    visibility,
    featureAnnotations,
    primers,
    circular,
    restrictionAnalysis,
    groupSameSiteLabels,
    selectedEnzymes,
    sequenceLength,
    sourceDisplayStrand,
    resolvedDisplayStrand,
}: {
    visibility: VisibilityState;
    featureAnnotations: ReturnType<typeof buildFeatureAnnotations>;
    primers?: Primer[];
    circular: boolean;
    restrictionAnalysis: RestrictionAnalysisBatch | null;
    groupSameSiteLabels: boolean;
    selectedEnzymes: string[];
    sequenceLength: number;
    sourceDisplayStrand: NucleotideDisplayStrand;
    resolvedDisplayStrand: NucleotideDisplayStrand;
}) {
    const result: Array<{
        name: string;
        start: number;
        end: number;
        direction: 1 | -1;
        color: string;
        type?: string;
        id?: string;
    }> = [];
    if (visibility.features) result.push(...featureAnnotations);
    if (visibility.primers && primers) {
        result.push(...primers.flatMap(p => getPrimerRenderableSites(p, sequenceLength, circular).map((site) => {
            const displayRange = transformRangeForDisplayStrand(site.start, site.end, sequenceLength, sourceDisplayStrand, resolvedDisplayStrand);
            return {
                name: p.tm ? `${p.name} (Tm: ${p.tm.toFixed(1)}°C)` : p.name,
                start: displayRange.start,
                end: displayRange.end,
                direction: transformDirectionForDisplayStrand(site.strand, sourceDisplayStrand, resolvedDisplayStrand),
                color: getTmColor(site.tm ?? p.tm),
                type: 'primer',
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
}

export function buildFilteredTranslations({
    translations,
    visible,
    visibleFrames,
    sequenceLength,
    sourceDisplayStrand,
    resolvedDisplayStrand,
}: {
    translations?: Translation[];
    visible: boolean;
    visibleFrames: Set<1 | 2 | 3 | -1 | -2 | -3>;
    sequenceLength: number;
    sourceDisplayStrand: NucleotideDisplayStrand;
    resolvedDisplayStrand: NucleotideDisplayStrand;
}) {
    if (!visible || !translations) return [];
    const frameFiltered = translations.filter(t => {
        const rawFrame = t.frame !== undefined
            ? Math.abs(t.frame)
            : t.strand === -1
                ? ((((sequenceLength - t.end) % 3) + 3) % 3) + 1
                : (t.start % 3) + 1;
        const baseFrame = (rawFrame >= 1 && rawFrame <= 3 ? rawFrame : 1) as 1 | 2 | 3;
        const combinedFrame = (t.strand === 1 ? baseFrame : -baseFrame) as 1 | 2 | 3 | -1 | -2 | -3;
        return visibleFrames.has(combinedFrame);
    });
    const translationSegments = (translation: Translation) => (
        translation.segments && translation.segments.length > 0
            ? translation.segments
            : [{ start: translation.start, end: translation.end }]
    );
    const translationLength = (translation: Translation) => (
        translation.length
        ?? translationSegments(translation).reduce((total, segment) => total + (segment.end - segment.start), 0)
    );
    const overlapLength = (left: Translation, right: Translation) => (
        translationSegments(left).reduce((total, leftSegment) => (
            total + translationSegments(right).reduce((subtotal, rightSegment) => (
                subtotal + Math.max(0, Math.min(leftSegment.end, rightSegment.end) - Math.max(leftSegment.start, rightSegment.start))
            ), 0)
        ), 0)
    );
    const sorted = [...frameFiltered].sort((a, b) => translationLength(b) - translationLength(a));
    const nonOverlapping: typeof sorted = [];
    for (const orf of sorted) {
        const overlaps = nonOverlapping.some(existing => {
            if (existing.strand !== orf.strand) return false;
            const overlapLen = overlapLength(existing, orf);
            if (overlapLen <= 0) return false;
            const shorterLen = Math.min(translationLength(existing), translationLength(orf));
            return (overlapLen / shorterLen) > 0.5;
        });
        if (!overlaps && nonOverlapping.length < 6) nonOverlapping.push(orf);
    }
    return nonOverlapping.flatMap((t, i) => (
        translationSegments(t).map((segment) => {
            const displayRange = transformRangeForDisplayStrand(segment.start, segment.end, sequenceLength, sourceDisplayStrand, resolvedDisplayStrand);
            return {
                name: `ORF ${i + 1}`,
                start: displayRange.start,
                end: displayRange.end,
                direction: transformDirectionForDisplayStrand(t.strand, sourceDisplayStrand, resolvedDisplayStrand),
            };
        })
    ));
}
