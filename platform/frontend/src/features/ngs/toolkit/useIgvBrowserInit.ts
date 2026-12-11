import { useEffect, useLayoutEffect, useRef } from 'react';

import type { Job } from '../../../lib/api';
import {
    describeNgsError,
    fetchAlignmentPresentation,
    fetchAlignmentRead,
} from '../../../lib/ngsAlignmentSession';
import {
    buildLocalIgvConfig,
    createGenerationBoundResourceWithTimeout,
    createIgvGenerationMount,
    alignmentTrackAutoLoadDisposition,
    hideClippedIgvRulerLabels,
    IGV_LOCUS_TRACK_ID,
    IGV_LOCUS_TRACK_NAME,
    locusMatchesAlignmentSlice,
    ownsIgvLoadTerminalState,
    parseLocalIgvRange,
    removeIgvBrowser,
    removeIgvGenerationMount,
    resolveIgvClickedReadId,
    resolveIgvReadLocus,
    resolvePendingSessionLocus,
    styleIgvShadow,
} from '../../../lib/ngsAlignmentViewer';
import {
    detectInitialLocusFromFasta,
    findIgvAlignmentTrack,
    loadIgvLibrary,
    withTimeout,
} from './igvHelpers';
import { ensureIgvThemeStyles, patchIgvRulerContrast } from './igvThemeStyles';
import { IGV_INIT_TIMEOUT_MS, IGV_REQUIRED_VERSION } from './types';
import type { IgvSessionState } from './useIgvSessionState';

