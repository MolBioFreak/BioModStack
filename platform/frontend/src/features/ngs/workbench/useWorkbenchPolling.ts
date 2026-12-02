import { useCallback, useEffect, type Dispatch, type MutableRefObject, type SetStateAction } from 'react';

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
    useEffect(() => {
        if (!activeExternalMoveSource) return undefined;
        const generation = identityRef.current;
        const moveSourceId = activeExternalMoveSource.move_source_id;
        const controller = new AbortController();
        let inFlight = false;
        let requestSequence = 0;
        const poll = async () => {
            if (inFlight || controller.signal.aborted) return;
            inFlight = true;
            const sequence = ++requestSequence;
            try {
                const payload = await fetchOntMoveSources(runId, observedGeneration, controller.signal);
                if (
                    controller.signal.aborted
                    || generation !== identityRef.current
                    || sequence !== requestSequence
                ) return;
                const next = payload.items.find((item) => item.move_source_id === moveSourceId);
                setMoveSources(payload.items);
                if (next && TERMINAL_STATES.has(next.state)) {
                    window.clearInterval(handle);
                    if (next.state === 'ready') {
                        void refreshAuthorities().catch((reason) => {
                            if (generation === identityRef.current && !controller.signal.aborted) setError(message(reason));
                        });
                    }
                }
            } catch (reason) {
                if (!controller.signal.aborted && generation === identityRef.current) setError(message(reason));
            } finally {
                if (sequence === requestSequence) inFlight = false;
            }
        };
        const handle = window.setInterval(() => {
            void poll();
        }, 1500);
        return () => {
            controller.abort();
            window.clearInterval(handle);
        };
        // eslint-disable-next-line react-hooks/exhaustive-deps
    }, [
        activeExternalMoveSource?.move_source_id,
        activeExternalMoveSource?.state,
        observedGeneration,
        refreshAuthorities,
        runId,
    ]);

    const pollMapping = useCallback((mapping: OntSignalMappingJob | null, setter: (value: OntSignalMappingJob) => void) => {
        if (!mapping || TERMINAL_STATES.has(mapping.state)) return undefined;
        const generation = identityRef.current;
        const handle = window.setInterval(() => {
            void fetchOntSignalMapping(mapping.mapping_job_id).then((next) => {
                if (generation !== identityRef.current) return;
                setter(next);
                if (TERMINAL_STATES.has(next.state)) {
                    window.clearInterval(handle);
                    void refreshAuthorities().catch((reason) => {
                        if (generation === identityRef.current) setError(message(reason));
                    });
                }
            }).catch((reason) => {
                if (generation === identityRef.current) setError(message(reason));
            });
        }, 1500);
        return () => window.clearInterval(handle);
    }, [identityRef, refreshAuthorities, setError]);

    // eslint-disable-next-line react-hooks/exhaustive-deps
    useEffect(() => pollMapping(readMapping, setReadMapping), [pollMapping, readMapping?.mapping_job_id, readMapping?.state]);
    // eslint-disable-next-line react-hooks/exhaustive-deps
    useEffect(() => pollMapping(referenceMapping, setReferenceMapping), [pollMapping, referenceMapping?.mapping_job_id, referenceMapping?.state]);

    useEffect(() => {
        if (!calibration || TERMINAL_STATES.has(calibration.state)) return undefined;
        const generation = identityRef.current;
        const handle = window.setInterval(() => {
            void fetchOntSignalCalibration(calibration.calibration_job_id).then((next) => {
                if (generation !== identityRef.current) return;
                setCalibration(next);
                if (TERMINAL_STATES.has(next.state)) {
                    window.clearInterval(handle);
                    void refreshAuthorities().catch((reason) => {
                        if (generation === identityRef.current) setError(message(reason));
                    });
                }
            }).catch((reason) => {
                if (generation === identityRef.current) setError(message(reason));
            });
        }, 1500);
        return () => window.clearInterval(handle);
        // eslint-disable-next-line react-hooks/exhaustive-deps
    }, [calibration?.calibration_job_id, calibration?.state, refreshAuthorities]);

    useEffect(() => {
        if (!viewJob || TERMINAL_STATES.has(viewJob.state)) return undefined;
        const generation = identityRef.current;
        const viewGeneration = viewJobGenerationRef.current;
        const viewJobId = viewJob.view_job_id;
        const handle = window.setInterval(() => {
            void fetchOntSignalView(viewJobId).then((next) => {
                if (
                    generation !== identityRef.current
                    || viewGeneration !== viewJobGenerationRef.current
                    || viewJobIdRef.current !== viewJobId
                ) return;
                replaceViewJob(next);
                if (TERMINAL_STATES.has(next.state)) window.clearInterval(handle);
            }).catch((reason) => {
                if (
                    generation === identityRef.current
                    && viewGeneration === viewJobGenerationRef.current
                    && viewJobIdRef.current === viewJobId
                ) setError(message(reason));
            });
        }, 1500);
        return () => window.clearInterval(handle);
        // eslint-disable-next-line react-hooks/exhaustive-deps
    }, [replaceViewJob, viewJob?.state, viewJob?.view_job_id]);

    useEffect(() => {
        const requestGeneration = artifactRequestGenerationRef.current + 1;
        artifactRequestGenerationRef.current = requestGeneration;
        const readyViewJob = viewJob?.state === 'ready' ? viewJob : null;
        const html = readyViewJob?.output_manifest.artifacts.find((item) => item.media_type === 'text/html' && item.url);
        if (!readyViewJob || !html) {
            replaceArtifactUrl(null);
            return;
        }
        const identityGeneration = identityRef.current;
        const viewJobId = readyViewJob.view_job_id;
        void fetchOntSignalViewArtifact(viewJobId, html.artifact_id).then(async (blob) => {
            if (
                identityGeneration !== identityRef.current
                || requestGeneration !== artifactRequestGenerationRef.current
            ) return;
            const source = await readHtmlBlob(blob);
            if (
                identityGeneration !== identityRef.current
                || requestGeneration !== artifactRequestGenerationRef.current
            ) return;
            const next = URL.createObjectURL(secureOntSignalHtml(source, GOVERNED_HTML_CSP));
            replaceArtifactUrl(next);
        }).catch((reason) => {
            if (
                identityGeneration === identityRef.current
                && requestGeneration === artifactRequestGenerationRef.current
            ) setError(`Bounded artifact could not be loaded: ${message(reason)}`);
        });
        // eslint-disable-next-line react-hooks/exhaustive-deps
    }, [replaceArtifactUrl, viewJob?.state, viewJob?.view_job_id]);
}
