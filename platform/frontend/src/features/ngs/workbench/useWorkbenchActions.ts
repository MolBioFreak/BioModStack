import { useEffect, useRef, type Dispatch, type MutableRefObject, type SetStateAction } from 'react';

import {
    cancelOntSignalCalibration,
    cancelOntSignalMapping,
    cancelOntSignalView,
    createOntFreshMoveSourceAttempt,
    createOntSignalCalibration,
    createOntSignalMapping,
    createOntSignalMappingProfile,
    createOntSignalView,
    registerOntExternalMoveBamCandidate,
    updateOntSignalViewerSession,
    type OntMoveTableSource,
    type OntSignalCalibrationJob,
    type OntSignalMappingArtifact,
    type OntSignalMappingJob,
    type OntSignalMappingMode,
    type OntSignalMappingProfile,
    type OntSignalRenderParams,
    type OntSignalViewerIgvUpdateState,
    type OntSignalViewerSession,
    type OntSignalViewJob,
} from '../../../lib/api';
import {
    alignmentReadIgvLocus,
    fetchAlignmentRead,
    fetchAlignmentReads,
    type AlignmentRead,
    type AlignmentSession,
} from '../../../lib/ngsAlignmentSession';
import { TERMINAL_STATES, integer, message, type WorkbenchViewMode } from './types';

interface UseWorkbenchActionsParams {
    runId: string;
    observedGeneration: number;
    alignmentJobId: string;
    alignmentSession: AlignmentSession | null;
    referenceRevisionId: string | null;
    viewerSession: OntSignalViewerSession | null;
    igvState: OntSignalViewerIgvUpdateState;
    onViewerSessionChange: (session: OntSignalViewerSession) => void;
    onNavigateIgv: (contig: string, start: number, end: number, source: string) => void;
    identityKey: string;
    identityRef: MutableRefObject<number>;
    activeRawRepresentationId: string | null;
    externalMoveBamCandidateId: string;
    externalMoveBamMoleculeType: 'dna' | 'rna';
    compatibleSource: OntMoveTableSource | null;
    compatibleProfile: OntSignalMappingProfile | null;
    calibration: OntSignalCalibrationJob | null;
    readMapping: OntSignalMappingJob | null;
    referenceMapping: OntSignalMappingJob | null;
    persistedReadMappingJobId: string | null;
    persistedReferenceMappingJobId: string | null;
    viewJob: OntSignalViewJob | null;
    profileBaseShiftValue: number;
    canPrepareReference: boolean;
    busy: boolean;
    mode: WorkbenchViewMode;
    mappingArtifact: OntSignalMappingArtifact | null;
    readId: string;
    contig: string;
    start: string;
    end: string;
    renderParams: OntSignalRenderParams;
    selectedRead: AlignmentRead | null;
    filteredEligibleReads: AlignmentRead[];
    setBusy: Dispatch<SetStateAction<boolean>>;
    setError: Dispatch<SetStateAction<string | null>>;
    setRegisteredExternalMoveSourceId: Dispatch<SetStateAction<string | null>>;
    setMoveSources: Dispatch<SetStateAction<OntMoveTableSource[]>>;
    setProfiles: Dispatch<SetStateAction<OntSignalMappingProfile[]>>;
    setCalibration: Dispatch<SetStateAction<OntSignalCalibrationJob | null>>;
    setReadMapping: Dispatch<SetStateAction<OntSignalMappingJob | null>>;
    setReferenceMapping: Dispatch<SetStateAction<OntSignalMappingJob | null>>;
    setSelectedRead: Dispatch<SetStateAction<AlignmentRead | null>>;
    setEligibleReads: Dispatch<SetStateAction<AlignmentRead[]>>;
    setReadId: Dispatch<SetStateAction<string>>;
    replaceViewJob: (next: OntSignalViewJob | null) => void;
    replaceArtifactUrl: (next: string | null) => void;
    refreshAuthorities: () => Promise<void>;
}

