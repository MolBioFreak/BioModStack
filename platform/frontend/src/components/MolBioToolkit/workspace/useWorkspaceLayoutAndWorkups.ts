import { useCallback, useEffect, useMemo, useRef, useState, type PointerEvent as ReactPointerEvent } from 'react';
import { useInfiniteQuery, useQuery } from '@tanstack/react-query';
import { fetchPrimerTmOptions, type PrimerTmSettings } from '../../../lib/api';
import { parseMobileMolBioWorkups, type MobileMolBioWorkupStatus } from '../MobileMolBioWorkspace';
import { useMolBioBodyScrollLock } from '../useMolBioBodyScrollLock';
import type { ActivePanel, SequenceData } from '../types';
import {
    detectMolBioCordovaShell,
    detectMolBioPrimaryCoarsePointer,
    resolveMolBioMobileBackAction,
    shouldUseMolBioMobileLayout,
    type MolBioMobileSurface,
} from '../utils/mobileLayout';
import {
    MOLBIO_LIBRARY_PANEL_DEFAULT_WIDTH,
    clampMolBioPanelWidth,
    getDefaultMolBioToolPanelWidth,
    resolveMolBioViewerLayout,
    shouldCollapseMolBioPanelsForViewport,
} from '../utils/viewerLayout';
import { DEFAULT_DNA_TM_SETTINGS, type ResizeHandleSide } from './workspaceHelpers';

interface UseWorkspaceLayoutAndWorkupsArgs {
    activeWorkspaceId: string;
    activePanel: ActivePanel;
    selectedSequenceId: string | null;
    sequenceData: SequenceData;
    setWorkspaceRestoreNotice: (notice: string | null) => void;
}

