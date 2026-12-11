import { api } from './http';
import { apiData } from './httpInternal';
import type { OntSignalComparisonCreateRequest, OntSignalComparisonJob, OntSignalComparisonPreview, OntSignalComparisonRequest, OntSignalComparisonReview, OntSignalViewerSession, OntSignalViewerSessionCreate, OntSignalViewerSessionUpdate } from './ontSignalComparisonTypes';
import type { OntExternalMoveBamCandidate, OntMoveTableSource, OntSignalCalibrationJob, OntSignalCapabilityAuthority, OntSignalMappingJob, OntSignalMappingMode, OntSignalMappingProfile, OntSignalRenderParams, OntSignalViewJob, OntSignalViewMode, OntSignalWorkbenchCapabilities } from './ontSignalTypes';

export const DEFAULT_ONT_SIGNAL_RENDER_PARAMS: OntSignalRenderParams = {
    strand: 'forward',
    signal_units: 'pA',
    scale: 'none',
    base_shift_source: 'profile',
    base_shift_value: 0,
    fixed_width: false,
    base_width: 10,
    point_size: 0.5,
    base_limit: 1000,
    signal_sample_limit: 100_000,
    pileup_read_limit: 20,
    loose_bound: false,
    show_samples: true,
    show_base_colours: true,
    remove_signal_outliers: false,
    managed_bed_artifact_id: null,
};

const signalWorkbenchRoot = '/api/ont/signal-workbench';

export interface OntExternalAlignmentJob {
    job_id: string;
    name: string;
    status: string;
    dataset_id: string;
    run_id: string;
    observed_generation: number;
    move_source_id: string;
    reference_revision_id: string;
}

/** Aligns an imported file's basecalls (a validated move BAM) to one Project reference, so its squiggle views can open. */
export const createOntExternalAlignmentJob = (request: {
    move_source_id: string;
    reference_revision_id: string;
    global_domain_experiment_id: string;
    molbio_ngs_state_revision_id: string;
    name: string;
}) => apiData(api.post<OntExternalAlignmentJob>(`${signalWorkbenchRoot}/external-alignment-jobs`, request));

export const fetchOntSignalWorkbenchCapabilities = (
    runId: string,
    observedGeneration: number,
    authority: OntSignalCapabilityAuthority | null,
) => apiData(api.get<OntSignalWorkbenchCapabilities>(
    `${signalWorkbenchRoot}/runs/${encodeURIComponent(runId)}/generations/${observedGeneration}/capabilities`,
    { params: authority || undefined },
));

export const fetchOntMoveSources = (runId: string, observedGeneration: number, signal?: AbortSignal) =>
    apiData(api.get<{ items: OntMoveTableSource[] }>(`${signalWorkbenchRoot}/runs/${encodeURIComponent(runId)}/generations/${observedGeneration}/move-sources`, { signal }));

export const fetchOntExternalMoveBamCandidates = () =>
    apiData(api.get<{ items: OntExternalMoveBamCandidate[] }>(`${signalWorkbenchRoot}/external-move-bam-candidates`));

export const registerOntExternalMoveBamCandidate = (
    runId: string,
    observedGeneration: number,
    request: {
        candidate_id: string;
        raw_representation_id: string;
        molecule_type: 'dna' | 'rna';
    },
) => apiData(api.post<OntMoveTableSource>(
    `${signalWorkbenchRoot}/runs/${encodeURIComponent(runId)}/generations/${observedGeneration}/external-move-bam-candidates/register`,
    request,
));

export const registerOntMoveSource = (runId: string, observedGeneration: number, request: {
    raw_representation_id: string;
    input_file_id?: string | null;
    molecule_type: 'dna' | 'rna';
    source_job_id: string;
}) => apiData(api.post<OntMoveTableSource>(`${signalWorkbenchRoot}/runs/${encodeURIComponent(runId)}/generations/${observedGeneration}/move-sources`, request));

export const createOntFreshMoveSourceAttempt = (predecessorMoveSourceId: string) =>
    apiData(api.post<OntMoveTableSource>(
        `${signalWorkbenchRoot}/move-sources/${encodeURIComponent(predecessorMoveSourceId)}/fresh-attempt`,
        {},
    ));

export const fetchOntSignalMappingProfiles = () =>
    apiData(api.get<{ items: OntSignalMappingProfile[] }>(`${signalWorkbenchRoot}/mapping-profiles`));

export const createOntSignalMappingProfile = (request: {
    name: string;
    molecule_type: 'dna' | 'rna';
    basecall_model_id: string;
    kmer_length: number;
    signal_move_offset: number;
    base_shift_value: number;
    parameter_source: 'approved_calibration';
    calibration_artifact_id: string;
    primary_alignment_policy: 'primary_only';
    minimum_mapq: 0;
    include_supplementary: false;
    read_set_selection: 'immutable_full_set';
    approval_receipt: Record<string, unknown>;
    approved_by: string | null;
}) => apiData(api.post<OntSignalMappingProfile>(`${signalWorkbenchRoot}/mapping-profiles`, request));

export const createOntSignalCalibration = (runId: string, observedGeneration: number, request: {
    raw_representation_id: string;
    move_source_id: string;
    sample_count: number;
}) => apiData(api.post<OntSignalCalibrationJob>(`${signalWorkbenchRoot}/runs/${encodeURIComponent(runId)}/generations/${observedGeneration}/calibrations`, request));

export const fetchOntSignalCalibration = (calibrationJobId: string, signal?: AbortSignal) =>
    apiData(api.get<OntSignalCalibrationJob>(`${signalWorkbenchRoot}/calibrations/${encodeURIComponent(calibrationJobId)}`, { signal }));

