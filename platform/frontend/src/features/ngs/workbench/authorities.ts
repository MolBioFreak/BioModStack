import {
    fetchOntExternalMoveBamCandidates,
    fetchOntMoveSources,
    fetchOntSignalCalibration,
    fetchOntSignalMapping,
    fetchOntSignalMappingProfiles,
    fetchOntSignalWorkbenchCapabilities,
    type OntExternalMoveBamCandidate,
    type OntMoveTableSource,
    type OntSignalCalibrationJob,
    type OntSignalMappingJob,
    type OntSignalMappingMode,
    type OntSignalMappingProfile,
    type OntSignalViewerSession,
    type OntSignalWorkbenchCapabilities,
} from '../../../lib/api';
import { type AlignmentSession } from '../../../lib/ngsAlignmentSession';

export interface WorkbenchAuthoritySnapshot {
    capabilities: OntSignalWorkbenchCapabilities;
    moveSources: OntMoveTableSource[];
    profiles: OntSignalMappingProfile[];
    externalMoveBamCandidates: OntExternalMoveBamCandidate[];
    externalMoveBamAvailability: string | null;
    resumableExternalSourceId: string | null;
    readMapping: OntSignalMappingJob | null;
    referenceMapping: OntSignalMappingJob | null;
    calibration: OntSignalCalibrationJob | null;
}

export interface FetchAuthoritiesParams {
    runId: string;
    observedGeneration: number;
    alignmentJobId: string;
    alignmentSession: AlignmentSession | null;
    referenceRevisionId: string | null;
    viewerSession: OntSignalViewerSession | null;
    persistedReadMappingJobId: string | null;
    persistedReferenceMappingJobId: string | null;
    isCurrent: () => boolean;
}

export async function fetchAndValidateAuthorities(
    params: FetchAuthoritiesParams,
): Promise<WorkbenchAuthoritySnapshot | null> {
    const {
        runId,
        observedGeneration,
        alignmentJobId,
        alignmentSession,
        referenceRevisionId,
        viewerSession,
        persistedReadMappingJobId,
        persistedReferenceMappingJobId,
        isCurrent,
    } = params;
    const [nextCapabilities, sourcePayload, profilePayload, externalCandidateResult] = await Promise.all([
        fetchOntSignalWorkbenchCapabilities(
            runId,
            observedGeneration,
            alignmentSession?.session_id && referenceRevisionId ? {
                alignment_job_id: alignmentJobId,
                alignment_session_id: alignmentSession.session_id,
                reference_revision_id: referenceRevisionId,
            } : null,
        ),
        fetchOntMoveSources(runId, observedGeneration),
        fetchOntSignalMappingProfiles(),
        fetchOntExternalMoveBamCandidates().then(
            (payload) => ({ payload, unavailable: null }),
            () => ({ payload: { items: [] as OntExternalMoveBamCandidate[] }, unavailable: 'External move-BAM source is unavailable.' }),
        ),
    ]);
    if (!isCurrent()) return null;
    const resumableExternalSource = [...sourcePayload.items]
        .filter((item) => (
            (item.state === 'requested' || item.state === 'running')
            && item.external_registration_receipt_id !== null
        ))
        .sort((left, right) => right.attempt_number - left.attempt_number)[0] ?? null;
    const resolvedMatchesPersistedAuthority = !viewerSession || (
        nextCapabilities.resolved.raw_representation_id === viewerSession.raw_representation_id
        && nextCapabilities.resolved.move_source_id === viewerSession.move_source_id
        && nextCapabilities.resolved.mapping_profile_id === viewerSession.mapping_profile_id
    );
    const resolvedMatchesPersistedRawMove = !viewerSession || (
        nextCapabilities.resolved.raw_representation_id === viewerSession.raw_representation_id
        && nextCapabilities.resolved.move_source_id === viewerSession.move_source_id
    );
    const readJobId = persistedReadMappingJobId
        || (resolvedMatchesPersistedAuthority ? nextCapabilities.resolved.signal_to_read_mapping_job_id : null);
    const referenceJobId = persistedReferenceMappingJobId
        || (resolvedMatchesPersistedAuthority ? nextCapabilities.resolved.signal_to_reference_mapping_job_id : null);
    const calibrationJobId = resolvedMatchesPersistedRawMove
        ? nextCapabilities.resolved.calibration_job_id
        : null;
    const [nextReadMapping, nextReferenceMapping, nextCalibration] = await Promise.all([
        readJobId ? fetchOntSignalMapping(readJobId) : Promise.resolve(null),
        referenceJobId ? fetchOntSignalMapping(referenceJobId) : Promise.resolve(null),
        calibrationJobId ? fetchOntSignalCalibration(calibrationJobId) : Promise.resolve(null),
    ]);
    if (!isCurrent()) return null;
    const expectedRawRepresentationId = viewerSession
        ? viewerSession.raw_representation_id
        : nextCapabilities.resolved.raw_representation_id;
    const expectedMoveSourceId = viewerSession
        ? viewerSession.move_source_id
        : nextCapabilities.resolved.move_source_id;
    const expectedMappingProfileId = viewerSession
        ? viewerSession.mapping_profile_id
        : nextCapabilities.resolved.mapping_profile_id;
    const mappingMatchesAuthority = (
        mapping: OntSignalMappingJob | null,
        expectedJobId: string | null,
        expectedMode: OntSignalMappingMode,
    ) => {
        if (!mapping) return expectedJobId === null;
        if (
            mapping.mapping_job_id !== expectedJobId
            || mapping.mode !== expectedMode
            || mapping.run_id !== runId
            || mapping.observed_generation !== observedGeneration
            || mapping.raw_representation_id !== expectedRawRepresentationId
            || mapping.move_source_id !== expectedMoveSourceId
            || mapping.mapping_profile_id !== expectedMappingProfileId
        ) return false;
        if (expectedMode === 'signal_to_read') {
            return mapping.reference_revision_id === null
                && mapping.alignment_job_id === null
                && mapping.alignment_session_id === null
                && mapping.parent_mapping_job_id === null;
        }
        // A retained signal view can reopen before its independent IGV
        // session has loaded. Use the saved session's exact tuple then;
        // a supplied current alignment still takes precedence.
        return mapping.alignment_job_id === (alignmentJobId || viewerSession?.alignment_job_id || null)
            && mapping.alignment_session_id === (alignmentSession?.session_id ?? viewerSession?.alignment_session_id ?? null)
            && mapping.reference_revision_id === referenceRevisionId;
    };
    if (
        !mappingMatchesAuthority(nextReadMapping, readJobId, 'signal_to_read')
        || !mappingMatchesAuthority(nextReferenceMapping, referenceJobId, 'signal_to_reference')
        || (nextReferenceMapping !== null && (
            nextReadMapping === null
            || nextReferenceMapping.parent_mapping_job_id !== nextReadMapping.mapping_job_id
        ))
    ) {
        throw new Error('Mapping job tuple does not match the viewer immutable authority.');
    }
    return {
        capabilities: nextCapabilities,
        moveSources: sourcePayload.items,
        profiles: profilePayload.items,
        externalMoveBamCandidates: externalCandidateResult.payload.items,
        externalMoveBamAvailability: externalCandidateResult.unavailable,
        resumableExternalSourceId: resumableExternalSource?.move_source_id ?? null,
        readMapping: nextReadMapping,
        referenceMapping: nextReferenceMapping,
        calibration: nextCalibration,
    };
}
