import { useCallback, useEffect } from 'react';

import type { Job } from '../../../lib/api';
import { createAlignmentLocusSlice, describeNgsError } from '../../../lib/ngsAlignmentSession';
import {
    buildAlignmentTrackConfig,
    buildFullSourceCoverageTrackConfig,
    loadMissingTracksById,
    replaceAlignmentTrackTransactionally,
    resolveBrowserAlignmentTrackSource,
    resolveSessionAuxiliaryTracks,
} from '../../../lib/ngsAlignmentViewer';
import {
    applyIgvAlignmentOptionsToTrack,
    findIgvAlignmentTrack,
    resizeIgvAlignmentTrackToContainer,
    resolveIgvReadsTrackHeight,
} from './igvHelpers';
import { patchIgvRulerContrast } from './igvThemeStyles';
import type { IgvSessionState } from './useIgvSessionState';

export function useIgvTrackActions(igv: IgvSessionState, selectedJob: Job | null) {
    const {
        igvModalOpen, igvIsFullscreen, igvReady, igvLoading,
        igvReadsTrackLoaded, setIgvReadsTrackLoaded,
        igvReadsTrackLoading, setIgvReadsTrackLoading,
        igvLocusSliceLoading, setIgvLocusSliceLoading,
        igvAutoLoadAttempted, setIgvAutoLoadAttempted,
        igvAlignmentDisplayMode, igvAlignmentColorBy, igvAlignmentGroupBy,
        igvCurrentLocus, igvPresentation, setIgvLocusSlice,
        selectedAlignmentSession, browserAlignmentTrack, activeIgvSourceKey,
        igvContainerRef, igvBrowserRef, igvLoadTokenRef, selectedAlignmentSessionIdRef,
        igvLoadedSourceKeyRef, igvCurrentLocusRef, igvLocusSliceRef,
        igvPresentationRequestedRef, igvPresentationGenerationRef,
        igvLocusSliceGenerationRef, igvTrackOperationGenerationRef, igvTrackOperationActiveRef,
        setIgvError, setIgvAuxTrackFailures, cancelPreview,
    } = igv;

    const handleLoadIgvReadsTrack = useCallback(async () => {
        if (igvReadsTrackLoading || igvLocusSliceLoading || igvTrackOperationActiveRef.current) return;
        const browser = igvBrowserRef.current;
        if (!browser || typeof browser.loadTrack !== 'function'
            || typeof browser.findTracks !== 'function' || typeof browser.removeTrack !== 'function') {
            setIgvError('IGV browser is not ready yet.');
            return;
        }
        if (!browserAlignmentTrack) {
            setIgvError('A validated full, preview, or locus alignment track source is required.');
            return;
        }
        const operationGeneration = ++igvTrackOperationGenerationRef.current;
        igvTrackOperationActiveRef.current = true;
        setIgvReadsTrackLoading(true);
        setIgvError(null);
        setIgvAuxTrackFailures([]);
        const loadToken = igvLoadTokenRef.current;
        const sessionId = selectedAlignmentSession?.session_id || '';
        const isCurrentTrackLoad = () => (
            igvLoadTokenRef.current === loadToken
            && igvBrowserRef.current === browser
            && selectedAlignmentSessionIdRef.current === sessionId
            && igvTrackOperationGenerationRef.current === operationGeneration
        );
        const hadAlignmentTrack = (browser.findTracks(
            (track: UntypedApiValue) => track?.type === 'alignment',
        ) || []).length > 0;
        try {
            const auxiliaryTracks = [
                ...(igvPresentation ? [buildFullSourceCoverageTrackConfig(igvPresentation)] : []),
                ...resolveSessionAuxiliaryTracks(selectedAlignmentSession?.artifacts || {}),
            ];
            const auxiliaryTrackHeightPx = auxiliaryTracks.reduce((sum, track) => (
                sum + (typeof track.height === 'number' ? track.height : 0)
            ), 0);
            const readsTrackHeight = resolveIgvReadsTrackHeight(igvContainerRef.current, auxiliaryTrackHeightPx);
            const alignmentTrack = buildAlignmentTrackConfig(browserAlignmentTrack, readsTrackHeight, {
                displayMode: igvAlignmentDisplayMode,
                colorBy: igvAlignmentColorBy,
                groupBy: igvAlignmentGroupBy,
            });
            const loadedAlignmentTrack = await replaceAlignmentTrackTransactionally(
                browser,
                alignmentTrack,
                isCurrentTrackLoad,
            );
            if (loadedAlignmentTrack === null || !isCurrentTrackLoad()) return;
            applyIgvAlignmentOptionsToTrack(loadedAlignmentTrack, {
                displayMode: igvAlignmentDisplayMode,
                colorBy: igvAlignmentColorBy,
                groupBy: igvAlignmentGroupBy,
            });
            setIgvReadsTrackLoaded(true);
            await loadMissingTracksById(browser, auxiliaryTracks, isCurrentTrackLoad, (trackConfig, error) => {
                const label = typeof trackConfig.name === 'string' ? trackConfig.name : 'Optional track';
                const message = error instanceof Error ? error.message : String(error);
                setIgvAuxTrackFailures((current) => [...current, `${label}: ${message}`]);
            });
            if (!isCurrentTrackLoad()) return;
            patchIgvRulerContrast(browser);
            resizeIgvAlignmentTrackToContainer(browser, igvContainerRef.current);
            igvLoadedSourceKeyRef.current = activeIgvSourceKey;
        } catch (error) {
            const msg = error instanceof Error ? error.message : String(error);
            if (isCurrentTrackLoad()) {
                setIgvReadsTrackLoaded(hadAlignmentTrack);
                setIgvError(`Failed to load IGV tracks: ${msg}`);
            }
        } finally {
            if (igvTrackOperationGenerationRef.current === operationGeneration) {
                igvTrackOperationActiveRef.current = false;
                setIgvReadsTrackLoading(false);
            }
        }
    }, [
        igvReadsTrackLoading, igvLocusSliceLoading, browserAlignmentTrack, activeIgvSourceKey,
        selectedAlignmentSession, igvPresentation, igvAlignmentDisplayMode, igvAlignmentColorBy, igvAlignmentGroupBy,
        igvBrowserRef, igvContainerRef, igvLoadTokenRef, igvLoadedSourceKeyRef,
        igvTrackOperationActiveRef, igvTrackOperationGenerationRef, selectedAlignmentSessionIdRef,
        setIgvAuxTrackFailures, setIgvError, setIgvReadsTrackLoaded, setIgvReadsTrackLoading,
    ]);

    const handleLoadIgvLocusSlice = useCallback(async () => {
        const requestedLocus = igvCurrentLocusRef.current || igvCurrentLocus;
        if (igvLocusSliceLoading || igvReadsTrackLoading || igvTrackOperationActiveRef.current
            || !selectedJob || !selectedAlignmentSession?.ready || !requestedLocus) return;
        const alignment = selectedAlignmentSession.artifacts.alignment;
        const alignmentIndex = selectedAlignmentSession.artifacts.alignment_index;
        const browser = igvBrowserRef.current;
        if (!alignment || !alignmentIndex || !browser || typeof browser.loadTrack !== 'function'
            || typeof browser.findTracks !== 'function' || typeof browser.removeTrack !== 'function') {
            setIgvError('The authoritative locus and alignment browser must be ready before loading a bounded locus slice.');
            return;
        }
        const loadToken = igvLoadTokenRef.current;
        const sessionId = selectedAlignmentSession.session_id;
        const generation = ++igvLocusSliceGenerationRef.current;
        const operationGeneration = ++igvTrackOperationGenerationRef.current;
        igvTrackOperationActiveRef.current = true;
        cancelPreview();
        igvPresentationGenerationRef.current += 1;
        igvPresentationRequestedRef.current = true;
        const isCurrent = () => igvLocusSliceGenerationRef.current === generation
            && igvLoadTokenRef.current === loadToken && igvBrowserRef.current === browser
            && selectedAlignmentSessionIdRef.current === sessionId
            && igvTrackOperationGenerationRef.current === operationGeneration
            && igvCurrentLocusRef.current?.contig === requestedLocus.contig
            && igvCurrentLocusRef.current?.start === requestedLocus.start
            && igvCurrentLocusRef.current?.end === requestedLocus.end;
        setIgvLocusSliceLoading(true);
        setIgvError(null);
        try {
            const slice = await createAlignmentLocusSlice(selectedJob.id, sessionId, requestedLocus);
            if (!isCurrent()) return;
            const source = resolveBrowserAlignmentTrackSource({
                jobId: selectedJob.id, sessionId, alignmentUrl: alignment.url,
                alignmentIndexUrl: alignmentIndex.url, alignmentSizeBytes: alignment.size_bytes,
                locusSlice: slice,
            });
            if (!source) throw new Error('Locus slice did not resolve to a validated track source.');
            const loaded = await replaceAlignmentTrackTransactionally(browser, buildAlignmentTrackConfig(
                source,
                resolveIgvReadsTrackHeight(igvContainerRef.current),
                { displayMode: igvAlignmentDisplayMode, colorBy: igvAlignmentColorBy, groupBy: igvAlignmentGroupBy },
            ), isCurrent);
            if (loaded === null || !isCurrent()) return;
            applyIgvAlignmentOptionsToTrack(loaded, {
                displayMode: igvAlignmentDisplayMode, colorBy: igvAlignmentColorBy, groupBy: igvAlignmentGroupBy,
            });
            igvLocusSliceRef.current = slice;
            setIgvLocusSlice(slice);
            setIgvReadsTrackLoaded(true);
            resizeIgvAlignmentTrackToContainer(browser, igvContainerRef.current);
        } catch (reason) {
            if (isCurrent()) setIgvError(describeNgsError(reason, 'Bounded locus slice could not be loaded.').slice(0, 512));
        } finally {
            if (igvTrackOperationGenerationRef.current === operationGeneration) {
                igvTrackOperationActiveRef.current = false;
                setIgvLocusSliceLoading(false);
            }
        }
    }, [
        cancelPreview, igvAlignmentColorBy, igvAlignmentDisplayMode, igvAlignmentGroupBy, igvCurrentLocus,
        igvLocusSliceLoading, igvReadsTrackLoading, selectedAlignmentSession, selectedJob,
        igvBrowserRef, igvContainerRef, igvCurrentLocusRef, igvLoadTokenRef, igvLocusSliceGenerationRef,
        igvLocusSliceRef, igvPresentationGenerationRef, igvPresentationRequestedRef,
        igvTrackOperationActiveRef, igvTrackOperationGenerationRef, selectedAlignmentSessionIdRef,
        setIgvError, setIgvLocusSlice, setIgvLocusSliceLoading, setIgvReadsTrackLoaded,
    ]);

    useEffect(() => {
        if (!igvModalOpen || !igvReadsTrackLoaded || igvReadsTrackLoading) return;
        const browser = igvBrowserRef.current;
        const alignmentTrack = findIgvAlignmentTrack(browser);
        if (!alignmentTrack) return;
        applyIgvAlignmentOptionsToTrack(alignmentTrack, {
            displayMode: igvAlignmentDisplayMode,
            colorBy: igvAlignmentColorBy,
            groupBy: igvAlignmentGroupBy,
        });
        resizeIgvAlignmentTrackToContainer(browser, igvContainerRef.current);
        patchIgvRulerContrast(browser);
    }, [igvModalOpen, igvReadsTrackLoaded, igvReadsTrackLoading, igvAlignmentDisplayMode, igvAlignmentColorBy, igvAlignmentGroupBy, igvBrowserRef, igvContainerRef]);

    useEffect(() => {
        if (!igvModalOpen || !igvReadsTrackLoaded) return;
        const browser = igvBrowserRef.current;
        if (!browser) return;
        let frameHandle = 0;
        const applyResize = () => {
            if (frameHandle) window.cancelAnimationFrame(frameHandle);
            frameHandle = window.requestAnimationFrame(() => {
                resizeIgvAlignmentTrackToContainer(browser, igvContainerRef.current);
                patchIgvRulerContrast(browser);
            });
        };
        applyResize();
        window.addEventListener('resize', applyResize);
        return () => {
            window.removeEventListener('resize', applyResize);
            if (frameHandle) window.cancelAnimationFrame(frameHandle);
        };
    }, [igvModalOpen, igvReadsTrackLoaded, igvIsFullscreen, igvBrowserRef, igvContainerRef]);

    useEffect(() => {
        if (!igvModalOpen || !igvReady || igvLoading || !browserAlignmentTrack
            || igvReadsTrackLoading || igvReadsTrackLoaded || igvAutoLoadAttempted || !igvBrowserRef.current) return;
        if (browserAlignmentTrack.kind === 'full' && !igv.igvAlignmentLoadDisposition.autoLoad) return;
        setIgvAutoLoadAttempted(true);
        void handleLoadIgvReadsTrack();
    }, [igvModalOpen, igvReady, igvLoading, browserAlignmentTrack, igv.igvAlignmentLoadDisposition.autoLoad, igvReadsTrackLoading, igvReadsTrackLoaded, igvAutoLoadAttempted, handleLoadIgvReadsTrack, igvBrowserRef, setIgvAutoLoadAttempted]);

    useEffect(() => {
        if (!igvModalOpen || !igvReady || !igvReadsTrackLoaded || igvReadsTrackLoading
            || !activeIgvSourceKey || igvLoadedSourceKeyRef.current === activeIgvSourceKey) return;
        void handleLoadIgvReadsTrack();
    }, [igvModalOpen, igvReady, igvReadsTrackLoaded, igvReadsTrackLoading, activeIgvSourceKey, handleLoadIgvReadsTrack, igvLoadedSourceKeyRef]);

    return { handleLoadIgvReadsTrack, handleLoadIgvLocusSlice };
}
