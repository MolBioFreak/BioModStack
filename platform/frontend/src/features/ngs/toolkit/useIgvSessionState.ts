import { useCallback, useEffect, useMemo, useRef, useState } from 'react';

import type {
    Job,
    OntSignalViewerAlignmentColorBy,
    OntSignalViewerAlignmentDisplayMode,
    OntSignalViewerAlignmentGroupBy,
    OntSignalViewerSession,
} from '../../../lib/api';
import {
    describeNgsError,
    type AlignmentLocusSlice,
    type AlignmentPresentation,
    type AlignmentSession,
} from '../../../lib/ngsAlignmentSession';
import {
    alignmentTrackAutoLoadDisposition,
    resolveBrowserAlignmentTrackSource,
    type AlignmentReadLocus,
    type BrowserAlignmentTrackSource,
} from '../../../lib/ngsAlignmentViewer';
import type { useNgsArtifacts } from '../../../lib/ngsArtifacts';
import type { useGlobalExperimentContext } from '../../../components/experiments/GlobalExperimentContext';
import { isOwnedFullscreen, toggleOwnedFullscreen } from '../../../components/ngs/ngsFullscreenOwner';
import { exitDocumentFullscreen } from './igvHelpers';
import { useIgvNavigation } from './useIgvNavigation';
import { useSignalWorkbenchBridge } from './useSignalWorkbenchBridge';

export interface UseIgvSessionStateParams {
    selectedJob: Job | null;
    isCanonicalFastqQcRun: boolean;
    alignmentSessions: AlignmentSession[];
    alignmentSessionsError: unknown;
    alignmentSessionsFetched: boolean;
    artifactIgvConfigs: NonNullable<ReturnType<typeof useNgsArtifacts>['data']>['igv'] | undefined;
    signalDatasetId: string;
    signalReferenceRevisionId: string | null;
    rawSignalRunId: string;
    rawSignalObservedGeneration: number | null;
    barcodeSignalJobId: string | null;
    requestedViewerSessionId: string | null;
    requestedViewerSessionData: OntSignalViewerSession | undefined;
    requestedViewerSessionIsFetched: boolean;
    requestedViewerSessionIsError: boolean;
    signalWorkbenchRequested: boolean;
    updateQueryParams: ReturnType<typeof useGlobalExperimentContext>['updateQueryParams'];
}