export const cancelOntSignalCalibration = (calibrationJobId: string) =>
    apiData(api.post<OntSignalCalibrationJob>(`${signalWorkbenchRoot}/calibrations/${encodeURIComponent(calibrationJobId)}/cancel`));

export const createOntSignalMapping = (runId: string, observedGeneration: number, request: {
    mode: OntSignalMappingMode;
    raw_representation_id: string;
    move_source_id: string;
    mapping_profile_id: string;
    reference_revision_id: string | null;
    alignment_job_id: string | null;
    alignment_session_id: string | null;
}) => apiData(api.post<OntSignalMappingJob>(`${signalWorkbenchRoot}/runs/${encodeURIComponent(runId)}/generations/${observedGeneration}/mappings`, request));

export const fetchOntSignalMapping = (mappingJobId: string, signal?: AbortSignal) =>
    apiData(api.get<OntSignalMappingJob>(`${signalWorkbenchRoot}/mappings/${encodeURIComponent(mappingJobId)}`, { signal }));

export const cancelOntSignalMapping = (mappingJobId: string) =>
    apiData(api.post<OntSignalMappingJob>(`${signalWorkbenchRoot}/mappings/${encodeURIComponent(mappingJobId)}/cancel`));

export const createOntSignalView = (request: {
    mapping_artifact_id: string;
    mode: OntSignalViewMode;
    read_id: string | null;
    reference_contig: string | null;
    reference_start: number | null;
    reference_end: number | null;
    render_params: OntSignalRenderParams;
}) => apiData(api.post<OntSignalViewJob>(`${signalWorkbenchRoot}/views`, request));

export const fetchOntSignalView = (viewJobId: string, signal?: AbortSignal) =>
    apiData(api.get<OntSignalViewJob>(`${signalWorkbenchRoot}/views/${encodeURIComponent(viewJobId)}`, { signal }));

export const cancelOntSignalView = (viewJobId: string) =>
    apiData(api.post<OntSignalViewJob>(`${signalWorkbenchRoot}/views/${encodeURIComponent(viewJobId)}/cancel`));

export const fetchOntSignalViewArtifact = (viewJobId: string, artifactId: string, signal?: AbortSignal) =>
    apiData(api.get<Blob>(`${signalWorkbenchRoot}/views/${encodeURIComponent(viewJobId)}/artifacts/${encodeURIComponent(artifactId)}`, {
        responseType: 'blob',
        withCredentials: false,
        signal,
    }));

export const previewOntSignalIdealComparison = (request: OntSignalComparisonRequest) =>
    apiData(api.post<OntSignalComparisonPreview>(`${signalWorkbenchRoot}/comparisons/preview`, request));

export const createOntSignalIdealComparison = (request: OntSignalComparisonCreateRequest) =>
    apiData(api.post<OntSignalComparisonJob>(`${signalWorkbenchRoot}/comparisons`, request));

export const fetchOntSignalIdealComparison = (comparisonJobId: string, signal?: AbortSignal) =>
    apiData(api.get<OntSignalComparisonJob>(`${signalWorkbenchRoot}/comparisons/${encodeURIComponent(comparisonJobId)}`, { signal }));

export const cancelOntSignalIdealComparison = (comparisonJobId: string) =>
    apiData(api.post<OntSignalComparisonJob>(`${signalWorkbenchRoot}/comparisons/${encodeURIComponent(comparisonJobId)}/cancel`));

export const createFreshOntSignalIdealComparisonAttempt = (comparisonJobId: string) =>
    apiData(api.post<OntSignalComparisonJob>(`${signalWorkbenchRoot}/comparisons/${encodeURIComponent(comparisonJobId)}/fresh-attempt`));

export const fetchOntSignalComparisonArtifact = (comparisonJobId: string, artifactId: string) =>
    apiData(api.get<Blob>(`${signalWorkbenchRoot}/comparisons/${encodeURIComponent(comparisonJobId)}/artifacts/${encodeURIComponent(artifactId)}`, {
        responseType: 'blob', withCredentials: false,
    }));

export const createOntSignalComparisonReview = (comparisonJobId: string, request: {
    predecessor_review_id: string | null; review_question: string;
    required_outcome: OntSignalComparisonReview['required_outcome']; note: string;
    reviewed_start: number; reviewed_end: number;
}) => apiData(api.post<OntSignalComparisonReview>(`${signalWorkbenchRoot}/comparisons/${encodeURIComponent(comparisonJobId)}/reviews`, request));

export const fetchOntSignalComparisonReviews = (comparisonJobId: string) =>
    apiData(api.get<{ items: OntSignalComparisonReview[] }>(`${signalWorkbenchRoot}/comparisons/${encodeURIComponent(comparisonJobId)}/reviews`))
        .then((response) => response.items);

export const createOntSignalViewerSession = (request: OntSignalViewerSessionCreate) =>
    apiData(api.post<OntSignalViewerSession>(`${signalWorkbenchRoot}/viewer-sessions`, request));

export const fetchOntSignalViewerSession = (viewerSessionId: string) =>
    apiData(api.get<OntSignalViewerSession>(`${signalWorkbenchRoot}/viewer-sessions/${encodeURIComponent(viewerSessionId)}`));

export const updateOntSignalViewerSession = (
    viewerSessionId: string,
    request: OntSignalViewerSessionUpdate,
    signal?: AbortSignal,
) => apiData(api.patch<OntSignalViewerSession>(
    `${signalWorkbenchRoot}/viewer-sessions/${encodeURIComponent(viewerSessionId)}`,
    request,
    { signal },
));