export function useWorkspaceLayoutAndWorkups({
    activeWorkspaceId,
    activePanel,
    selectedSequenceId,
    sequenceData,
    setWorkspaceRestoreNotice,
}: UseWorkspaceLayoutAndWorkupsArgs) {
    const initialViewportWidth = typeof window === 'undefined' ? 1440 : window.innerWidth;
    const initialViewportHeight = typeof window === 'undefined' ? 900 : window.innerHeight;

    const [isViewerFullscreen, setIsViewerFullscreen] = useState(false);
    const [isLibraryPanelCollapsed, setIsLibraryPanelCollapsed] = useState(() => shouldCollapseMolBioPanelsForViewport(initialViewportWidth));
    const [isToolPanelCollapsed, setIsToolPanelCollapsed] = useState(() => shouldCollapseMolBioPanelsForViewport(initialViewportWidth));
    const [viewportWidth, setViewportWidth] = useState(initialViewportWidth);
    const [viewportHeight, setViewportHeight] = useState(initialViewportHeight);
    const [mobileSurface, setMobileSurface] = useState<MolBioMobileSurface>('map');
    const [mobileConstructPickerOpen, setMobileConstructPickerOpen] = useState(false);
    const [leftPanelWidth, setLeftPanelWidth] = useState(MOLBIO_LIBRARY_PANEL_DEFAULT_WIDTH);
    const [rightPanelWidth, setRightPanelWidth] = useState(() => getDefaultMolBioToolPanelWidth('view'));
    const [showGCTrack, setShowGCTrack] = useState(false);
    const [primerTmSettings, setPrimerTmSettings] = useState<PrimerTmSettings>(DEFAULT_DNA_TM_SETTINGS);
    const resizeStateRef = useRef<{ side: ResizeHandleSide; pointerX: number; startWidth: number } | null>(null);

    const isCordovaMolBioShell = useMemo(
        () => detectMolBioCordovaShell(typeof window === 'undefined' ? null : window),
        [],
    );
    const coarsePointer = detectMolBioPrimaryCoarsePointer(typeof window === 'undefined' ? null : window);
    const isMobileMolBio = shouldUseMolBioMobileLayout({
        cordovaShell: isCordovaMolBioShell,
        coarsePointer,
        viewportWidth,
        viewportHeight,
    });

    useMolBioBodyScrollLock(isViewerFullscreen, isMobileMolBio);

    const ngsWorkupQuery = useInfiniteQuery({
        queryKey: ['molbio-workups', activeWorkspaceId, selectedSequenceId],
        enabled: Boolean(selectedSequenceId) && !isViewerFullscreen,
        initialPageParam: 0,
        queryFn: async ({ pageParam, signal }) => {
            const response = await fetch(`/api/molbio/sequences/${encodeURIComponent(selectedSequenceId!)}/ngs-workup?limit=50&offset=${pageParam}`, { signal });
            if (!response.ok) throw new Error(`QC workup request failed with HTTP ${response.status}.`);
            const payload = await response.json();
            const workups = parseMobileMolBioWorkups(payload);
            if (!workups || payload.sequence_id !== selectedSequenceId) {
                throw new Error('QC workup response is malformed or belongs to another sequence.');
            }
            if (typeof payload.has_more !== 'boolean' || (payload.has_more && (!Number.isInteger(payload.next_offset) || payload.next_offset <= pageParam))) {
                throw new Error('QC workup response has no usable continuation.');
            }
            return { workups, nextOffset: payload.has_more ? payload.next_offset as number : null };
        },
        getNextPageParam: (page) => page.nextOffset ?? undefined,
        staleTime: Infinity,
        retry: false,
        refetchOnWindowFocus: false,
    });
    const ngsWorkups = ngsWorkupQuery.data?.pages.flatMap((page) => page.workups) ?? [];
    const ngsWorkupStatus: MobileMolBioWorkupStatus = !selectedSequenceId
        ? 'idle'
        : ngsWorkupQuery.isPending
            ? 'loading'
            : ngsWorkupQuery.isError && ngsWorkups.length === 0
                ? 'unavailable'
                : 'ready';

    const primerTmOptionsQuery = useQuery({
        queryKey: ['molbio-primer-tm-options'],
        queryFn: async ({ signal }) => (await fetchPrimerTmOptions(signal)).data,
        staleTime: 300_000,
        refetchOnWindowFocus: false,
        refetchOnReconnect: false,
    });
    const primerTmOptions = primerTmOptionsQuery.data ?? null;

    const viewerLayout = useMemo(() => resolveMolBioViewerLayout({
        activePanel,
        viewportWidth,
        leftPanelWidth,
        rightPanelWidth,
        isViewerFullscreen,
        isLibraryPanelCollapsed,
        isToolPanelCollapsed,
    }), [activePanel, isLibraryPanelCollapsed, isToolPanelCollapsed, isViewerFullscreen, leftPanelWidth, rightPanelWidth, viewportWidth]);

    useEffect(() => {
        if (primerTmOptionsQuery.error) setWorkspaceRestoreNotice('Primer Tm options unavailable. Reload to retry.');
    }, [primerTmOptionsQuery.error, setWorkspaceRestoreNotice]);

    useEffect(() => {
        if (!primerTmOptions) return;
        const preferredSequenceType = sequenceData.sequenceType === 'rna' ? 'rna' : 'dna';
        const supported = primerTmOptions.algorithms.some(
            (option) => option.id === primerTmSettings.algorithm && option.sequence_types.includes(preferredSequenceType),
        );
        if (!supported) setPrimerTmSettings(primerTmOptions.defaults[preferredSequenceType]);
    }, [primerTmOptions, primerTmSettings.algorithm, sequenceData.sequenceType]);

    useEffect(() => {
        const handleWindowResize = () => {
            setViewportWidth(window.innerWidth);
            setViewportHeight(window.innerHeight);
            if (shouldCollapseMolBioPanelsForViewport(window.innerWidth)) {
                setIsLibraryPanelCollapsed(true);
                setIsToolPanelCollapsed(true);
            }
        };
        handleWindowResize();
        window.addEventListener('resize', handleWindowResize);
        return () => window.removeEventListener('resize', handleWindowResize);
    }, []);

    useEffect(() => {
        if (!isViewerFullscreen) return undefined;
        const handleKeyDown = (event: KeyboardEvent) => {
            if (event.key === 'Escape') setIsViewerFullscreen(false);
        };
        window.addEventListener('keydown', handleKeyDown);
        return () => window.removeEventListener('keydown', handleKeyDown);
    }, [isViewerFullscreen]);

    const handleMobileBack = useCallback(() => {
        if (isViewerFullscreen) { setIsViewerFullscreen(false); return; }
        const action = resolveMolBioMobileBackAction({
            constructPickerOpen: mobileConstructPickerOpen,
            hasSequence: Boolean(sequenceData.sequence),
            surface: mobileSurface,
        });
        if (action === 'close-constructs') { setMobileConstructPickerOpen(false); return; }
        if (action === 'show-map') { setMobileSurface('map'); return; }
        window.history.back();
    }, [isViewerFullscreen, mobileConstructPickerOpen, mobileSurface, sequenceData.sequence]);

    useEffect(() => {
        if (!isMobileMolBio && !isViewerFullscreen) return undefined;
        const handleAndroidBack = (event: Event) => {
            event.preventDefault();
            handleMobileBack();
        };
        document.addEventListener('backbutton', handleAndroidBack);
        return () => document.removeEventListener('backbutton', handleAndroidBack);
    }, [handleMobileBack, isMobileMolBio, isViewerFullscreen]);

    useEffect(() => {
        if (isMobileMolBio) setIsViewerFullscreen(false);
    }, [isMobileMolBio]);

    useEffect(() => {
        const handlePointerMove = (event: PointerEvent) => {
            const resizeState = resizeStateRef.current;
            if (!resizeState) return;
            if (resizeState.side === 'left') {
                setLeftPanelWidth(clampMolBioPanelWidth(
                    resizeState.startWidth + (event.clientX - resizeState.pointerX),
                    viewerLayout.leftPanelBounds,
                ));
                return;
            }
            setRightPanelWidth(clampMolBioPanelWidth(
                resizeState.startWidth - (event.clientX - resizeState.pointerX),
                viewerLayout.rightPanelBounds,
            ));
        };
        const stopResize = () => { resizeStateRef.current = null; };
        window.addEventListener('pointermove', handlePointerMove);
        window.addEventListener('pointerup', stopResize);
        window.addEventListener('pointercancel', stopResize);
        return () => {
            window.removeEventListener('pointermove', handlePointerMove);
            window.removeEventListener('pointerup', stopResize);
            window.removeEventListener('pointercancel', stopResize);
        };
    }, [viewerLayout.leftPanelBounds, viewerLayout.rightPanelBounds]);

    const startPanelResize = useCallback((side: ResizeHandleSide) => (event: ReactPointerEvent<HTMLButtonElement>) => {
        event.preventDefault();
        event.currentTarget.setPointerCapture(event.pointerId);
        resizeStateRef.current = {
            side,
            pointerX: event.clientX,
            startWidth: side === 'left' ? viewerLayout.leftPanelWidth : viewerLayout.rightPanelWidth,
        };
    }, [viewerLayout.leftPanelWidth, viewerLayout.rightPanelWidth]);

    const toggleViewerFullscreen = useCallback(() => setIsViewerFullscreen((current) => !current), []);
    const toggleLibraryPanel = useCallback(() => {
        setIsLibraryPanelCollapsed((current) => !current);
        if (viewerLayout.overlayPanels) setIsToolPanelCollapsed(true);
    }, [viewerLayout.overlayPanels]);
    const toggleToolPanel = useCallback(() => {
        setIsToolPanelCollapsed((current) => !current);
        if (viewerLayout.overlayPanels) setIsLibraryPanelCollapsed(true);
    }, [viewerLayout.overlayPanels]);
    const handleMobileSequenceActivated = useCallback((surface: MolBioMobileSurface) => {
        setMobileConstructPickerOpen(false);
        setMobileSurface(surface);
    }, []);

    return {
        isViewerFullscreen, setIsViewerFullscreen, toggleViewerFullscreen,
        isLibraryPanelCollapsed, isToolPanelCollapsed, toggleLibraryPanel, toggleToolPanel,
        viewportWidth, viewportHeight, isMobileMolBio,
        mobileSurface, setMobileSurface, mobileConstructPickerOpen, setMobileConstructPickerOpen,
        handleMobileBack, handleMobileSequenceActivated,
        viewerLayout, startPanelResize,
        showGCTrack, setShowGCTrack,
        primerTmOptions, primerTmSettings, setPrimerTmSettings,
        ngsWorkupQuery, ngsWorkups, ngsWorkupStatus,
    };
}