export function useWorkbenchActions(params: UseWorkbenchActionsParams) {
    const {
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
    } = params;

    const chainReferenceRef = useRef(false);

    const registerExternalMoveBam = async () => {
        if (!activeRawRepresentationId || !externalMoveBamCandidateId) {
            setError('Select an external move-tagged BAM and a ready, indexed BLOW5 dataset.');
            return;
        }
        const generation = identityRef.current;
        setBusy(true);
        setError(null);
        try {
            const created = await registerOntExternalMoveBamCandidate(runId, observedGeneration, {
                candidate_id: externalMoveBamCandidateId,
                raw_representation_id: activeRawRepresentationId,
                molecule_type: externalMoveBamMoleculeType,
            });
            if (generation !== identityRef.current) return;
            setRegisteredExternalMoveSourceId(created.move_source_id);
            setMoveSources((current) => [
                ...current.filter((item) => item.move_source_id !== created.move_source_id),
                created,
            ]);
            if (created.state === 'ready') {
                await refreshAuthorities();
            }
        } catch (reason) {
            if (generation === identityRef.current) setError(message(reason));
        } finally {
            if (generation === identityRef.current) setBusy(false);
        }
    };

    const createFreshExternalMoveSourceAttempt = async (predecessorMoveSourceId: string) => {
        const generation = identityRef.current;
        setBusy(true);
        setError(null);
        try {
            const created = await createOntFreshMoveSourceAttempt(predecessorMoveSourceId);
            if (generation !== identityRef.current) return;
            setRegisteredExternalMoveSourceId(created.move_source_id);
            setMoveSources((current) => [
                ...current.filter((item) => item.move_source_id !== created.move_source_id),
                created,
            ]);
            if (created.state === 'ready') await refreshAuthorities();
        } catch (reason) {
            if (generation === identityRef.current) setError(message(reason));
        } finally {
            if (generation === identityRef.current) setBusy(false);
        }
    };

    const prepareMapping = async (mappingMode: OntSignalMappingMode) => {
        const rawRepresentationId = activeRawRepresentationId;
        if (!rawRepresentationId || !compatibleSource) {
            setError('No compatible indexed BLOW5 and move source are ready.');
            return;
        }
        if (mappingMode === 'signal_to_reference' && (!referenceRevisionId || !alignmentSession?.ready || readMapping?.state !== 'ready')) {
            setError('Signal-to-reference preparation requires the selected managed reference, ready alignment session, and ready signal-to-read mapping.');
            return;
        }
        const generation = identityRef.current;
        setBusy(true);
        setError(null);
        try {
            let profile = compatibleProfile;
            if (!profile) {
                if (!calibration?.artifact || calibration.state !== 'ready') {
                    if (calibration && (calibration.state === 'failed' || calibration.state === 'cancelled')) {
                        throw new Error(`Calibration cannot be approved: ${calibration.reason_code}${calibration.failure_message ? ` — ${calibration.failure_message}` : ''}`);
                    }
                    if (calibration && !TERMINAL_STATES.has(calibration.state)) {
                        throw new Error(`Calibration is ${calibration.state}: ${calibration.reason_code}`);
                    }
                    const createdCalibration = await createOntSignalCalibration(runId, observedGeneration, {
                        raw_representation_id: rawRepresentationId,
                        move_source_id: compatibleSource.move_source_id,
                        sample_count: 100,
                    });
                    if (generation !== identityRef.current) return;
                    setCalibration(createdCalibration);
                    return;
                }
                const evidence = calibration.artifact;
                if (evidence.raw_representation_id !== rawRepresentationId
                    || evidence.move_source_id !== compatibleSource.move_source_id
                    || evidence.basecall_model_id !== compatibleSource.basecall_model_id) {
                    throw new Error('Calibration does not match the selected raw signal, move source, or basecaller.');
                }
                profile = await createOntSignalMappingProfile({
                    name: `Calibrated ${evidence.basecall_model_id}`.slice(0, 255),
                    molecule_type: compatibleSource.molecule_type,
                    basecall_model_id: evidence.basecall_model_id,
                    kmer_length: evidence.recommended_kmer_length,
                    signal_move_offset: evidence.recommended_signal_move_offset,
                    base_shift_value: profileBaseShiftValue,
                    parameter_source: 'approved_calibration',
                    calibration_artifact_id: evidence.calibration_artifact_id,
                    primary_alignment_policy: 'primary_only',
                    minimum_mapq: 0,
                    include_supplementary: false,
                    read_set_selection: 'immutable_full_set',
                    approval_receipt: {
                        approved: true,
                        action: 'fresh_explicit_prepare_click',
                        calibration_artifact_id: evidence.calibration_artifact_id,
                        calibration_artifact_sha256: evidence.artifact_sha256,
                        base_shift_value: profileBaseShiftValue,
                        policy: { primary_alignment_policy: 'primary_only', minimum_mapq: 0, include_supplementary: false, read_set_selection: 'immutable_full_set' },
                    },
                    approved_by: null,
                });
                if (generation !== identityRef.current) return;
                setProfiles((current) => [...current.filter((item) => item.mapping_profile_id !== profile!.mapping_profile_id), profile!]);
            }
            if (!profile) throw new Error('Exact approved mapping profile was not created.');
            const created = await createOntSignalMapping(runId, observedGeneration, {
                mode: mappingMode,
                raw_representation_id: rawRepresentationId,
                move_source_id: compatibleSource.move_source_id,
                mapping_profile_id: profile.mapping_profile_id,
                reference_revision_id: mappingMode === 'signal_to_reference' ? referenceRevisionId : null,
                alignment_job_id: mappingMode === 'signal_to_reference' ? alignmentJobId : null,
                alignment_session_id: mappingMode === 'signal_to_reference' ? alignmentSession?.session_id || null : null,
            });
            if (generation !== identityRef.current) return;
            if (mappingMode === 'signal_to_read') setReadMapping(created);
            else setReferenceMapping(created);
        } catch (reason) {
            if (generation === identityRef.current) setError(message(reason));
        } finally {
            if (generation === identityRef.current) setBusy(false);
        }
    };

    const startSquiggleStep = (action: OntSignalMappingMode) => {
        chainReferenceRef.current = action === 'signal_to_read';
        void prepareMapping(action);
    };

    useEffect(() => {
        if (!chainReferenceRef.current || readMapping?.state !== 'ready' || referenceMapping || !canPrepareReference || busy) return;
        chainReferenceRef.current = false;
        void prepareMapping('signal_to_reference');
        // eslint-disable-next-line react-hooks/exhaustive-deps
    }, [readMapping?.state, referenceMapping, canPrepareReference, busy]);

    useEffect(() => {
        chainReferenceRef.current = false;
    }, [identityKey]);

    const inspectExactRead = async () => {
        const exact = readId.trim();
        if (!exact || !alignmentSession) return;
        const generation = identityRef.current;
        setBusy(true);
        setError(null);
        try {
            const detail = await fetchAlignmentRead(alignmentJobId, alignmentSession.session_id, exact, {
                contig: contig.trim() || undefined,
                start: integer(start) || undefined,
                end: integer(end) || undefined,
            });
            if (generation !== identityRef.current) return;
            setSelectedRead(detail);
            setReadId(detail.read_id);
        } catch (reason) {
            if (generation === identityRef.current) {
                setSelectedRead(null);
                setError(message(reason));
            }
        } finally {
            if (generation === identityRef.current) setBusy(false);
        }
    };

    const loadLocusReads = async () => {
        const locusStart = integer(start);
        const locusEnd = integer(end);
        if (!alignmentSession || !contig.trim() || !locusStart || !locusEnd || locusEnd < locusStart) {
            setError('A complete 1-based reference locus is required.');
            return;
        }
        const generation = identityRef.current;
        setBusy(true);
        setError(null);
        try {
            const page = await fetchAlignmentReads(alignmentJobId, alignmentSession.session_id, {
                contig: contig.trim(),
                start: locusStart,
                end: locusEnd,
                limit: 200,
            });
            if (generation !== identityRef.current) return;
            setEligibleReads(page.reads);
            if (page.reads.length > 0 && !page.reads.some((item) => item.read_id === readId.trim())) {
                setReadId(page.reads[0].read_id);
                setSelectedRead(page.reads[0]);
            }
        } catch (reason) {
            if (generation === identityRef.current) {
                setEligibleReads([]);
                setError(message(reason));
            }
        } finally {
            if (generation === identityRef.current) setBusy(false);
        }
    };

    const moveRead = (delta: number) => {
        if (filteredEligibleReads.length === 0) return;
        const currentIndex = filteredEligibleReads.findIndex((item) => item.read_id === readId.trim());
        const nextIndex = Math.min(filteredEligibleReads.length - 1, Math.max(0, (currentIndex < 0 ? 0 : currentIndex) + delta));
        const next = filteredEligibleReads[nextIndex];
        setReadId(next.read_id);
        setSelectedRead(next);
    };

    const render = async () => {
        if (mode === 'raw_waveform' || mode === 'ideal_comparison') return;
        const locusStart = integer(start);
        const locusEnd = integer(end);
        if (!mappingArtifact) {
            setError(`A ready validated ${mode === 'read' ? 'signal-to-read' : 'signal-to-reference'} mapping artifact is required.`);
            return;
        }
        if (mode === 'read' && !readId.trim()) {
            setError('Enter one exact read ID.');
            return;
        }
        if (mode !== 'read' && (!contig.trim() || !locusStart || !locusEnd || locusEnd < locusStart)) {
            setError('Enter one complete bounded 1-based reference locus.');
            return;
        }
        const generation = identityRef.current;
        setBusy(true);
        setError(null);
        replaceArtifactUrl(null);
        try {
            const created = await createOntSignalView({
                mapping_artifact_id: mappingArtifact.mapping_artifact_id,
                mode,
                read_id: mode === 'read' ? readId.trim() : null,
                reference_contig: mode === 'read' ? null : contig.trim(),
                reference_start: mode === 'read' ? null : locusStart,
                reference_end: mode === 'read' ? null : locusEnd,
                render_params: mode === 'pileup' ? { ...renderParams, loose_bound: false } : renderParams,
            });
            if (generation !== identityRef.current) return;
            replaceViewJob(created);
        } catch (reason) {
            if (generation === identityRef.current) setError(message(reason));
        } finally {
            if (generation === identityRef.current) setBusy(false);
        }
    };

    const persistSession = async () => {
        if (!viewerSession) {
            setError('Viewer session creation is still pending.');
            return;
        }
        const generation = identityRef.current;
        setBusy(true);
        setError(null);
        try {
            const saved = await updateOntSignalViewerSession(viewerSession.viewer_session_id, {
                expected_revision: viewerSession.revision,
                contig: contig.trim() || null,
                locus_start: integer(start),
                locus_end: integer(end),
                selected_read_id: readId.trim() || null,
                igv_state: igvState,
                signal_state: {
                    mode,
                    render_params: renderParams,
                    view_job_id: viewJob?.view_job_id || null,
                    read_mapping_job_id: readMapping?.mapping_job_id || persistedReadMappingJobId,
                    reference_mapping_job_id: referenceMapping?.mapping_job_id || persistedReferenceMappingJobId,
                    // Save the receiving view, not a new comparison request. The
                    // child owns the immutable job/settings/review tuple; dropping
                    // it here makes a successful Save erase the reopened result.
                    ...(mode === 'ideal_comparison'
                        && viewerSession.selected_read_id === (readId.trim() || null)
                        && viewerSession.contig === (contig.trim() || null)
                        && viewerSession.locus_start === integer(start)
                        && viewerSession.locus_end === integer(end) ? {
                            comparison_job_id: viewerSession.signal_state.comparison_job_id,
                            comparison_preview_digest: viewerSession.signal_state.comparison_preview_digest,
                            comparison_settings: viewerSession.signal_state.comparison_settings,
                            comparison_review_id: viewerSession.signal_state.comparison_review_id,
                        } : {}),
                },
            });
            if (generation !== identityRef.current) return;
            onViewerSessionChange(saved);
        } catch (reason) {
            if (generation === identityRef.current) setError(message(reason));
        } finally {
            if (generation === identityRef.current) setBusy(false);
        }
    };

    const cancelMappingForIdentity = async (mapping: OntSignalMappingJob, target: 'read' | 'reference') => {
        const generation = identityRef.current;
        try {
            const cancelled = await cancelOntSignalMapping(mapping.mapping_job_id);
            if (generation !== identityRef.current) return;
            if (target === 'read') setReadMapping(cancelled);
            else setReferenceMapping(cancelled);
        } catch (reason) {
            if (generation === identityRef.current) setError(message(reason));
        }
    };

    const cancelCalibrationForIdentity = async (job: OntSignalCalibrationJob) => {
        const generation = identityRef.current;
        try {
            const cancelled = await cancelOntSignalCalibration(job.calibration_job_id);
            if (generation === identityRef.current) setCalibration(cancelled);
        } catch (reason) {
            if (generation === identityRef.current) setError(message(reason));
        }
    };

    const cancelViewForIdentity = async (job: OntSignalViewJob) => {
        const generation = identityRef.current;
        try {
            const cancelled = await cancelOntSignalView(job.view_job_id);
            if (generation === identityRef.current) replaceViewJob(cancelled);
        } catch (reason) {
            if (generation === identityRef.current) setError(message(reason));
        }
    };

    const locateRead = () => {
        const locus = selectedRead ? alignmentReadIgvLocus(selectedRead) : null;
        if (locus) {
            onNavigateIgv(locus.contig, locus.start, locus.end, 'selected raw-signal read');
            return;
        }
        if (!selectedRead?.contig || !selectedRead.start_1based) {
            setError('The selected read has no governed mapped locus.');
            return;
        }
        const readEnd = selectedRead.start_1based + Math.max(1, selectedRead.length || 1) - 1;
        onNavigateIgv(selectedRead.contig, selectedRead.start_1based, readEnd, 'selected raw-signal read');
    };

    const openMappedLocus = () => {
        const locusStart = viewJob?.reference_region?.start || integer(start);
        const locusEnd = viewJob?.reference_region?.end || integer(end);
        const locusContig = viewJob?.reference_region?.contig || contig.trim();
        if (!locusContig || !locusStart || !locusEnd) {
            setError('No mapped reference locus is available.');
            return;
        }
        onNavigateIgv(locusContig, locusStart, locusEnd, 'signal view');
    };

    return {
        registerExternalMoveBam,
        createFreshExternalMoveSourceAttempt,
        prepareMapping,
        startSquiggleStep,
        inspectExactRead,
        loadLocusReads,
        moveRead,
        render,
        persistSession,
        cancelMappingForIdentity,
        cancelCalibrationForIdentity,
        cancelViewForIdentity,
        locateRead,
        openMappedLocus,
    };
}
