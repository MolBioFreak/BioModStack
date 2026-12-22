import {
    useCallback,
    useEffect,
    useMemo,
    useRef,
    useState,
    type MouseEvent as ReactMouseEvent,
    type PointerEvent as ReactPointerEvent,
    type RefObject,
} from 'react';
import type { SeqVizProps } from 'seqviz';
import { groupRestrictionLabels } from '../utils/restrictionLabels';
import {
    getSeqVizTouchRotationWheelDelta,
    installSeqVizTouchBridge,
    shouldEnableSeqVizTouchBridge,
} from '../utils/seqVizTouch';
import { useSequencePalette } from '../useSequencePalette';
import { applyCircularMapSettings } from '../circularMapGeometry';
import { DEFAULT_MAP_SETTINGS } from '../mapSettings';
import {
    displayStrandForMoleculeOrientation,
    sequenceForDisplayStrand,
    shouldReverseComplementForDisplay,
    transformRangeForDisplayStrand,
} from '../utils/nucleotides';
import { getSelectionRanges, mapSeqVizSelectionToSource } from '../utils/selectionActions';
import {
    buildCombinedAnnotations,
    buildFeatureAnnotations,
    buildFilteredTranslations,
    buildNickingMapAnnotations,
    getNickingMarkerGeometry,
    isSeqVizRenderTarget,
    resolveNickingLabelCollisionOffset,
} from './geometry';
import type { LabelRectangle, SelectionInfo, SequenceViewerProps } from './types';

type SeqVizSelectionArg = Parameters<NonNullable<SeqVizProps['onSelection']>>[0];

