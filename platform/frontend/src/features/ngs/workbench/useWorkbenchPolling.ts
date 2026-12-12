import { useEffect, type Dispatch, type MutableRefObject, type SetStateAction } from 'react';

import {
    fetchOntMoveSources,
    fetchOntSignalCalibration,
    fetchOntSignalMapping,
    fetchOntSignalView,
    fetchOntSignalViewArtifact,
    type OntMoveTableSource,
    type OntSignalCalibrationJob,
    type OntSignalMappingJob,
    type OntSignalViewJob,
} from '../../../lib/api';
import { secureOntSignalHtml } from '../../../components/ngs/ontSignalHtml';
import { GOVERNED_HTML_CSP, TERMINAL_STATES, message, readHtmlBlob } from './types';
import { useJobPoll } from './useJobPoll';

interface UseWorkbenchPollingParams {
    runId: string;
    observedGeneration: number;
    identityRef: MutableRefObject<number>;
    artifactRequestGenerationRef: MutableRefObject<number>;
    viewJobGenerationRef: MutableRefObject<number>;
    viewJobIdRef: MutableRefObject<string | null>;
    activeExternalMoveSource: OntMoveTableSource | null;
    readMapping: OntSignalMappingJob | null;
    referenceMapping: OntSignalMappingJob | null;
    calibration: OntSignalCalibrationJob | null;
    viewJob: OntSignalViewJob | null;
    setMoveSources: Dispatch<SetStateAction<OntMoveTableSource[]>>;
    setReadMapping: Dispatch<SetStateAction<OntSignalMappingJob | null>>;
    setReferenceMapping: Dispatch<SetStateAction<OntSignalMappingJob | null>>;
    setCalibration: Dispatch<SetStateAction<OntSignalCalibrationJob | null>>;
    replaceViewJob: (next: OntSignalViewJob | null) => void;
    replaceArtifactUrl: (next: string | null) => void;
    setError: Dispatch<SetStateAction<string | null>>;
    refreshAuthorities: () => Promise<void>;
}

