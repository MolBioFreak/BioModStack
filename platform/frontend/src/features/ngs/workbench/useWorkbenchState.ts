import { useCallback, useEffect, useMemo, useRef, useState } from 'react';

import {
    DEFAULT_ONT_SIGNAL_RENDER_PARAMS,
    createOntSignalViewerSession,
    fetchOntSignalView,
    type OntExternalMoveBamCandidate,
    type OntMoveTableSource,
    type OntSignalCalibrationJob,
    type OntSignalMappingJob,
    type OntSignalMappingMode,
    type OntSignalMappingProfile,
    type OntSignalRenderParams,
    type OntSignalViewJob,
    type OntSignalWorkbenchCapabilities,
} from '../../../lib/api';
import {
    filterAlignmentReads,
    type AlignmentRead,
    type AlignmentReadFilterPreset,
} from '../../../lib/ngsAlignmentSession';
import { fetchAndValidateAuthorities } from './authorities';
import {
    computeSquiggleStep,
    isRenderParams,
    message,
    type ReadAndSignalWorkbenchProps,
    type WorkbenchViewMode,
} from './types';
import { useWorkbenchPolling } from './useWorkbenchPolling';
import { useWorkbenchActions } from './useWorkbenchActions';

export function useWorkbenchState({
    datasetId,
    runId,
    observedGeneration,
    alignmentJobId,
    alignmentSession,
    referenceRevisionId,
    currentLocus,
    viewerSession,
    igvState,
    onViewerSessionChange,
    onNavigateIgv,
}: ReadAndSignalWorkbenchProps) {
    const identityRef = useRef(0);
    const artifactRequestGenerationRef = useRef(0);
    const viewJobGenerationRef = useRef(0);
    const viewJobIdRef = useRef<string | null>(null);
    const viewerCreateKeyRef = useRef('');
    const artifactUrlRef = useRef<string | null>(null);
    const [capabilities, setCapabilities] = useState<OntSignalWorkbenchCapabilities | null>(null);
    const [externalMoveBamCandidates, setExternalMoveBamCandidates] = useState<OntExternalMoveBamCandidate[]>([]);
    const [externalMoveBamCandidateId, setExternalMoveBamCandidateId] = useState('');
    const [externalMoveBamMoleculeType, setExternalMoveBamMoleculeType] = useState<'dna' | 'rna'>('dna');
    const [externalMoveBamAvailability, setExternalMoveBamAvailability] = useState<string | null>(null);
    const [moveSources, setMoveSources] = useState<OntMoveTableSource[]>([]);
    const [registeredExternalMoveSourceId, setRegisteredExternalMoveSourceId] = useState<string | null>(null);
    const [profiles, setProfiles] = useState<OntSignalMappingProfile[]>([]);
    const [calibration, setCalibration] = useState<OntSignalCalibrationJob | null>(null);
    const [preparationMode, setPreparationMode] = useState<OntSignalMappingMode>('signal_to_read');
    const [readMapping, setReadMapping] = useState<OntSignalMappingJob | null>(null);
    const [referenceMapping, setReferenceMapping] = useState<OntSignalMappingJob | null>(null);
    const [viewJob, setViewJob] = useState<OntSignalViewJob | null>(null);
    const [artifactUrl, setArtifactUrl] = useState<string | null>(null);
    const [selectedRead, setSelectedRead] = useState<AlignmentRead | null>(null);
    const [eligibleReads, setEligibleReads] = useState<AlignmentRead[]>([]);
    const [readFilterPreset, setReadFilterPreset] = useState<AlignmentReadFilterPreset>('all');
    const [readSearch, setReadSearch] = useState('');
    const [readId, setReadId] = useState('');
    const [contig, setContig] = useState('');
    const [start, setStart] = useState('');
    const [end, setEnd] = useState('');
    const [mode, setMode] = useState<WorkbenchViewMode>('read');
    const [renderParams, setRenderParams] = useState<OntSignalRenderParams>(DEFAULT_ONT_SIGNAL_RENDER_PARAMS);
    const [profileBaseShiftValue, setProfileBaseShiftValue] = useState(0);
    const [advancedOpen, setAdvancedOpen] = useState(false);
    const [busy, setBusy] = useState(false);
    const [error, setError] = useState<string | null>(null);

    const persistedReadMappingJobId = typeof viewerSession?.signal_state.read_mapping_job_id === 'string'
        ? viewerSession.signal_state.read_mapping_job_id
        : null;
    const persistedReferenceMappingJobId = typeof viewerSession?.signal_state.reference_mapping_job_id === 'string'
        ? viewerSession.signal_state.reference_mapping_job_id
        : null;
    const activeRawRepresentationId = viewerSession
        ? viewerSession.raw_representation_id
        : capabilities?.resolved.raw_representation_id || null;
    const externalMoveSources = useMemo(
        () => moveSources.filter((item) => item.external_registration_receipt_id),
        [moveSources],
    );
    const displayedActiveExternalMoveSource = useMemo(() => {
        const resolvedMoveSourceId = capabilities?.resolved.move_source_id || registeredExternalMoveSourceId;
        return externalMoveSources.find((item) => item.move_source_id === resolvedMoveSourceId && item.state === 'ready')
            || [...externalMoveSources]
                .filter((item) => item.state === 'ready')
                .sort((left, right) => right.attempt_number - left.attempt_number)[0]
            || null;
    }, [capabilities?.resolved.move_source_id, externalMoveSources, registeredExternalMoveSourceId]);
    const externalMoveSourceHistory = useMemo(
        () => externalMoveSources.filter((item) => item.move_source_id !== displayedActiveExternalMoveSource?.move_source_id),
        [displayedActiveExternalMoveSource?.move_source_id, externalMoveSources],
    );

    // Failed job-sourced move tables (e.g. rejected by a since-fixed validator) can be re-validated.
    const retryableJobMoveSources = useMemo(
        () => moveSources.filter((item) => (
            item.source_job_id
            && item.state === 'failed'
            && item.attempt_number < 3
            && !moveSources.some((candidate) => candidate.predecessor_move_source_id === item.move_source_id)
        )),
        [moveSources],
    );

    const identityKey = `${datasetId}:${runId}:${observedGeneration}:${alignmentJobId}:${alignmentSession?.session_id || ''}:${referenceRevisionId || ''}:${viewerSession?.viewer_session_id || ''}`;
    const viewerAlignmentSessionId = alignmentSession?.ready && alignmentSession.session_id && referenceRevisionId
        ? alignmentSession.session_id
        : null;
    const viewerReferenceRevisionId = viewerAlignmentSessionId ? referenceRevisionId : null;

    const replaceViewJob = useCallback((next: OntSignalViewJob | null) => {
        const nextId = next?.view_job_id || null;
        if (nextId !== viewJobIdRef.current) {
            viewJobIdRef.current = nextId;
            viewJobGenerationRef.current += 1;
        }
        setViewJob(next);
    }, []);

    const replaceArtifactUrl = useCallback((next: string | null) => {
        const current = artifactUrlRef.current;
        if (current === next) return;
        artifactUrlRef.current = next;
        if (current) URL.revokeObjectURL(current);
        setArtifactUrl(next);
    }, []);

    const refreshAuthorities = useCallback(async () => {
        const generation = identityRef.current;
        const snapshot = await fetchAndValidateAuthorities({
            runId,
            observedGeneration,
            alignmentJobId,
            alignmentSession,
            referenceRevisionId,
            viewerSession,
            persistedReadMappingJobId,
            persistedReferenceMappingJobId,
            isCurrent: () => generation === identityRef.current,
        });
        if (!snapshot) return;
        setCapabilities(snapshot.capabilities);
        setMoveSources(snapshot.moveSources);
        setRegisteredExternalMoveSourceId((current) => {
            const currentStillActive = current !== null && snapshot.moveSources.some((item) => (
                item.move_source_id === current
                && (item.state === 'requested' || item.state === 'running')
            ));
            return currentStillActive ? current : snapshot.resumableExternalSourceId;
        });
        setProfiles(snapshot.profiles);
        setExternalMoveBamCandidates(snapshot.externalMoveBamCandidates);
        setExternalMoveBamAvailability(snapshot.externalMoveBamAvailability);
        setExternalMoveBamCandidateId((current) => (
            snapshot.externalMoveBamCandidates.some((item) => item.candidate_id === current)
                ? current
                : snapshot.externalMoveBamCandidates[0]?.candidate_id || ''
        ));
        setReadMapping(snapshot.readMapping);
        setReferenceMapping(snapshot.referenceMapping);
        setCalibration(snapshot.calibration);
        // eslint-disable-next-line react-hooks/exhaustive-deps
    }, [
        alignmentJobId,
        alignmentSession?.session_id,
        observedGeneration,
        persistedReadMappingJobId,
        persistedReferenceMappingJobId,
        referenceRevisionId,
        runId,
        viewerSession?.alignment_job_id,
        viewerSession?.alignment_session_id,
        viewerSession?.mapping_profile_id,
        viewerSession?.move_source_id,
        viewerSession?.observed_generation,
        viewerSession?.raw_representation_id,
        viewerSession?.reference_revision_id,
        viewerSession?.run_id,
        viewerSession?.viewer_session_id,
    ]);

    useEffect(() => {
        identityRef.current += 1;
        setCapabilities(null);
        setExternalMoveBamCandidates([]);
        setExternalMoveBamCandidateId('');
        setExternalMoveBamMoleculeType('dna');
        setExternalMoveBamAvailability(null);
        setMoveSources([]);
        setRegisteredExternalMoveSourceId(null);
        setProfiles([]);
        setCalibration(null);
        setReadMapping(null);
        setReferenceMapping(null);
        replaceViewJob(null);
        replaceArtifactUrl(null);
        setSelectedRead(null);
        setEligibleReads([]);
        setReadId('');
        setContig('');
        setStart('');
        setEnd('');
        setMode('read');
        setRenderParams(DEFAULT_ONT_SIGNAL_RENDER_PARAMS);
        setProfileBaseShiftValue(0);
        setBusy(false);
        setError(null);
        const generation = identityRef.current;
        void refreshAuthorities().catch((reason) => {
            if (generation === identityRef.current) setError(message(reason));
        });
    }, [identityKey, refreshAuthorities, replaceArtifactUrl, replaceViewJob]);

    useEffect(() => () => {
        identityRef.current += 1;
        artifactRequestGenerationRef.current += 1;
        const current = artifactUrlRef.current;
        artifactUrlRef.current = null;
        if (current) URL.revokeObjectURL(current);
    }, []);

    // A session opens on its saved region; after that only an IGV move changes the region.
    // Saving must not pull the region back to wherever IGV happens to be (often the whole contig).
    const currentLocusKey = currentLocus ? `${currentLocus.contig}:${currentLocus.start}:${currentLocus.end}` : '';
    const lastIgvLocusRef = useRef<string | null>(null);
    useEffect(() => {
        const saved = viewerSession?.contig && viewerSession.locus_start && viewerSession.locus_end ? {
            contig: viewerSession.contig,
            start: viewerSession.locus_start,
            end: viewerSession.locus_end,
        } : null;
        const locus = saved || currentLocus;
        if (locus) {
            setContig(locus.contig);
            setStart(String(locus.start));
            setEnd(String(locus.end));
        }
        lastIgvLocusRef.current = saved ? (currentLocusKey || 'pending') : currentLocusKey;
        // eslint-disable-next-line react-hooks/exhaustive-deps
    }, [identityKey]);
    const ownIgvMoveRef = useRef<{ contig: string; start: number; end: number } | null>(null);
    const igvOpenedForRef = useRef('');
    useEffect(() => {
        const saved = viewerSession?.contig && viewerSession.locus_start && viewerSession.locus_end ? viewerSession : null;
        if (!saved || !alignmentSession?.ready || igvOpenedForRef.current === identityKey) return;
        igvOpenedForRef.current = identityKey;
        ownIgvMoveRef.current = { contig: saved.contig!, start: saved.locus_start!, end: saved.locus_end! };
        onNavigateIgv(saved.contig!, saved.locus_start!, saved.locus_end!, 'saved signal region');
        // eslint-disable-next-line react-hooks/exhaustive-deps
    }, [identityKey, alignmentSession?.ready]);
    useEffect(() => {
        if (!currentLocus) return;
        const previous = lastIgvLocusRef.current;
        lastIgvLocusRef.current = currentLocusKey;
        const own = ownIgvMoveRef.current;
        ownIgvMoveRef.current = null;
        // IGV reporting back the region we sent it (possibly padded) is not a user move.
        if (own && currentLocus.contig === own.contig && currentLocus.start <= own.start && currentLocus.end >= own.end) return;
        if (previous === currentLocusKey || previous === 'pending') return;
        setContig(currentLocus.contig);
        setStart(String(currentLocus.start));
        setEnd(String(currentLocus.end));
        // eslint-disable-next-line react-hooks/exhaustive-deps
    }, [currentLocusKey]);

    useEffect(() => {
        if (!viewerSession) return;
        setReadId(viewerSession.selected_read_id || '');
        const savedMode = viewerSession.signal_state.mode;
        if (savedMode === 'raw_waveform' || savedMode === 'read' || savedMode === 'reference' || savedMode === 'pileup' || savedMode === 'ideal_comparison') setMode(savedMode);
        if (isRenderParams(viewerSession.signal_state.render_params)) {
            setRenderParams({ ...DEFAULT_ONT_SIGNAL_RENDER_PARAMS, ...viewerSession.signal_state.render_params });
        }
        const savedViewJobId = viewerSession.signal_state.view_job_id;
        if (typeof savedViewJobId === 'string' && savedViewJobId) {
            const generation = identityRef.current;
            const viewGeneration = viewJobGenerationRef.current;
            void fetchOntSignalView(savedViewJobId).then((job) => {
                if (
                    generation === identityRef.current
                    && viewGeneration === viewJobGenerationRef.current
                ) replaceViewJob(job);
            }).catch((reason) => {
                if (
                    generation === identityRef.current
                    && viewGeneration === viewJobGenerationRef.current
                ) setError(message(reason));
            });
        }
        // eslint-disable-next-line react-hooks/exhaustive-deps
    }, [replaceViewJob, viewerSession?.viewer_session_id]);

    useEffect(() => {
        if (viewerSession || !datasetId || !runId || !observedGeneration || !alignmentJobId) return;
        const createKey = identityKey;
        if (viewerCreateKeyRef.current === createKey) return;
        viewerCreateKeyRef.current = createKey;
        const generation = identityRef.current;
        void createOntSignalViewerSession({
            dataset_id: datasetId,
            run_id: runId,
            observed_generation: observedGeneration,
            alignment_job_id: alignmentJobId,
            alignment_session_id: viewerAlignmentSessionId,
            reference_revision_id: viewerReferenceRevisionId,
            contig: currentLocus?.contig || null,
            locus_start: currentLocus?.start || null,
            locus_end: currentLocus?.end || null,
            selected_read_id: readId.trim() || null,
            igv_state: igvState,
            signal_state: {
                mode,
                render_params: renderParams,
                view_job_id: viewJob?.view_job_id || null,
                read_mapping_job_id: readMapping?.mapping_job_id || null,
                reference_mapping_job_id: referenceMapping?.mapping_job_id || null,
            },
        }).then((created) => {
            if (generation === identityRef.current) onViewerSessionChange(created);
        }).catch((reason) => {
            if (generation === identityRef.current) {
                viewerCreateKeyRef.current = '';
                setError(`Viewer session could not be persisted: ${message(reason)}`);
            }
        });
    }, [alignmentJobId, alignmentSession?.ready, alignmentSession?.session_id, currentLocus?.contig, currentLocus?.end, currentLocus?.start, datasetId, identityKey, igvState, mode, observedGeneration, onViewerSessionChange, readId, readMapping?.mapping_job_id, referenceMapping?.mapping_job_id, referenceRevisionId, renderParams, runId, viewJob?.view_job_id, viewerAlignmentSessionId, viewerReferenceRevisionId, viewerSession]);

    const activeExternalMoveSource = useMemo(() => (
        registeredExternalMoveSourceId
            ? moveSources.find((item) => item.move_source_id === registeredExternalMoveSourceId
                && item.external_registration_receipt_id
                && (item.state === 'requested' || item.state === 'running')) ?? null
            : null
    ), [moveSources, registeredExternalMoveSourceId]);

    useWorkbenchPolling({
        runId, observedGeneration, identityRef, artifactRequestGenerationRef,
        viewJobGenerationRef, viewJobIdRef, activeExternalMoveSource,
        readMapping, referenceMapping, calibration, viewJob,
        setMoveSources, setReadMapping, setReferenceMapping, setCalibration,
        replaceViewJob, replaceArtifactUrl, setError, refreshAuthorities,
    });

    const compatibleSource = useMemo(() => {
        const resolvedId = viewerSession
            ? viewerSession.move_source_id
            : capabilities?.resolved.move_source_id;
        return resolvedId ? moveSources.find((item) => item.move_source_id === resolvedId) || null : null;
        // eslint-disable-next-line react-hooks/exhaustive-deps
    }, [capabilities?.resolved.move_source_id, moveSources, viewerSession?.move_source_id, viewerSession?.viewer_session_id]);

    const compatibleProfile = useMemo(() => {
        const resolvedId = viewerSession
            ? viewerSession.mapping_profile_id || readMapping?.mapping_profile_id || referenceMapping?.mapping_profile_id
            : capabilities?.resolved.mapping_profile_id;
        return profiles.find((item) => item.mapping_profile_id === resolvedId)
            || (!viewerSession && profiles.find((item) => compatibleSource
                && item.basecall_model_id === compatibleSource.basecall_model_id
                && item.molecule_type === compatibleSource.molecule_type
                && item.primary_alignment_policy === 'primary_only'
                && item.minimum_mapq === 0
                && item.include_supplementary === false
                && item.read_set_selection === 'immutable_full_set'
                && calibration?.artifact
                && item.calibration_artifact_id === calibration.artifact.calibration_artifact_id))
            || null;
        // eslint-disable-next-line react-hooks/exhaustive-deps
    }, [calibration?.artifact, capabilities?.resolved.mapping_profile_id, compatibleSource, profiles, readMapping?.mapping_profile_id, referenceMapping?.mapping_profile_id, viewerSession?.mapping_profile_id, viewerSession?.viewer_session_id]);

    const canPrepareReference = Boolean(referenceRevisionId && alignmentSession?.ready);
    const squiggleStep = computeSquiggleStep({
        activeRawRepresentationId, compatibleSource, compatibleProfile, capabilities,
        calibration, readMapping, referenceMapping, canPrepareReference,
    });
    const mappingForMode = mode === 'raw_waveform' ? null : mode === 'read' ? readMapping : referenceMapping;
    const mappingArtifact = mappingForMode?.artifacts.find((item) => (
        mode === 'read' ? item.kind === 'reform_paf' : item.kind === 'realign_paf'
    )) || null;
    const filteredEligibleReads = useMemo(
        () => filterAlignmentReads(eligibleReads, readFilterPreset, readSearch),
        [eligibleReads, readFilterPreset, readSearch],
    );

    const actions = useWorkbenchActions({
        runId, observedGeneration, alignmentJobId, alignmentSession, referenceRevisionId,
        viewerSession, igvState, onViewerSessionChange, onNavigateIgv,
        identityKey, identityRef, activeRawRepresentationId, externalMoveBamCandidateId,
        externalMoveBamMoleculeType, compatibleSource, compatibleProfile, calibration,
        readMapping, referenceMapping, persistedReadMappingJobId, persistedReferenceMappingJobId,
        viewJob, profileBaseShiftValue, canPrepareReference, busy, mode, mappingArtifact,
        readId, contig, start, end, renderParams, selectedRead, filteredEligibleReads,
        setBusy, setError, setRegisteredExternalMoveSourceId, setMoveSources, setProfiles,
        setCalibration, setReadMapping, setReferenceMapping, setSelectedRead, setEligibleReads,
        setReadId, replaceViewJob, replaceArtifactUrl, refreshAuthorities,
    });

    return {
        capabilities, externalMoveBamCandidates, externalMoveBamCandidateId, setExternalMoveBamCandidateId,
        externalMoveBamMoleculeType, setExternalMoveBamMoleculeType, externalMoveBamAvailability,
        moveSources, displayedActiveExternalMoveSource, externalMoveSourceHistory, retryableJobMoveSources,
        calibration, preparationMode, setPreparationMode, readMapping, referenceMapping,
        persistedReferenceMappingJobId, viewJob, artifactUrl, selectedRead, setSelectedRead,
        eligibleReads, filteredEligibleReads, readFilterPreset, setReadFilterPreset,
        readSearch, setReadSearch, readId, setReadId, contig, setContig, start, setStart, end, setEnd,
        mode, setMode, renderParams, setRenderParams, profileBaseShiftValue, setProfileBaseShiftValue,
        advancedOpen, setAdvancedOpen, busy, error, activeRawRepresentationId, identityKey,
        compatibleSource, compatibleProfile, squiggleStep, mappingForMode, mappingArtifact,
        ...actions,
    };
}