export function useIgvBrowserInit(
    igv: IgvSessionState,
    selectedJob: Job | null,
    barcodeSignalJobId: string | null,
) {
    const {
        igvModalOpen, igvReady, igvLoading, igvMissingReason,
        activeIgvFastaUrl, activeIgvFaiUrl, selectedAlignmentSession, nativeIgv,
        igvAlignmentLoadDisposition, igvPresentation, igvLocusSlice,
        igvContainerRef, igvLoadTokenRef, igvBrowserRef, pendingIgvLocusRef,
        igvNavigationOwnerRef, selectedAlignmentSessionIdRef, igvLoadedSourceKeyRef,
        igvCurrentLocusRef, igvLocusSliceRef, previewOwnerRef, igvPresentationRequestedRef,
        igvPresentationGenerationRef, igvLocusSliceGenerationRef,
        openSignalWorkbenchForReadRef, igvReadClickGuardRef,
        setIgvLoading, setIgvError, setIgvReadsTrackLoaded, setIgvReadsTrackLoading,
        setIgvAutoLoadAttempted, setIgvCurrentLocus, setIgvLocusSlice, setIgvPresentation,
        setPreviewBusy, setClickedBarcodeRead, cancelPreview, searchOwnedIgvNavigation,
    } = igv;
    const selectedJobRef = useRef(selectedJob);
    const selectedAlignmentSessionRef = useRef(selectedAlignmentSession);
    useLayoutEffect(() => {
        selectedJobRef.current = selectedJob;
        selectedAlignmentSessionRef.current = selectedAlignmentSession;
    }, [selectedAlignmentSession, selectedJob]);

    useEffect(() => {
        if (!igvModalOpen) return;
        if (!igvReady) {
            setIgvLoading(false);
            setIgvReadsTrackLoaded(false);
            setIgvReadsTrackLoading(false);
            setIgvAutoLoadAttempted(false);
            igvLoadedSourceKeyRef.current = '';
            setIgvError(igvMissingReason);
            return;
        }
        if (!igvContainerRef.current) {
            setIgvLoading(false);
            setIgvReadsTrackLoaded(false);
            setIgvReadsTrackLoading(false);
            setIgvAutoLoadAttempted(false);
            igvLoadedSourceKeyRef.current = '';
            return;
        }
        if (!activeIgvFastaUrl) {
            setIgvLoading(false);
            setIgvError('Validated reference FASTA is unavailable.');
            return;
        }
        const igvFastaUrl = activeIgvFastaUrl;
        const igvContainer = igvContainerRef.current;
        const igvMount = createIgvGenerationMount(igvContainer);
        const readClickGuard = igvReadClickGuardRef.current;

        let cancelled = false;
        let igvBrowser: UntypedApiValue = null;
        let igvLibrary: UntypedApiValue = null;
        let removeLocusListener: (() => void) | null = null;
        let removeTrackClickListener: (() => void) | null = null;
        const disposeOwnedBrowser = () => {
            if (!igvBrowser) return;
            if (igvBrowserRef.current === igvBrowser) igvBrowserRef.current = null;
            try {
                removeLocusListener?.();
                removeTrackClickListener?.();
            } finally {
                try {
                    removeIgvBrowser(igvLibrary, igvBrowser);
                } finally {
                    igvBrowser = null;
                }
            }
        };
        let creationTimedOut = false;
        let timeoutInvalidationToken: number | null = null;
        const loadToken = ++igvLoadTokenRef.current;
        const isCurrentLoad = () => igvLoadTokenRef.current === loadToken;
        const ownsTerminalState = () => ownsIgvLoadTerminalState(
            loadToken,
            igvLoadTokenRef.current,
            creationTimedOut ? timeoutInvalidationToken : null,
            cancelled,
        );

        const initIgv = async () => {
            setIgvLoading(true);
            igvPresentationRequestedRef.current = false;
            setIgvError(null);
            setIgvReadsTrackLoaded(false);
            setIgvReadsTrackLoading(false);
            setIgvAutoLoadAttempted(false);
            igvLoadedSourceKeyRef.current = '';

            try {
                const { igv: loadedIgv } = await withTimeout(
                    loadIgvLibrary(),
                    IGV_INIT_TIMEOUT_MS,
                    `IGV initialization timed out after ${Math.round(IGV_INIT_TIMEOUT_MS / 1000)}s while loading IGV library`,
                );
                if (cancelled || !igvMount.isConnected) return;
                const igvAny = loadedIgv as UntypedApiValue;
                igvLibrary = igvAny;
                if (typeof igvAny.setDefaults === 'function') {
                    igvAny.setDefaults({
                        showControls: true, showNavigation: true, showRuler: true,
                        showCenterGuideButton: true, showCenterGuide: true,
                        showTrackLabelButton: true, showTrackLabels: true,
                        showCursorTrackingGuideButton: true, showCursorTrackingGuide: true,
                        showSVGButton: true, showSampleNames: true,
                    });
                }
                const initialLocus = await withTimeout(
                    detectInitialLocusFromFasta(igvFastaUrl),
                    Math.max(5000, Math.floor(IGV_INIT_TIMEOUT_MS / 2)),
                    `IGV initialization timed out after ${Math.round(IGV_INIT_TIMEOUT_MS / 1000)}s while preparing reference`,
                );
                if (cancelled || !igvMount.isConnected) return;

                const requestedLocus = resolvePendingSessionLocus(
                    pendingIgvLocusRef.current,
                    selectedAlignmentSessionIdRef.current,
                ) || initialLocus;
                const referenceContig = selectedAlignmentSessionRef.current?.reference?.contig
                    || requestedLocus?.split(':', 1)[0]
                    || 'custom_reference';
                const nativeTracks = (nativeIgv?.tracks || []).filter((track) => {
                    if (track.type !== 'alignment') return true;
                    const sizeBytes = (track as { size_bytes?: number | null }).size_bytes;
                    if (typeof sizeBytes !== 'number' || !Number.isFinite(sizeBytes)) return true;
                    return alignmentTrackAutoLoadDisposition(sizeBytes).autoLoad;
                }).map((track) => ({ ...track, withCredentials: true }));
                const localIgvConfig = buildLocalIgvConfig({
                    referenceId: referenceContig,
                    referenceName: referenceContig,
                    fastaUrl: igvFastaUrl,
                    faiUrl: activeIgvFaiUrl,
                    initialLocus: requestedLocus,
                    auxiliaryTracks: nativeTracks,
                });
                igvBrowser = await createGenerationBoundResourceWithTimeout({
                    create: () => igvAny.createBrowser(igvMount, localIgvConfig),
                    remove: (staleBrowser: unknown) => removeIgvBrowser(igvAny, staleBrowser),
                    isCurrent: () => isCurrentLoad() && !cancelled,
                    invalidate: () => {
                        creationTimedOut = true;
                        if (isCurrentLoad()) {
                            igvLoadTokenRef.current += 1;
                            timeoutInvalidationToken = igvLoadTokenRef.current;
                        }
                    },
                    timeoutMs: IGV_INIT_TIMEOUT_MS,
                    timeoutMessage: `IGV initialization timed out after ${Math.round(IGV_INIT_TIMEOUT_MS / 1000)}s`,
                });
                if (!igvBrowser) return;
                if (cancelled || !isCurrentLoad()) {
                    disposeOwnedBrowser();
                    return;
                }
                styleIgvShadow(igvMount);
                hideClippedIgvRulerLabels(igvBrowser);
                ensureIgvThemeStyles(igvMount);
                patchIgvRulerContrast(igvBrowser);
                igvBrowserRef.current = igvBrowser;
                if (nativeIgv) setIgvReadsTrackLoaded(Boolean(findIgvAlignmentTrack(igvBrowser)));
                if (typeof igvBrowser.on === 'function') {
                    const locusHandler = (loci: unknown) => {
                        if (!isCurrentLoad() || cancelled || igvBrowserRef.current !== igvBrowser) return;
                        const nextLocus = resolveIgvReadLocus(loci);
                        const mountedSlice = igvLocusSliceRef.current;
                        if (mountedSlice && !locusMatchesAlignmentSlice(nextLocus, mountedSlice)) {
                            igvLocusSliceGenerationRef.current += 1;
                            igvLocusSliceRef.current = null;
                            setIgvLocusSlice(null);
                            setIgvReadsTrackLoaded(false);
                            setIgvAutoLoadAttempted(false);
                            if (typeof igvBrowser.findTracks === 'function' && typeof igvBrowser.removeTrack === 'function') {
                                const staleTracks = igvBrowser.findTracks((track: UntypedApiValue) => (
                                    track?.type === 'alignment' && (
                                        track?.id === IGV_LOCUS_TRACK_ID
                                        || track?.name === IGV_LOCUS_TRACK_NAME
                                        || track?.name === 'Bounded full-source locus slice'
                                    )
                                ));
                                for (const track of staleTracks) igvBrowser.removeTrack(track);
                            }
                        }
                        igvCurrentLocusRef.current = nextLocus;
                        setIgvCurrentLocus(nextLocus);
                    };
                    igvBrowser.on('locuschange', locusHandler);
                    removeLocusListener = () => {
                        if (typeof igvBrowser?.off === 'function') igvBrowser.off('locuschange', locusHandler);
                    };
                    const trackClickHandler = (_track: unknown, popoverData: unknown) => {
                        if (!isCurrentLoad() || cancelled || igvBrowserRef.current !== igvBrowser) return;
                        const readId = resolveIgvClickedReadId(popoverData);
                        if (!readId) return;
                        if (barcodeSignalJobId) {
                            setClickedBarcodeRead(readId);
                            return;
                        }
                        const activeJob = selectedJobRef.current;
                        const activeSession = selectedAlignmentSessionRef.current;
                        if (!activeJob) return;
                        if (!activeSession?.ready) {
                            // Native IGV path without a governed alignment session: still capture clicked read ID.
                            setClickedBarcodeRead(readId);
                            return;
                        }
                        const requestToken = readClickGuard.begin();
                        const locus = igvCurrentLocusRef.current;
                        void fetchAlignmentRead(activeJob.id, activeSession.session_id, readId, {
                            contig: locus?.contig, start: locus?.start, end: locus?.end,
                        }).then((read) => {
                            if (readClickGuard.isCurrent(requestToken) && isCurrentLoad() && !cancelled) {
                                void openSignalWorkbenchForReadRef.current(read, () => (
                                    readClickGuard.isCurrent(requestToken)
                                    && isCurrentLoad() && !cancelled && igvBrowserRef.current === igvBrowser
                                ));
                            }
                        }).catch((reason: unknown) => {
                            if (readClickGuard.isCurrent(requestToken) && isCurrentLoad() && !cancelled) {
                                setIgvError(`Clicked read could not be selected: ${reason instanceof Error ? reason.message : String(reason)}`);
                            }
                        });
                    };
                    igvBrowser.on('trackclick', trackClickHandler);
                    removeTrackClickListener = () => {
                        if (typeof igvBrowser?.off === 'function') igvBrowser.off('trackclick', trackClickHandler);
                    };
                }

                if (isCurrentLoad() && !cancelled) {
                    const reference = selectedAlignmentSessionRef.current?.reference;
                    const boundLocus = requestedLocus && reference
                        ? parseLocalIgvRange(requestedLocus, reference.contig, reference.length_bp)
                        : null;
                    const interval = boundLocus ? /:([0-9]+)-([0-9]+)$/.exec(boundLocus) : null;
                    if (reference && interval) {
                        const locus = { contig: reference.contig, start: Number(interval[1]), end: Number(interval[2]) };
                        igvCurrentLocusRef.current = locus;
                        setIgvCurrentLocus(locus);
                    }
                    setIgvLoading(false);
                }

                const postCreationNavigationOwner = igvNavigationOwnerRef.current;
                if (
                    !cancelled
                    && postCreationNavigationOwner?.navigation.sessionId === selectedAlignmentSessionIdRef.current
                    && igvBrowser && typeof igvBrowser.search === 'function'
                ) {
                    void searchOwnedIgvNavigation(igvBrowser, loadToken, postCreationNavigationOwner).catch((error: unknown) => {
                        if (igvNavigationOwnerRef.current !== postCreationNavigationOwner || !isCurrentLoad() || cancelled || igvBrowserRef.current !== igvBrowser) return;
                        setIgvError(`Failed to navigate selected IGV session: ${error instanceof Error ? error.message : String(error)}`);
                    });
                }
            } catch (error) {
                const msg = error instanceof Error ? error.message : String(error);
                if (ownsTerminalState()) {
                    const needsLibraryHint = /igv|module|import|createBrowser|version/i.test(msg);
                    const suffix = needsLibraryHint
                        ? ' Ensure `igv@' + IGV_REQUIRED_VERSION + '` is installed and the frontend bundle is rebuilt.'
                        : '';
                    setIgvError(`Failed to initialize IGV viewer: ${msg}.${suffix}`);
                }
                try { disposeOwnedBrowser(); } catch { /* no-op */ }
            } finally {
                if (ownsTerminalState()) setIgvLoading(false);
            }
        };

        void initIgv();
        return () => {
            cancelled = true;
            igvPresentationGenerationRef.current += 1;
            readClickGuard.reset();
            if (isCurrentLoad()) igvLoadTokenRef.current += 1;
            setClickedBarcodeRead('');
            try { disposeOwnedBrowser(); } catch { /* no-op */ }
            setIgvReadsTrackLoaded(false);
            setIgvReadsTrackLoading(false);
            setIgvAutoLoadAttempted(false);
            removeIgvGenerationMount(igvContainer, igvMount);
        };
    }, [
        igvModalOpen, igvReady, activeIgvFastaUrl, activeIgvFaiUrl, igvMissingReason,
        searchOwnedIgvNavigation, selectedAlignmentSession?.session_id, nativeIgv, barcodeSignalJobId,
        igvBrowserRef, igvContainerRef, igvCurrentLocusRef, igvLoadTokenRef, igvLoadedSourceKeyRef,
        igvLocusSliceGenerationRef, igvLocusSliceRef, igvNavigationOwnerRef, igvPresentationGenerationRef,
        igvPresentationRequestedRef, igvReadClickGuardRef, openSignalWorkbenchForReadRef, pendingIgvLocusRef,
        selectedAlignmentSessionIdRef, setClickedBarcodeRead, setIgvAutoLoadAttempted, setIgvCurrentLocus,
        setIgvError, setIgvLoading, setIgvLocusSlice, setIgvReadsTrackLoaded, setIgvReadsTrackLoading,
    ]);

    useEffect(() => cancelPreview, [cancelPreview, igvModalOpen, selectedJob?.id, selectedAlignmentSession?.session_id]);

    useEffect(() => {
        if (!igvModalOpen || igvLoading || !igvReady || igvAlignmentLoadDisposition.autoLoad
            || igvPresentation || igvLocusSlice || igvPresentationRequestedRef.current
            || !selectedJob || !selectedAlignmentSession?.ready) return;
        const generation = ++igvPresentationGenerationRef.current;
        const sessionId = selectedAlignmentSession.session_id;
        const alignment = selectedAlignmentSession.artifacts.alignment;
        const alignmentIndex = selectedAlignmentSession.artifacts.alignment_index;
        if (!alignment || !alignmentIndex) return;
        igvPresentationRequestedRef.current = true;
        const owner = new AbortController();
        previewOwnerRef.current?.abort();
        previewOwnerRef.current = owner;
        const isCurrent = () => !owner.signal.aborted && igvPresentationGenerationRef.current === generation
            && selectedAlignmentSessionIdRef.current === sessionId;
        const authority = {
            mode: selectedAlignmentSession.mode,
            packageManifestSha256: alignment.source_manifest_sha256,
            alignmentSha256: alignment.sha256,
            alignmentSizeBytes: alignment.size_bytes,
            alignmentIndexSha256: alignmentIndex.sha256,
            alignmentIndexSizeBytes: alignmentIndex.size_bytes,
        };
        setPreviewBusy(true);
        void fetchAlignmentPresentation(selectedJob.id, sessionId, authority, owner.signal).then((receipt) => {
            if (isCurrent()) setIgvPresentation(receipt);
        }).catch((reason: unknown) => {
            if (isCurrent()) setIgvError(describeNgsError(reason, 'Bounded alignment presentation is unavailable.').slice(0, 512));
        }).finally(() => {
            if (previewOwnerRef.current === owner) {
                previewOwnerRef.current = null;
                setPreviewBusy(false);
            }
        });
    }, [
        igvAlignmentLoadDisposition.autoLoad, igvLoading, igvModalOpen, igvPresentation, igvLocusSlice,
        igvReady, selectedAlignmentSession, selectedJob,
        igvPresentationGenerationRef, igvPresentationRequestedRef, previewOwnerRef,
        selectedAlignmentSessionIdRef, setIgvError, setIgvPresentation, setPreviewBusy,
    ]);
}
