import { useCallback, useEffect, useMemo, useRef, useState, type MouseEvent as ReactMouseEvent, type RefObject } from 'react';
import type { ReferenceStructure } from '../../components/ReferenceSelector';
import {
    resolveStructureViewerFullscreenAnalyticsLayout,
    resolveStructureViewerLayout,
} from '../../components/structureViewerLayout.js';
import type { ReferenceDockMode, ReferenceWindowState } from './types';

export function useReferenceDock(
    containerRef: RefObject<HTMLDivElement | null>,
    viewerAreaRef: RefObject<HTMLDivElement | null>,
) {
    const [isFullscreen, setIsFullscreen] = useState(false);
    const [viewportWidth, setViewportWidth] = useState(() => (
        typeof window === 'undefined' ? 1280 : window.innerWidth
    ));
    const [viewportHeight, setViewportHeight] = useState(() => (
        typeof window === 'undefined' ? 720 : window.innerHeight
    ));
    // The molecular structure is the primary scientific result. Keep auxiliary
    // metric/export controls collapsed until the operator asks for them.
    const [metricWorkbenchOpen, setMetricWorkbenchOpen] = useState(false);
    const metricWorkbenchCurrent = useRef(metricWorkbenchOpen);
    useEffect(() => {
        metricWorkbenchCurrent.current = metricWorkbenchOpen;
    }, [metricWorkbenchOpen]);
    const metricWorkbenchBeforeFullscreen = useRef<boolean | null>(null);
    const [showReferenceDock, setShowReferenceDock] = useState(false);
    const [selectedReference, setSelectedReference] = useState<ReferenceStructure | null>(null);
    const [referenceDockMode, setReferenceDockMode] = useState<ReferenceDockMode>('selector');
    const [referenceWindow, setReferenceWindow] = useState<ReferenceWindowState>({
        x: 28,
        y: 64,
        width: 430,
        height: 320,
    });

    const referenceDragRef = useRef<{ pointerX: number; pointerY: number; startX: number; startY: number } | null>(null);
    const referenceResizeRef = useRef<{ pointerX: number; pointerY: number; startWidth: number; startHeight: number } | null>(null);

    useEffect(() => {
        if (typeof window === 'undefined') return undefined;
        const handleViewportResize = () => {
            setViewportWidth(window.innerWidth);
            setViewportHeight(window.innerHeight);
        };
        handleViewportResize();
        window.addEventListener('resize', handleViewportResize);
        return () => window.removeEventListener('resize', handleViewportResize);
    }, []);

    const viewerLayout = useMemo(() => resolveStructureViewerLayout({
        viewportWidth,
        isFullscreen,
    }), [viewportWidth, isFullscreen]);

    const fullscreenAnalyticsLayout = useMemo(() => resolveStructureViewerFullscreenAnalyticsLayout({
        viewportWidth,
        viewportHeight,
    }), [viewportWidth, viewportHeight]);

    const clampReferenceWindow = useCallback((next: ReferenceWindowState): ReferenceWindowState => {
        const bounds = viewerAreaRef.current?.getBoundingClientRect();
        if (!bounds) return next;
        const minWidth = 280;
        const minHeight = 180;
        const width = Math.min(Math.max(next.width, minWidth), Math.max(minWidth, bounds.width - 24));
        const height = Math.min(Math.max(next.height, minHeight), Math.max(minHeight, bounds.height - 24));
        const maxX = Math.max(12, bounds.width - width - 12);
        const maxY = Math.max(12, bounds.height - height - 12);
        return {
            width,
            height,
            x: Math.min(Math.max(next.x, 12), maxX),
            y: Math.min(Math.max(next.y, 12), maxY),
        };
    }, [viewerAreaRef]);

    const positionReferenceWindow = useCallback((mode: ReferenceDockMode) => {
        const bounds = viewerAreaRef.current?.getBoundingClientRect();
        if (!bounds) return;
        const width = mode === 'selector' ? 420 : 460;
        const height = mode === 'selector' ? 420 : 320;
        setReferenceWindow((current) => clampReferenceWindow({
            ...current,
            width,
            height,
            x: Math.max(12, bounds.width - width - 24),
            y: 64,
        }));
    }, [clampReferenceWindow, viewerAreaRef]);

    const toggleFullscreen = useCallback(() => {
        if (!containerRef.current) return;
        if (!document.fullscreenElement) {
            containerRef.current.requestFullscreen().catch((err) => {
                console.error('Failed to enter fullscreen:', err);
            });
        } else {
            document.exitFullscreen();
        }
    }, [containerRef]);

    useEffect(() => {
        const handleFullscreenChange = () => {
            const fullscreen = Boolean(containerRef.current && document.fullscreenElement === containerRef.current);
            setIsFullscreen(fullscreen);
            if (fullscreen && metricWorkbenchBeforeFullscreen.current === null) {
                metricWorkbenchBeforeFullscreen.current = metricWorkbenchCurrent.current;
                setMetricWorkbenchOpen(false);
            } else if (!fullscreen && metricWorkbenchBeforeFullscreen.current !== null) {
                setMetricWorkbenchOpen(metricWorkbenchBeforeFullscreen.current);
                metricWorkbenchBeforeFullscreen.current = null;
            }
        };
        document.addEventListener('fullscreenchange', handleFullscreenChange);
        return () => document.removeEventListener('fullscreenchange', handleFullscreenChange);
    }, [containerRef]);

    useEffect(() => {
        const handlePointerMove = (event: MouseEvent) => {
            if (referenceDragRef.current) {
                const drag = referenceDragRef.current;
                setReferenceWindow((current) => clampReferenceWindow({
                    ...current,
                    x: drag.startX + (event.clientX - drag.pointerX),
                    y: drag.startY + (event.clientY - drag.pointerY),
                }));
            } else if (referenceResizeRef.current) {
                const resize = referenceResizeRef.current;
                setReferenceWindow((current) => clampReferenceWindow({
                    ...current,
                    width: resize.startWidth + (event.clientX - resize.pointerX),
                    height: resize.startHeight + (event.clientY - resize.pointerY),
                }));
            }
        };
        const handlePointerUp = () => {
            referenceDragRef.current = null;
            referenceResizeRef.current = null;
        };
        window.addEventListener('mousemove', handlePointerMove);
        window.addEventListener('mouseup', handlePointerUp);
        return () => {
            window.removeEventListener('mousemove', handlePointerMove);
            window.removeEventListener('mouseup', handlePointerUp);
        };
    }, [clampReferenceWindow]);

    const openReferenceSelector = useCallback(() => {
        setReferenceDockMode('selector');
        setShowReferenceDock(true);
        requestAnimationFrame(() => positionReferenceWindow('selector'));
    }, [positionReferenceWindow]);

    const showSelectedReference = useCallback((reference: ReferenceStructure) => {
        setSelectedReference(reference);
        setReferenceDockMode('viewer');
        setShowReferenceDock(true);
        requestAnimationFrame(() => positionReferenceWindow('viewer'));
    }, [positionReferenceWindow]);

    const closeReferenceDock = useCallback(() => {
        setShowReferenceDock(false);
        setSelectedReference(null);
        setReferenceDockMode('selector');
    }, []);

    const startReferenceDrag = useCallback((event: ReactMouseEvent<HTMLDivElement>) => {
        event.preventDefault();
        referenceDragRef.current = {
            pointerX: event.clientX,
            pointerY: event.clientY,
            startX: referenceWindow.x,
            startY: referenceWindow.y,
        };
    }, [referenceWindow.x, referenceWindow.y]);

    const startReferenceResize = useCallback((event: ReactMouseEvent<HTMLButtonElement>) => {
        event.preventDefault();
        event.stopPropagation();
        referenceResizeRef.current = {
            pointerX: event.clientX,
            pointerY: event.clientY,
            startWidth: referenceWindow.width,
            startHeight: referenceWindow.height,
        };
    }, [referenceWindow.height, referenceWindow.width]);

    return {
        isFullscreen,
        viewportWidth,
        viewportHeight,
        metricWorkbenchOpen,
        setMetricWorkbenchOpen,
        showReferenceDock,
        setShowReferenceDock,
        selectedReference,
        setSelectedReference,
        referenceDockMode,
        setReferenceDockMode,
        referenceWindow,
        viewerLayout,
        fullscreenAnalyticsLayout,
        positionReferenceWindow,
        toggleFullscreen,
        openReferenceSelector,
        showSelectedReference,
        closeReferenceDock,
        startReferenceDrag,
        startReferenceResize,
    };
}
