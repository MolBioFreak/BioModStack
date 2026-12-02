import { useCallback, useEffect, useLayoutEffect, useRef } from 'react';
import { useQuery } from '@tanstack/react-query';

import {
    createOntSignalViewerSession,
    DEFAULT_ONT_SIGNAL_RENDER_PARAMS,
    fetchOntRawSignalCapabilities,
    type Job,
    type OntSignalViewerAlignmentColorBy,
    type OntSignalViewerAlignmentDisplayMode,
    type OntSignalViewerAlignmentGroupBy,
    type OntSignalViewerSession,
} from '../../../lib/api';
import { createLatestRequestGuard, type AlignmentRead, type AlignmentSession } from '../../../lib/ngsAlignmentSession';
import { publishCurrentIgvReadSelection, type AlignmentReadLocus } from '../../../lib/ngsAlignmentViewer';
import type { useGlobalExperimentContext } from '../../../components/experiments/GlobalExperimentContext';

interface UseSignalWorkbenchBridgeParams {
    selectedJob: Job | null;
    selectedAlignmentSession: AlignmentSession | null;
    alignmentSessionsFetched: boolean;
    signalViewerSession: OntSignalViewerSession | null;
    setSignalViewerSession: (session: OntSignalViewerSession | null) => void;
    requestedViewerSessionId: string | null;
    requestedViewerSessionData: OntSignalViewerSession | undefined;
    requestedViewerSessionIsFetched: boolean;
    requestedViewerSessionIsError: boolean;
    signalDatasetId: string;
    signalReferenceRevisionId: string | null;
    rawSignalRunId: string;
    rawSignalObservedGeneration: number | null;
    igvModalOpen: boolean;
    igvInspectorOpen: boolean;
    igvCurrentLocus: AlignmentReadLocus | null;
    igvAlignmentDisplayMode: OntSignalViewerAlignmentDisplayMode;
    igvAlignmentColorBy: OntSignalViewerAlignmentColorBy;
    igvAlignmentGroupBy: OntSignalViewerAlignmentGroupBy;
    igvReadsTrackLoaded: boolean;
    openIgvModal: () => void;
    setIgvError: (message: string | null) => void;
    updateQueryParams: ReturnType<typeof useGlobalExperimentContext>['updateQueryParams'];
}