export function useSequenceViewerController(
    {
        sequenceData,
        visibility,
        selectedEnzymes = [],
        restrictionAnalysis = null,
        groupSameSiteLabels = true,
        selection,
        onSelection,
        highlightedRegions,
        viewMode,
        colorPalette = 'classic',
        visibleFrames = new Set([1]),
        activeDisplayStrand,
        mapSettings = DEFAULT_MAP_SETTINGS,
    }: SequenceViewerProps,
    viewerRef: RefObject<HTMLDivElement | null>,
    nickingOverlayRef: RefObject<SVGSVGElement | null>,
) {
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

    const featureAnnotations = useMemo(() => buildFeatureAnnotations(
        sequenceData.features, sequenceLength, sourceDisplayStrand, resolvedDisplayStrand,
    ), [resolvedDisplayStrand, sequenceData.features, sequenceLength, sourceDisplayStrand]);

    const annotations = useMemo(() => buildCombinedAnnotations({
        visibility,
        featureAnnotations,
        primers: sequenceData.primers,
        circular: sequenceData.circular,
        restrictionAnalysis,
        groupSameSiteLabels,
        selectedEnzymes,
        sequenceLength,
        sourceDisplayStrand,
        resolvedDisplayStrand,
    }), [featureAnnotations, groupSameSiteLabels, resolvedDisplayStrand, restrictionAnalysis, selectedEnzymes, sequenceData.circular, sequenceData.primers, sequenceLength, sourceDisplayStrand, visibility]);

    const translations = useMemo(() => buildFilteredTranslations({
        translations: sequenceData.translations,
        visible: visibility.translations,
        visibleFrames,
        sequenceLength,
        sourceDisplayStrand,
        resolvedDisplayStrand,
    }), [resolvedDisplayStrand, sequenceData.translations, sequenceLength, sourceDisplayStrand, visibility.translations, visibleFrames]);

    const displaySequence = useMemo(() => {
        if (sequenceData.sequenceType === 'protein') return sequenceData.sequence;
        return sequenceForDisplayStrand(sequenceData.sequence, nucleotideSequenceType, sourceDisplayStrand, resolvedDisplayStrand);
    }, [nucleotideSequenceType, resolvedDisplayStrand, sequenceData.sequence, sequenceData.sequenceType, sourceDisplayStrand]);

    const previousSelectionRef = useRef<SelectionInfo | null | undefined>(selection);
    const selectionPointerButtonRef = useRef<number | null>(null);
    const mouseSelectionActiveRef = useRef(false);
    const pendingPointerSelectionRef = useRef<SelectionInfo | null>(null);
    const selectionCommitFrameRef = useRef<number | null>(null);
    const [selectionResetVersion, setSelectionResetVersion] = useState(0);
    const [circularCentralIndex, setCircularCentralIndex] = useState(0);
    const [viewerSize, setViewerSize] = useState({ width: 0, height: 0 });
    const [nickingLabelOffsets, setNickingLabelOffsets] = useState<Record<string, { x: number; y: number }>>({});
    const nickingLabelOffsetsRef = useRef(nickingLabelOffsets);
    nickingLabelOffsetsRef.current = nickingLabelOffsets;
    const sequenceEditCounterRef = useRef(0);
    const previousDisplaySequenceRef = useRef(displaySequence);
    if (previousDisplaySequenceRef.current !== displaySequence) {
        previousDisplaySequenceRef.current = displaySequence;
        sequenceEditCounterRef.current += 1;
    }
    const sequenceEditCounter = sequenceEditCounterRef.current;
    const activePaletteColors = useSequencePalette(colorPalette) as Record<string, string>;

    const displayHighlightedRegions = useMemo(() => {
        if (!highlightedRegions || highlightedRegions.length === 0) return highlightedRegions;
        return highlightedRegions.map((region) => {
            const displayRange = transformRangeForDisplayStrand(region.start, region.end, sequenceLength, sourceDisplayStrand, resolvedDisplayStrand);
            return { ...region, start: displayRange.start, end: displayRange.end };
        });
    }, [highlightedRegions, resolvedDisplayStrand, sequenceLength, sourceDisplayStrand]);

    const durableSelectionHighlights = useMemo(() => (
        getSelectionRanges(selection, sequenceLength, sequenceData.circular).map((range) => {
            const displayRange = transformRangeForDisplayStrand(range.start, range.end, sequenceLength, sourceDisplayStrand, resolvedDisplayStrand);
            return { start: displayRange.start, end: displayRange.end, color: '#22d3ee' };
        })
    ), [resolvedDisplayStrand, selection, sequenceData.circular, sequenceLength, sourceDisplayStrand]);

    const mergedHighlightedRegions = useMemo(
        () => [...(displayHighlightedRegions || []), ...durableSelectionHighlights],
        [displayHighlightedRegions, durableSelectionHighlights],
    );

    const touchBridgeEnabled = useMemo(() => {
        if (typeof navigator === 'undefined') return false;
        const coarsePointer = typeof window !== 'undefined'
            && typeof window.matchMedia === 'function'
            && window.matchMedia('(pointer: coarse)').matches;
        return shouldEnableSeqVizTouchBridge({ maxTouchPoints: navigator.maxTouchPoints, coarsePointer });
    }, []);

    const resolvedViewerMode = viewMode || 'both';
    const seqVizSeqType: 'aa' | 'dna' | 'rna' = normalizedSequenceType === 'protein' ? 'aa' : nucleotideSequenceType;
    const viewerSequenceKey = useMemo(() => {
        const head = displaySequence.slice(0, 24);
        const tail = displaySequence.slice(-24);
        const topology = sequenceData.circular ? 'circular' : 'linear';
        const viewerStrand = `${sourceDisplayStrand}->${resolvedDisplayStrand}`;
        return `${sequenceData.name}:${sequenceData.sequenceType}:${sequenceData.moleculeLabel || ''}:${topology}:${viewerStrand}:${displaySequence.length}:${sequenceEditCounter}:${head}:${tail}:${resolvedViewerMode}:${colorPalette}`;
    }, [colorPalette, displaySequence, resolvedDisplayStrand, resolvedViewerMode, sequenceData.circular, sequenceData.moleculeLabel, sequenceData.name, sequenceData.sequenceType, sequenceEditCounter, sourceDisplayStrand]);

    const showTouchRotationControls = touchBridgeEnabled && sequenceData.circular && resolvedViewerMode !== 'linear';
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
        return () => { observer?.disconnect(); window.removeEventListener('resize', measure); };
    }, [resolvedViewerMode, viewerRef]);

    useEffect(() => {
        const viewer = viewerRef.current;
        const overlay = nickingOverlayRef.current;
        const priorOffsets = nickingLabelOffsetsRef.current;
        if (!viewer || !overlay || nickingMapMarkers.length === 0 || sequenceLength === 0 || resolvedViewerMode === 'linear') {
            if (Object.keys(priorOffsets).length > 0) setNickingLabelOffsets({});
            return undefined;
        }
        const frame = window.requestAnimationFrame(() => {
            const latestPriorOffsets = nickingLabelOffsetsRef.current;
            const viewerBounds = viewer.getBoundingClientRect();
            const obstacles: LabelRectangle[] = [...viewer.querySelectorAll<SVGTextElement>('svg text')]
                .filter((text) => !overlay.contains(text))
                .map((text) => text.getBoundingClientRect())
                .filter((bounds) => bounds.width > 0 && bounds.height > 0)
                .map((bounds) => ({ x: bounds.x - viewerBounds.x, y: bounds.y - viewerBounds.y, width: bounds.width, height: bounds.height }));
            const nextOffsets: Record<string, { x: number; y: number }> = {};
            [...overlay.querySelectorAll<SVGGElement>('g[data-nick-key]')].forEach((group) => {
                const key = group.dataset.nickKey;
                const markerIndex = Number(group.dataset.nickIndex);
                const marker = nickingMapMarkers[markerIndex];
                const text = group.querySelector<SVGTextElement>('text');
                if (!key || !marker || !text) return;
                const currentOffset = latestPriorOffsets[key] || { x: 0, y: 0 };
                const bounds = text.getBoundingClientRect();
                const label = { x: bounds.x - viewerBounds.x - currentOffset.x, y: bounds.y - viewerBounds.y - currentOffset.y, width: bounds.width, height: bounds.height };
                const radians = ((marker.start - circularCentralIndex) / sequenceLength) * Math.PI * 2 - Math.PI / 2;
                const tangent = { x: -Math.sin(radians), y: Math.cos(radians) };
                const radialSign = marker.direction === 1 ? 1 : -1;
                const radial = { x: Math.cos(radians) * radialSign, y: Math.sin(radians) * radialSign };
                const geometry = getNickingMarkerGeometry({ position: marker.start, direction: marker.direction, sequenceLength, centralIndex: circularCentralIndex, width: viewerSize.width, height: viewerSize.height, viewerMode: resolvedViewerMode });
                const offset = resolveNickingLabelCollisionOffset({
                    label, obstacles, tangent, radial, bounds: viewerSize,
                    acceptOffset: (candidate) => {
                        const radius = Math.hypot(geometry.textX + candidate.x - geometry.centerX, geometry.textY + candidate.y - geometry.centerY);
                        return marker.direction === 1 ? radius >= geometry.plasmidRadius + 8 : radius <= geometry.plasmidRadius - 8;
                    },
                });
                nextOffsets[key] = offset;
                obstacles.push({ ...label, x: label.x + offset.x, y: label.y + offset.y });
            });
            const keys = Object.keys(nextOffsets);
            const unchanged = keys.length === Object.keys(latestPriorOffsets).length
                && keys.every((key) => nextOffsets[key].x === latestPriorOffsets[key]?.x && nextOffsets[key].y === latestPriorOffsets[key]?.y);
            if (!unchanged) setNickingLabelOffsets(nextOffsets);
        });
        return () => window.cancelAnimationFrame(frame);
    }, [circularCentralIndex, nickingMapMarkers, nickingOverlayRef, resolvedViewerMode, sequenceLength, viewerRef, viewerSize]);

    useEffect(() => { setCircularCentralIndex(0); }, [viewerSequenceKey]);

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
        if (pendingSelection) onSelection?.(pendingSelection);
    }, [onSelection]);

    const finishPointerSelection = useCallback(() => {
        if (selectionPointerButtonRef.current !== 0) return;
        if (selectionCommitFrameRef.current !== null) window.cancelAnimationFrame(selectionCommitFrameRef.current);
        selectionCommitFrameRef.current = window.requestAnimationFrame(() => {
            flushPendingPointerSelection();
            selectionPointerButtonRef.current = null;
        });
    }, [flushPendingPointerSelection]);

    const cancelPointerSelection = useCallback(() => {
        if (mouseSelectionActiveRef.current) {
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
        const finishMouseSelection = () => { mouseSelectionActiveRef.current = false; finishPointerSelection(); };
        window.addEventListener('mouseup', finishMouseSelection, true);
        window.addEventListener('pointerup', finishPointerSelection, true);
        window.addEventListener('pointercancel', cancelPointerSelection, true);
        window.addEventListener('blur', cancelPointerSelection);
        return () => {
            window.removeEventListener('mouseup', finishMouseSelection, true);
            window.removeEventListener('pointerup', finishPointerSelection, true);
            window.removeEventListener('pointercancel', cancelPointerSelection, true);
            window.removeEventListener('blur', cancelPointerSelection);
            if (selectionCommitFrameRef.current !== null) window.cancelAnimationFrame(selectionCommitFrameRef.current);
        };
    }, [cancelPointerSelection, finishPointerSelection]);

    useEffect(() => {
        if (!touchBridgeEnabled || !viewerRef.current) return undefined;
        return installSeqVizTouchBridge(viewerRef.current);
    }, [touchBridgeEnabled, viewerRef]);

    useEffect(() => {
        if (previousSelectionRef.current && !selection) setSelectionResetVersion((current) => current + 1);
        previousSelectionRef.current = selection;
    }, [selection]);

    const handleRotatePlasmid = (direction: 'left' | 'right') => {
        const circularViewer = viewerRef.current?.querySelector<HTMLElement>('.la-vz-viewer-circular');
        if (!circularViewer) return;
        circularViewer.dispatchEvent(new WheelEvent('wheel', { bubbles: true, cancelable: true, deltaY: getSeqVizTouchRotationWheelDelta(direction) }));
    };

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
            try { applyCircularMapSettings(svg, mapSettings); } finally { observe(); }
        };
        function observe() {
            observer?.observe(viewer!, { subtree: true, childList: true, attributes: true, attributeFilter: ['d', 'transform', 'startOffset'] });
        }
        function schedule() {
            if (!frame) frame = window.requestAnimationFrame(apply);
        }
        schedule();
        observe();
        return () => { observer?.disconnect(); if (frame) window.cancelAnimationFrame(frame); };
    }, [mapSettings, resolvedViewerMode, viewerRef, viewerSequenceKey, viewerSize.width, viewerSize.height]);

    const handlePointerDownCapture = (event: ReactPointerEvent<HTMLDivElement>) => {
        if (event.target instanceof Element && event.target.closest('[data-restriction-label-details]')) return;
        if (selectionCommitFrameRef.current !== null) {
            window.cancelAnimationFrame(selectionCommitFrameRef.current);
            flushPendingPointerSelection();
        }
        selectionPointerButtonRef.current = event.button;
        if (event.button === 0) pendingPointerSelectionRef.current = null;
    };

    const handleMouseDownCapture = (event: ReactMouseEvent<HTMLDivElement>) => {
        if (!(event.target instanceof Element) || event.target.closest('[data-restriction-label-details]')) return;
        restrictionAnnotationPointerRef.current = event.target.closest('[id]')?.id ?? null;
        if (event.button !== 0 || event.ctrlKey || !isSeqVizRenderTarget(event.target)) return;
        event.preventDefault();
        event.target.closest<HTMLElement>('.la-vz-viewer-event-router')?.focus({ preventScroll: true });
        if (selectionCommitFrameRef.current !== null) {
            window.cancelAnimationFrame(selectionCommitFrameRef.current);
            flushPendingPointerSelection();
        }
        selectionPointerButtonRef.current = 0;
        pendingPointerSelectionRef.current = null;
        mouseSelectionActiveRef.current = true;
    };

    const handleMouseMoveCapture = (event: ReactMouseEvent<HTMLDivElement>) => {
        if (mouseSelectionActiveRef.current && (event.buttons & 1) === 0) {
            mouseSelectionActiveRef.current = false;
            document.dispatchEvent(new MouseEvent('mouseup', { bubbles: true, button: 0, buttons: 0 }));
        }
    };

    const handleSeqVizSelection = (sel: SeqVizSelectionArg) => {
        setSelectedRestrictionLabel(sel?.type === 'ANNOTATION' ? sel.id ?? restrictionAnnotationPointerRef.current : null);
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
                if (selectionPointerButtonRef.current === 0) pendingPointerSelectionRef.current = sourceSelection;
                else onSelection(sourceSelection);
            }
        }
    };

    const handleCloseRestrictionDetails = () => {
        setSelectedRestrictionLabel(null);
        viewerRef.current?.focus();
    };

    return {
        sequenceLength, openRestrictionGroup, annotations, translations, displaySequence,
        selectionResetVersion, circularCentralIndex, viewerSize,
        nickingLabelOffsets, activePaletteColors, mergedHighlightedRegions, resolvedViewerMode,
        seqVizSeqType, viewerSequenceKey, showTouchRotationControls, nickingMapMarkers, mapSettings,
        trackCircularRotation, finishPointerSelection, cancelPointerSelection, handleRotatePlasmid,
        handlePointerDownCapture, handleMouseDownCapture, handleMouseMoveCapture,
        handleSeqVizSelection, handleCloseRestrictionDetails,
    };
}