export function useWorkbenchPolling({
    runId,
    observedGeneration,
    identityRef,
    artifactRequestGenerationRef,
    viewJobGenerationRef,
    viewJobIdRef,
    activeExternalMoveSource,
    readMapping,
    referenceMapping,
    calibration,
    viewJob,
    setMoveSources,
    setReadMapping,
    setReferenceMapping,
    setCalibration,
    replaceViewJob,
    replaceArtifactUrl,
    setError,
    refreshAuthorities,
}: UseWorkbenchPollingParams) {
    const refreshOnTerminal = (isStillActive: () => boolean) => {
        void refreshAuthorities().catch((reason) => {
            if (isStillActive()) setError(message(reason));
        });
    };

    useJobPoll({
        enabled: Boolean(activeExternalMoveSource),
        pollKey: activeExternalMoveSource
            ? `${runId}:${observedGeneration}:${activeExternalMoveSource.move_source_id}:${activeExternalMoveSource.state}`
            : null,
        identityRef,
        fetcher: (signal) => fetchOntMoveSources(runId, observedGeneration, signal),
        onData: (payload, isStillActive) => {
            const moveSourceId = activeExternalMoveSource?.move_source_id;
            const next = payload.items.find((item) => item.move_source_id === moveSourceId);
            setMoveSources(payload.items);
            if (next && TERMINAL_STATES.has(next.state)) {
                if (next.state === 'ready') refreshOnTerminal(isStillActive);
                return true;
            }
            return false;
        },
        onError: (reason) => setError(message(reason)),
    });

    useJobPoll({
        enabled: Boolean(readMapping && !TERMINAL_STATES.has(readMapping.state)),
        pollKey: readMapping ? `${readMapping.mapping_job_id}:${readMapping.state}` : null,
        identityRef,
        fetcher: (signal) => fetchOntSignalMapping(readMapping!.mapping_job_id, signal),
        onData: (next, isStillActive) => {
            setReadMapping(next);
            if (TERMINAL_STATES.has(next.state)) {
                refreshOnTerminal(isStillActive);
                return true;
            }
            return false;
        },
        onError: (reason) => setError(message(reason)),
    });

    useJobPoll({
        enabled: Boolean(referenceMapping && !TERMINAL_STATES.has(referenceMapping.state)),
        pollKey: referenceMapping ? `${referenceMapping.mapping_job_id}:${referenceMapping.state}` : null,
        identityRef,
        fetcher: (signal) => fetchOntSignalMapping(referenceMapping!.mapping_job_id, signal),
        onData: (next, isStillActive) => {
            setReferenceMapping(next);
            if (TERMINAL_STATES.has(next.state)) {
                refreshOnTerminal(isStillActive);
                return true;
            }
            return false;
        },
        onError: (reason) => setError(message(reason)),
    });

    useJobPoll({
        enabled: Boolean(calibration && !TERMINAL_STATES.has(calibration.state)),
        pollKey: calibration ? `${calibration.calibration_job_id}:${calibration.state}` : null,
        identityRef,
        fetcher: (signal) => fetchOntSignalCalibration(calibration!.calibration_job_id, signal),
        onData: (next, isStillActive) => {
            setCalibration(next);
            if (TERMINAL_STATES.has(next.state)) {
                refreshOnTerminal(isStillActive);
                return true;
            }
            return false;
        },
        onError: (reason) => setError(message(reason)),
    });

    useJobPoll({
        enabled: Boolean(viewJob && !TERMINAL_STATES.has(viewJob.state)),
        pollKey: viewJob ? `${viewJob.view_job_id}:${viewJob.state}` : null,
        identityRef,
        captureGuard: () => {
            const viewGeneration = viewJobGenerationRef.current;
            const viewJobId = viewJob?.view_job_id ?? null;
            return () => (
                viewGeneration === viewJobGenerationRef.current
                && viewJobIdRef.current === viewJobId
            );
        },
        fetcher: (signal) => fetchOntSignalView(viewJob!.view_job_id, signal),
        onData: (next) => {
            replaceViewJob(next);
            return TERMINAL_STATES.has(next.state);
        },
        onError: (reason) => setError(message(reason)),
    });

    useEffect(() => {
        const requestGeneration = artifactRequestGenerationRef.current + 1;
        artifactRequestGenerationRef.current = requestGeneration;
        const readyViewJob = viewJob?.state === 'ready' ? viewJob : null;
        const html = readyViewJob?.output_manifest.artifacts.find((item) => item.media_type === 'text/html' && item.url);
        if (!readyViewJob || !html) {
            replaceArtifactUrl(null);
            return undefined;
        }
        const identityGeneration = identityRef.current;
        const viewJobId = readyViewJob.view_job_id;
        const controller = new AbortController();
        void fetchOntSignalViewArtifact(viewJobId, html.artifact_id, controller.signal).then(async (blob) => {
            if (
                controller.signal.aborted
                || identityGeneration !== identityRef.current
                || requestGeneration !== artifactRequestGenerationRef.current
            ) return;
            const source = await readHtmlBlob(blob);
            if (
                controller.signal.aborted
                || identityGeneration !== identityRef.current
                || requestGeneration !== artifactRequestGenerationRef.current
            ) return;
            const next = URL.createObjectURL(secureOntSignalHtml(source, GOVERNED_HTML_CSP));
            replaceArtifactUrl(next);
        }).catch((reason) => {
            if (
                !controller.signal.aborted
                && identityGeneration === identityRef.current
                && requestGeneration === artifactRequestGenerationRef.current
            ) setError(`Bounded artifact could not be loaded: ${message(reason)}`);
        });
        return () => controller.abort();
        // eslint-disable-next-line react-hooks/exhaustive-deps
    }, [replaceArtifactUrl, viewJob?.state, viewJob?.view_job_id]);
}