export function useSignalWorkbenchBridge({
    selectedJob, selectedAlignmentSession, alignmentSessionsFetched,
    signalViewerSession, setSignalViewerSession,
    requestedViewerSessionId, requestedViewerSessionData, requestedViewerSessionIsFetched, requestedViewerSessionIsError,
    signalDatasetId, signalReferenceRevisionId, rawSignalRunId, rawSignalObservedGeneration,
    igvModalOpen, igvInspectorOpen, igvCurrentLocus,
    igvAlignmentDisplayMode, igvAlignmentColorBy, igvAlignmentGroupBy, igvReadsTrackLoaded,
    openIgvModal, setIgvError, updateQueryParams,
}: UseSignalWorkbenchBridgeParams) {
    const rawSignalCapabilitiesQuery = useQuery({
        queryKey: ['ont-raw-signal-for-job', rawSignalRunId, rawSignalObservedGeneration],
        queryFn: () => fetchOntRawSignalCapabilities(rawSignalRunId, rawSignalObservedGeneration as number, 'blow5'),
        enabled: Boolean(igvModalOpen && igvInspectorOpen && rawSignalRunId && rawSignalObservedGeneration),
        staleTime: 30_000,
    });
    const rawSignalRepresentationId = rawSignalCapabilitiesQuery.data?.modes.raw_waveform.state === 'ready'
        ? rawSignalCapabilitiesQuery.data.modes.raw_waveform.representation_id
        : null;

    const acceptSignalViewerSession = useCallback((session: OntSignalViewerSession) => {
        setSignalViewerSession(session);
        updateQueryParams({
            view: 'workbench',
            viewer_session_id: session.viewer_session_id,
            job_id: session.alignment_job_id,
        }, { replace: true });
    }, [setSignalViewerSession, updateQueryParams]);

    const selectedViewerAlignmentSessionId = selectedAlignmentSession?.ready && signalReferenceRevisionId
        ? selectedAlignmentSession.session_id
        : null;
    const selectedViewerReferenceRevisionId = selectedViewerAlignmentSessionId ? signalReferenceRevisionId : null;
    const viewerSessionAuthority = signalViewerSession || requestedViewerSessionData || null;
    const signalViewerSessionIsCompatible = Boolean(
        alignmentSessionsFetched
        && viewerSessionAuthority
        && viewerSessionAuthority.dataset_id === signalDatasetId
        && viewerSessionAuthority.run_id === rawSignalRunId
        && viewerSessionAuthority.observed_generation === rawSignalObservedGeneration
        && viewerSessionAuthority.alignment_job_id === selectedJob?.id
        && viewerSessionAuthority.alignment_session_id === selectedViewerAlignmentSessionId
        && viewerSessionAuthority.reference_revision_id === selectedViewerReferenceRevisionId,
    );
    const compatibleSignalViewerSession = signalViewerSessionIsCompatible ? viewerSessionAuthority : null;
    const requestedViewerSessionCompatibilityPending = Boolean(
        requestedViewerSessionId && (!requestedViewerSessionIsFetched || !alignmentSessionsFetched),
    );
    const requestedViewerSessionReopenFailed = Boolean(requestedViewerSessionId && requestedViewerSessionIsError);

    const openSignalWorkbench = useCallback((viewerSessionId?: string) => {
        updateQueryParams({
            view: 'workbench',
            viewer_session_id: viewerSessionId
                || (signalViewerSessionIsCompatible ? viewerSessionAuthority?.viewer_session_id : null),
        });
        void openIgvModal();
    }, [openIgvModal, signalViewerSessionIsCompatible, updateQueryParams, viewerSessionAuthority?.viewer_session_id]);

    useEffect(() => {
        if (!alignmentSessionsFetched || !viewerSessionAuthority || signalViewerSessionIsCompatible) return;
        setSignalViewerSession(null);
        updateQueryParams({ viewer_session_id: null }, { replace: true });
    }, [alignmentSessionsFetched, selectedJob?.id, selectedViewerAlignmentSessionId, selectedViewerReferenceRevisionId, setSignalViewerSession, signalViewerSessionIsCompatible, updateQueryParams, viewerSessionAuthority]);

    const signalWorkbenchIdentityRef = useRef({ key: '', generation: 0 });
    const signalWorkbenchIdentityKey = JSON.stringify([
        selectedJob?.id || null,
        signalDatasetId,
        rawSignalRunId,
        rawSignalObservedGeneration,
        selectedAlignmentSession?.ready === true ? selectedAlignmentSession.session_id : null,
        signalReferenceRevisionId,
    ]);
    useLayoutEffect(() => {
        if (signalWorkbenchIdentityRef.current.key === signalWorkbenchIdentityKey) return;
        signalWorkbenchIdentityRef.current = {
            key: signalWorkbenchIdentityKey,
            generation: signalWorkbenchIdentityRef.current.generation + 1,
        };
    }, [signalWorkbenchIdentityKey]);

    const openSignalWorkbenchForRead = useCallback(async (
        read: AlignmentRead,
        selectionIsCurrent: () => boolean = () => true,
    ) => {
        if (!selectedJob || !selectedAlignmentSession?.ready || !signalDatasetId || !rawSignalRunId || !rawSignalObservedGeneration) return;
        const identityGeneration = signalWorkbenchIdentityRef.current.generation;
        const identityKey = signalWorkbenchIdentityRef.current.key;
        const identityIsCurrent = () => (
            signalWorkbenchIdentityRef.current.generation === identityGeneration
            && signalWorkbenchIdentityRef.current.key === identityKey
        );
        try {
            await publishCurrentIgvReadSelection(
                () => identityIsCurrent() && selectionIsCurrent(),
                () => createOntSignalViewerSession({
                    dataset_id: signalDatasetId,
                    run_id: rawSignalRunId,
                    observed_generation: rawSignalObservedGeneration,
                    alignment_job_id: selectedJob.id,
                    alignment_session_id: selectedAlignmentSession.session_id,
                    reference_revision_id: signalReferenceRevisionId,
                    contig: read.contig || igvCurrentLocus?.contig || null,
                    locus_start: read.start_1based || igvCurrentLocus?.start || null,
                    locus_end: read.start_1based
                        ? read.start_1based + Math.max(1, read.length || 1) - 1
                        : igvCurrentLocus?.end || null,
                    selected_read_id: read.read_id,
                    igv_state: {
                        alignment_display_mode: igvAlignmentDisplayMode,
                        alignment_color_by: igvAlignmentColorBy,
                        alignment_group_by: igvAlignmentGroupBy,
                        reads_track_loaded: igvReadsTrackLoaded,
                    },
                    signal_state: {
                        mode: 'read',
                        render_params: DEFAULT_ONT_SIGNAL_RENDER_PARAMS,
                        view_job_id: null,
                        read_mapping_job_id: null,
                        reference_mapping_job_id: null,
                    },
                }),
                (created) => {
                    acceptSignalViewerSession(created);
                    openSignalWorkbench(created.viewer_session_id);
                },
            );
        } catch (reason) {
            if (!identityIsCurrent() || !selectionIsCurrent()) return;
            setIgvError(`Signal viewer session could not be created: ${reason instanceof Error ? reason.message : String(reason)}`);
        }
    }, [acceptSignalViewerSession, igvAlignmentColorBy, igvAlignmentDisplayMode, igvAlignmentGroupBy, igvCurrentLocus?.contig, igvCurrentLocus?.end, igvCurrentLocus?.start, igvReadsTrackLoaded, openSignalWorkbench, rawSignalObservedGeneration, rawSignalRunId, selectedAlignmentSession, selectedJob, setIgvError, signalDatasetId, signalReferenceRevisionId]);

    const openSignalWorkbenchForReadRef = useRef(openSignalWorkbenchForRead);
    const igvReadClickGuardRef = useRef(createLatestRequestGuard());
    useEffect(() => { openSignalWorkbenchForReadRef.current = openSignalWorkbenchForRead; }, [openSignalWorkbenchForRead]);

    return {
        rawSignalRepresentationId,
        compatibleSignalViewerSession,
        requestedViewerSessionCompatibilityPending,
        requestedViewerSessionReopenFailed,
        acceptSignalViewerSession,
        openSignalWorkbench,
        openSignalWorkbenchForRead,
        openSignalWorkbenchForReadRef,
        igvReadClickGuardRef,
    };
}