export function useIgvSessionState({
    selectedJob, isCanonicalFastqQcRun, alignmentSessions, alignmentSessionsError,
    alignmentSessionsFetched, artifactIgvConfigs, signalDatasetId, signalReferenceRevisionId,
    rawSignalRunId, rawSignalObservedGeneration, barcodeSignalJobId, requestedViewerSessionId,
    requestedViewerSessionData, requestedViewerSessionIsFetched, requestedViewerSessionIsError,
    signalWorkbenchRequested, updateQueryParams,
}: UseIgvSessionStateParams) {
    const [igvModalOpen, setIgvModalOpen] = useState(false);
    const [igvIsFullscreen, setIgvIsFullscreen] = useState(false);
    const [igvLoading, setIgvLoading] = useState(false);
    const [igvError, setIgvError] = useState<string | null>(null);
    const [igvInspectorOpen, setIgvInspectorOpen] = useState(false);
    const [igvAuxTrackFailures, setIgvAuxTrackFailures] = useState<string[]>([]);
    const [igvAutoLoadAttempted, setIgvAutoLoadAttempted] = useState(false);
    const [igvAlignmentDisplayMode, setIgvAlignmentDisplayMode] = useState<OntSignalViewerAlignmentDisplayMode>('EXPANDED');
    const [igvAlignmentColorBy, setIgvAlignmentColorBy] = useState<OntSignalViewerAlignmentColorBy>('strand');
    const [igvAlignmentGroupBy, setIgvAlignmentGroupBy] = useState<OntSignalViewerAlignmentGroupBy>('none');
    const [selectedAlignmentSessionId, setSelectedAlignmentSessionId] = useState<string>('');
    const [nativeIgvName, setNativeIgvName] = useState('');

    const igvContainerRef = useRef<HTMLDivElement | null>(null);
    const [igvContainerNode, setIgvContainerNode] = useState<HTMLDivElement | null>(null);
    const igvFullscreenShellRef = useRef<HTMLDivElement | null>(null);
    const igvLoadTokenRef = useRef(0);
    const igvBrowserRef = useRef<UntypedApiValue | null>(null);
    const selectedAlignmentSessionIdRef = useRef('');
    const igvLoadedSourceKeyRef = useRef('');
    const igvCurrentLocusRef = useRef<AlignmentReadLocus | null>(null);
    const igvLocusSliceRef = useRef<AlignmentLocusSlice | null>(null);
    const [igvCurrentLocus, setIgvCurrentLocus] = useState<AlignmentReadLocus | null>(null);
    const [igvReadsTrackLoaded, setIgvReadsTrackLoaded] = useState(false);
    const [igvReadsTrackLoading, setIgvReadsTrackLoading] = useState(false);
    const [igvPresentation, setIgvPresentation] = useState<AlignmentPresentation | null>(null);
    const [igvLocusSlice, setIgvLocusSlice] = useState<AlignmentLocusSlice | null>(null);
    const [previewBusy, setPreviewBusy] = useState(false);
    const previewOwnerRef = useRef<AbortController | null>(null);
    const igvPresentationRequestedRef = useRef(false);
    const [igvLocusSliceLoading, setIgvLocusSliceLoading] = useState(false);
    const igvPresentationGenerationRef = useRef(0);
    const igvLocusSliceGenerationRef = useRef(0);
    const igvTrackOperationGenerationRef = useRef(0);
    const igvTrackOperationActiveRef = useRef(false);
    const [signalViewerSession, setSignalViewerSession] = useState<OntSignalViewerSession | null>(null);

    const [barcodeSignal, setBarcodeSignal] = useState<{ jobId: string; readId: string; opening: number } | null>(null);
    const [clickedBarcodeRead, setClickedBarcodeRead] = useState('');
    const barcodeSignalRef = useRef<HTMLDivElement>(null);

    const cancelPreview = useCallback(() => {
        previewOwnerRef.current?.abort();
        previewOwnerRef.current = null;
        setPreviewBusy(false);
    }, []);

    useEffect(() => () => {
        igvPresentationGenerationRef.current += 1;
        igvLocusSliceGenerationRef.current += 1;
        igvTrackOperationGenerationRef.current += 1;
        igvTrackOperationActiveRef.current = false;
    }, []);

    useEffect(() => {
        setSignalViewerSession(requestedViewerSessionData || null);
    }, [requestedViewerSessionId, requestedViewerSessionData]);

    // IGV only relays itself out on a window resize; opening the signal panel narrows its box.
    useEffect(() => {
        if (!igvContainerNode || typeof ResizeObserver === 'undefined') return undefined;
        let width = igvContainerNode.clientWidth;
        let frame = 0;
        const observer = new ResizeObserver(() => {
            if (igvContainerNode.clientWidth === width) return;
            width = igvContainerNode.clientWidth;
            window.cancelAnimationFrame(frame);
            frame = window.requestAnimationFrame(() => window.dispatchEvent(new Event('resize')));
        });
        observer.observe(igvContainerNode);
        return () => { observer.disconnect(); window.cancelAnimationFrame(frame); };
    }, [igvContainerNode]);

    const openIgvModal = useCallback(() => {
        setIgvInspectorOpen(false);
        setIgvModalOpen(true);
    }, []);

    const persistedAlignmentSessionId = signalViewerSession?.alignment_session_id
        || requestedViewerSessionData?.alignment_session_id
        || '';
    const selectedAlignmentSession = useMemo(
        () => alignmentSessions.find((session) => session.session_id === selectedAlignmentSessionId)
            || alignmentSessions.find((session) => session.session_id === persistedAlignmentSessionId)
            || alignmentSessions.find((session) => session.mode === 'primary')
            || alignmentSessions[0]
            || null,
        [alignmentSessions, persistedAlignmentSessionId, selectedAlignmentSessionId],
    );

    const nav = useIgvNavigation({
        selectedAlignmentSession,
        igvModalOpen,
        openIgvModal,
        igvCurrentLocus,
        igvBrowserRef,
        igvLoadTokenRef,
        selectedAlignmentSessionIdRef,
        setIgvError,
    });
    const { pendingIgvLocusRef, igvNavigationOwnerRef, setIgvRangeError } = nav;

    const closeIgvModal = useCallback(async () => {
        setIgvModalOpen(false);
        setIgvError(null);
        setIgvRangeError(null);
        setIgvInspectorOpen(false);
        igvLoadedSourceKeyRef.current = '';
        if (signalWorkbenchRequested) updateQueryParams({ view: null }, { replace: true });
        try { await exitDocumentFullscreen(); } catch { /* no-op */ }
    }, [setIgvRangeError, signalWorkbenchRequested, updateQueryParams]);

    const toggleIgvFullscreen = useCallback(async () => {
        try {
            await toggleOwnedFullscreen(igvFullscreenShellRef.current);
        } catch (fullscreenError: unknown) {
            setIgvError(`Fullscreen request failed: ${fullscreenError instanceof Error ? fullscreenError.message : String(fullscreenError)}`);
        }
    }, []);

    useEffect(() => {
        const handleFullscreenChange = () => {
            setIgvIsFullscreen(isOwnedFullscreen(igvFullscreenShellRef.current));
        };
        const handleFullscreenError = () => setIgvError('Fullscreen request failed: the browser rejected the viewer request.');
        document.addEventListener('fullscreenchange', handleFullscreenChange);
        document.addEventListener('fullscreenerror', handleFullscreenError);
        handleFullscreenChange();
        return () => {
            document.removeEventListener('fullscreenchange', handleFullscreenChange);
            document.removeEventListener('fullscreenerror', handleFullscreenError);
        };
    }, []);

    useEffect(() => { setBarcodeSignal(null); }, [barcodeSignalJobId]);
    useEffect(() => { if (barcodeSignal) barcodeSignalRef.current?.focus(); }, [barcodeSignal]);
    const openBarcodeSignal = useCallback((readId = '') => {
        if (!barcodeSignalJobId) return;
        if (igvModalOpen) void closeIgvModal();
        setBarcodeSignal((previous) => ({ jobId: barcodeSignalJobId, readId, opening: (previous?.opening ?? 0) + 1 }));
    }, [barcodeSignalJobId, closeIgvModal, igvModalOpen]);

    const signalBridge = useSignalWorkbenchBridge({
        selectedJob, selectedAlignmentSession, alignmentSessionsFetched,
        signalViewerSession, setSignalViewerSession,
        requestedViewerSessionId, requestedViewerSessionData, requestedViewerSessionIsFetched, requestedViewerSessionIsError,
        signalDatasetId, signalReferenceRevisionId, rawSignalRunId, rawSignalObservedGeneration,
        igvModalOpen, igvInspectorOpen, igvCurrentLocus,
        igvAlignmentDisplayMode, igvAlignmentColorBy, igvAlignmentGroupBy, igvReadsTrackLoaded,
        openIgvModal, setIgvError, updateQueryParams,
    });

    useEffect(() => { igvCurrentLocusRef.current = igvCurrentLocus; }, [igvCurrentLocus]);

    useEffect(() => {
        const preferred = alignmentSessions.find((session) => session.session_id === persistedAlignmentSessionId)
            || alignmentSessions.find((session) => session.mode === 'primary')
            || alignmentSessions[0]
            || null;
        if (!alignmentSessions.some((session) => session.session_id === selectedAlignmentSessionId)) {
            setSelectedAlignmentSessionId(preferred?.session_id || '');
        }
    }, [alignmentSessions, persistedAlignmentSessionId, selectedAlignmentSessionId]);

    useEffect(() => {
        const selectedSessionId = selectedAlignmentSession?.session_id || '';
        selectedAlignmentSessionIdRef.current = selectedSessionId;
        if (pendingIgvLocusRef.current?.sessionId !== selectedSessionId) pendingIgvLocusRef.current = null;
        if (igvNavigationOwnerRef.current?.navigation.sessionId !== selectedSessionId) igvNavigationOwnerRef.current = null;
        igvCurrentLocusRef.current = null;
        igvLocusSliceRef.current = null;
        setIgvCurrentLocus(null);
        setIgvPresentation(null);
        setIgvLocusSlice(null);
        igvPresentationRequestedRef.current = false;
        setIgvLocusSliceLoading(false);
        igvPresentationGenerationRef.current += 1;
        igvLocusSliceGenerationRef.current += 1;
        igvTrackOperationGenerationRef.current += 1;
        igvTrackOperationActiveRef.current = false;
    }, [igvNavigationOwnerRef, pendingIgvLocusRef, selectedAlignmentSession?.session_id]);

    // Native publishDir configurations are not verified alignment sessions.
    const nativeIgv = !selectedAlignmentSession && !isCanonicalFastqQcRun
        ? artifactIgvConfigs?.find((config) => config.name === nativeIgvName) || artifactIgvConfigs?.[0] : undefined;
    const nativeAlignment = nativeIgv?.tracks.find((track) => track.type === 'alignment');
    const nativeAlignmentSizeBytes = (nativeAlignment as { size_bytes?: number | null } | undefined)?.size_bytes ?? null;
    const activeIgvBamPath = selectedAlignmentSession ? `${selectedAlignmentSession.mode}:alignment` : nativeAlignment ? `native:${nativeAlignment.name}` : null;
    const igvAlignmentLoadDisposition = alignmentTrackAutoLoadDisposition(
        selectedAlignmentSession?.artifacts.alignment?.size_bytes ?? nativeAlignmentSizeBytes,
    );
    const browserAlignmentTrack: BrowserAlignmentTrackSource | null = selectedJob
        && selectedAlignmentSession?.artifacts.alignment
        && selectedAlignmentSession.artifacts.alignment_index
        ? resolveBrowserAlignmentTrackSource({
            jobId: selectedJob.id,
            sessionId: selectedAlignmentSession.session_id,
            alignmentUrl: selectedAlignmentSession.artifacts.alignment.url,
            alignmentIndexUrl: selectedAlignmentSession.artifacts.alignment_index.url,
            alignmentSizeBytes: selectedAlignmentSession.artifacts.alignment.size_bytes,
            presentation: igvPresentation,
            locusSlice: igvLocusSlice,
        })
        : nativeAlignment && nativeAlignment.indexURL && typeof nativeAlignmentSizeBytes === 'number' && !igvAlignmentLoadDisposition.autoLoad
            ? {
                kind: 'full',
                name: 'Reads',
                bamUrl: nativeAlignment.url,
                baiUrl: nativeAlignment.indexURL,
                byteSize: nativeAlignmentSizeBytes,
                selectedReadCount: null,
                availableReadCount: null,
                policyVersion: null,
                capped: false,
                fullSourceDownload: { url: nativeAlignment.url, sizeBytes: nativeAlignmentSizeBytes },
            }
            : null;
    const activeIgvBamUrl = selectedAlignmentSession?.artifacts.alignment?.url || nativeAlignment?.url || null;
    const activeIgvBaiPath = selectedAlignmentSession ? `${selectedAlignmentSession.mode}:alignment-index` : null;
    const activeIgvBaiUrl = selectedAlignmentSession?.artifacts.alignment_index?.url || nativeAlignment?.indexURL || null;
    const activeIgvFastaPath = selectedAlignmentSession ? `${selectedAlignmentSession.mode}:reference` : null;
    const activeIgvFastaUrl = selectedAlignmentSession?.artifacts.reference?.url || nativeIgv?.reference.fastaURL || null;
    const activeIgvFaiPath = selectedAlignmentSession?.artifacts.reference_index ? `${selectedAlignmentSession.mode}:reference-index` : null;
    const activeIgvFaiUrl = selectedAlignmentSession?.artifacts.reference_index?.url || nativeIgv?.reference.indexURL || null;
    const activeIgvSourceKey = selectedAlignmentSession?.session_id || '';

    const igvMissingReason = nativeIgv ? null : alignmentSessionsError
        ? describeNgsError(alignmentSessionsError, 'Authoritative alignment session is unavailable.')
        : !selectedAlignmentSession ? 'No job-scoped alignment session was published.'
            : !selectedAlignmentSession.ready ? selectedAlignmentSession.unavailable_reason || 'Alignment session failed validation.'
                : !activeIgvBamUrl ? 'Aligned BAM artifact not found yet.'
                    : !activeIgvBaiUrl ? 'BAM index (.bai/.csi) not found yet.'
                        : !activeIgvFastaUrl ? 'Reference FASTA not found yet.'
                            : !activeIgvFaiUrl ? 'Reference FASTA index (.fai) not found yet.' : null;
    const igvReady = (selectedAlignmentSession?.ready === true || Boolean(nativeIgv)) && !igvMissingReason;

    useEffect(() => {
        if (signalWorkbenchRequested && selectedJob && signalDatasetId && rawSignalRunId && rawSignalObservedGeneration) {
            setIgvModalOpen(true);
        }
    }, [rawSignalObservedGeneration, rawSignalRunId, selectedJob, signalDatasetId, signalWorkbenchRequested]);

    const igvReadinessChecks = useMemo(() => [
        { label: 'Aligned BAM', ok: Boolean(activeIgvBamUrl), path: activeIgvBamPath },
        { label: 'BAM index (.bai/.csi)', ok: Boolean(activeIgvBaiUrl), path: activeIgvBaiPath },
        { label: 'Reference FASTA', ok: Boolean(activeIgvFastaUrl), path: activeIgvFastaPath },
        { label: 'Reference FASTA index (.fai, required)', ok: Boolean(activeIgvFaiUrl), path: activeIgvFaiPath },
    ], [activeIgvBamPath, activeIgvBamUrl, activeIgvBaiPath, activeIgvBaiUrl, activeIgvFastaPath, activeIgvFastaUrl, activeIgvFaiPath, activeIgvFaiUrl]);
    const igvAuxReadinessChecks = useMemo(() => {
        const coverage = selectedAlignmentSession?.artifacts.coverage_depth;
        return [{ label: 'Session-bound coverage depth track', ok: Boolean(coverage), path: coverage?.source_manifest_sha256 || null }];
    }, [selectedAlignmentSession]);
    const missingIgvAuxTracks = useMemo(() => igvAuxReadinessChecks.filter((check) => !check.ok), [igvAuxReadinessChecks]);
    const igvTrackConfigDownloadHref = selectedAlignmentSession?.artifacts.track_config?.url || null;

    return {
        igvModalOpen, setIgvModalOpen, igvIsFullscreen, igvLoading, setIgvLoading, igvError, setIgvError,
        igvInspectorOpen, setIgvInspectorOpen, igvAuxTrackFailures, setIgvAuxTrackFailures,
        igvAutoLoadAttempted, setIgvAutoLoadAttempted,
        igvAlignmentDisplayMode, setIgvAlignmentDisplayMode,
        igvAlignmentColorBy, setIgvAlignmentColorBy,
        igvAlignmentGroupBy, setIgvAlignmentGroupBy,
        selectedAlignmentSessionId, setSelectedAlignmentSessionId, nativeIgvName, setNativeIgvName,
        igvContainerRef, setIgvContainerNode, igvFullscreenShellRef,
        igvLoadTokenRef, igvBrowserRef, selectedAlignmentSessionIdRef, igvLoadedSourceKeyRef,
        igvCurrentLocusRef, igvLocusSliceRef, igvCurrentLocus, setIgvCurrentLocus,
        igvReadsTrackLoaded, setIgvReadsTrackLoaded, igvReadsTrackLoading, setIgvReadsTrackLoading,
        igvPresentation, setIgvPresentation, igvLocusSlice, setIgvLocusSlice,
        previewBusy, setPreviewBusy, previewOwnerRef, cancelPreview,
        igvPresentationRequestedRef, igvLocusSliceLoading, setIgvLocusSliceLoading,
        igvPresentationGenerationRef, igvLocusSliceGenerationRef, igvTrackOperationGenerationRef, igvTrackOperationActiveRef,
        barcodeSignal, setBarcodeSignal, clickedBarcodeRead, setClickedBarcodeRead, barcodeSignalRef, openBarcodeSignal,
        selectedAlignmentSession, nativeIgv, browserAlignmentTrack, igvAlignmentLoadDisposition,
        activeIgvFastaUrl, activeIgvFaiUrl, activeIgvSourceKey,
        openIgvModal, closeIgvModal, toggleIgvFullscreen,
        igvMissingReason, igvReady, igvReadinessChecks, igvAuxReadinessChecks, missingIgvAuxTracks, igvTrackConfigDownloadHref,
        ...nav,
        ...signalBridge,
    };
}

export type IgvSessionState = ReturnType<typeof useIgvSessionState>;
