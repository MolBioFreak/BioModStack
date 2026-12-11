import { useEffect, useMemo, useRef, useState } from 'react';
import { useQuery, useQueryClient } from '@tanstack/react-query';
import { Link, useNavigate } from 'react-router-dom';
import { savePredictionOperationDetour } from '../lib/binderSelectedRound';
import { sanitizeDisplayValue } from '../lib/blobRefs';

import { MolecularDynamicsNativeSettings } from './MolecularDynamicsNativeSettings';
import { hydrateMolecularDynamicsNative, serializeMolecularDynamicsNativeDraft, type MolecularDynamicsNativeDraft, parseMolecularDynamicsNativePreview, type MolecularDynamicsNativeIntent, type MolecularDynamicsNativePreview } from './molecularDynamicsUiState';
import { ExecutionTargetPicker } from './ExecutionTargetPicker';
import { api, prepareExecutionPlacement, completeCurrentLaunchContext, type MdLaunchPreviewRequest } from '../lib/api';
import { ModelDocumentationLinks } from './ModelDocumentationLinks';
import { Gen2StartingStructure } from './Gen2StartingStructure';
import { Gen2StructureSourceSelector, type Gen2StructureSourceTab } from './Gen2StructureSourceSelector';
import { Gen2StructureReviewPanel } from './Gen2StructureReviewPanel';
import { Gen2PredictionReturnBridge, type Gen2PredictionCandidate, type Gen2PredictionPage } from './Gen2PredictionReturnBridge';
import { Gen2WorkflowControl } from './Gen2WorkflowControl';
import {
    DEFAULT_MOLECULAR_DYNAMICS_FORM,
    applyMolecularDynamicsProfileDefaults,
    buildMolecularDynamicsLaunchIntent,
    formatTitrationPhLadder,
    hydrateMolecularDynamicsForm,
    isConstantPhChemistryProfile,
    parseTitrationPhLadder,
    buildMolecularDynamicsPredictionHandoff,
    buildMolecularDynamicsPredictionRoute,
    estimateMolecularDynamicsScope,
    molecularDynamicsRequestedSettings,
    parseMolecularDynamicsChemistryProfileInventory,
    parseMolecularDynamicsHandoffUserSequence,
    parseMolecularDynamicsHandoffUserSequencePage,
    parseMolecularDynamicsLaunchPreview,
    parseMolecularDynamicsPredictionSourceCandidates,
    parseMolecularDynamicsServerFilePage,
    parseMolecularDynamicsStartingStructureInspection,
    resolveMolecularDynamicsCloneSource,
    molecularDynamicsSourceKey,
    sanitizeRelativeReturnTo,
    storeMolecularDynamicsDraft,
    validateMolecularDynamicsChemistryProfile,
    validateMolecularDynamicsForm,
    type MolecularDynamicsChemistryProfile,
    type MolecularDynamicsForm,
    type MolecularDynamicsLaunchIntent,
    type MolecularDynamicsLaunchPreview,
    type MolecularDynamicsServerFilePage,
    type MolecularDynamicsStartingStructureInspection,
    type MolecularDynamicsStartingStructureRef,
} from './molecularDynamicsUiState';

interface MolecularDynamicsTemplateProps {
    onBack: () => void;
    initialValues?: Record<string, unknown>;
    launchContextId?: string | null;
    onDraftChange?: (draft: Record<string, unknown>) => void;
}

const panelClass = 'rounded-2xl border border-slate-700/80 bg-slate-900/55 p-5 shadow-lg';
const inputClass = 'mt-1 w-full rounded-lg border border-slate-700 bg-slate-950/80 px-3 py-2 text-sm text-slate-100 outline-none transition focus:border-cyan-500 disabled:cursor-not-allowed disabled:opacity-65';
const labelClass = 'block text-xs font-semibold uppercase tracking-[0.12em] text-slate-400';

type SourceMode = 'fixture' | 'rcsb' | 'upload' | 'prediction' | 'design' | 'prior_md_input' | 'server_file' | 'candidate' | 'cm_candidate';

const defaultCmJobName = (label: string | null | undefined, candidateId: string): string => {
    const raw = (label || candidateId).trim().replace(/\s+/g, ' ');
    const clean = raw.replace(/[^A-Za-z0-9._ -]+/g, '-').replace(/^[ ._-]+|[ ._-]+$/g, '').slice(0, 120);
    return clean ? `MD - ${clean}` : `MD - ${candidateId.slice(0, 120)}`;
};

const displayError = (error: unknown, fallback: string): string => {
    if (error && typeof error === 'object') {
        const response = (error as { response?: { data?: { detail?: unknown } } }).response;
        const detail = response?.data?.detail;
        if (detail && typeof detail === 'object' && !Array.isArray(detail) && 'message' in detail && typeof detail.message === 'string') {
            return detail.message;
        }
        if (typeof detail === 'string' && detail.trim()) return detail;
        if (Array.isArray(detail) && detail.length > 0) {
            return detail
                .map((entry) => {
                    if (entry && typeof entry === 'object' && 'msg' in entry) {
                        const loc = Array.isArray((entry as { loc?: unknown[] }).loc)
                            ? (entry as { loc: unknown[] }).loc.filter((part) => part !== 'body').join('.')
                            : '';
                        return loc ? `${loc}: ${String((entry as { msg: unknown }).msg)}` : String((entry as { msg: unknown }).msg);
                    }
                    return String(entry);
                })
                .join('; ');
        }
    }
    return error instanceof Error ? error.message : fallback;
};

const initialForm = (initialValues?: Record<string, unknown>): MolecularDynamicsForm => {
    const cmRequestId = typeof initialValues?.source_cm_request_id === 'string' ? initialValues.source_cm_request_id.trim() : '';
    const cmCandidateId = typeof initialValues?.source_cm_candidate_id === 'string' ? initialValues.source_cm_candidate_id.trim() : '';
    const cmLabel = typeof initialValues?.source_cm_label === 'string' ? initialValues.source_cm_label.trim() : '';
    const fallbackJobName = cmRequestId && cmCandidateId ? defaultCmJobName(cmLabel, cmCandidateId) : DEFAULT_MOLECULAR_DYNAMICS_FORM.jobName;
    return hydrateMolecularDynamicsForm(initialValues, fallbackJobName);
};

function SectionTitle({ children, note }: { children: string; note?: string }) {
    return <div className="mb-4"><h2 className="text-base font-semibold text-slate-100">{children}</h2>{note && <p className="mt-1 text-xs text-slate-500">{note}</p>}</div>;
}

export function MolecularDynamicsTemplate({
    onBack,
    initialValues,
    launchContextId: routeLaunchContextId = null,
    onDraftChange,
}: MolecularDynamicsTemplateProps) {
    const navigate = useNavigate();
    const launchContextId = routeLaunchContextId ?? (typeof initialValues?.md_destination_launch_context_id === 'string' ? initialValues.md_destination_launch_context_id : null);
    const queryClient = useQueryClient();
    const chemistryCatalogQuery = useQuery({
        queryKey: ['molecular-dynamics', 'chemistry-profiles'],
        queryFn: async () => parseMolecularDynamicsChemistryProfileInventory(
            (await api.get<unknown>('/api/molecular-dynamics/chemistry-profiles', { timeout: 10_000 })).data,
        ),
        staleTime: 30_000,
        retry: (failureCount, error) => !String(error).includes('Invalid chemistry profile inventory response') && failureCount < 1,
    });
    const [form, setForm] = useState<MolecularDynamicsForm>(() => initialForm(initialValues));
    const [phLadderText, setPhLadderText] = useState<string>(() => formatTitrationPhLadder(form.ph_values));
    const [phLadderError, setPhLadderError] = useState<string | null>(null);
    const [selectedModelNumber, setSelectedModelNumber] = useState('');
    const [native, setNative] = useState<MolecularDynamicsNativeDraft | null>(() => hydrateMolecularDynamicsNative(initialValues));
    const [nativeEnabled, setNativeEnabled] = useState(() => hydrateMolecularDynamicsNative(initialValues) !== null);
    const nativeModeDrafts = useRef<Partial<Record<'guided' | 'prepared' | 'compiled', MolecularDynamicsNativeDraft>>>({});
    const initialSpec = (initialValues?.md_job_spec ?? initialValues?.md_job_config) as Record<string, unknown> | undefined;
    const initialChemistry = initialSpec?.chemistry as Record<string, unknown> | undefined;
    const initialPreparation = initialSpec?.preparation as Record<string, unknown> | undefined;
    const initialIntent = initialValues?.intent as Record<string, unknown> | undefined;
    const routedPredictionJobId = typeof initialValues?.source_prediction_job_id === 'string'
        ? initialValues.source_prediction_job_id
        : '';
    const routedDesignId = typeof initialValues?.source_design_id === 'string'
        ? initialValues.source_design_id
        : '';
    const routedCmRequestId = typeof initialValues?.source_cm_request_id === 'string'
        ? initialValues.source_cm_request_id.trim()
        : '';
    const routedCmCandidateId = typeof initialValues?.source_cm_candidate_id === 'string'
        ? initialValues.source_cm_candidate_id.trim()
        : '';
    const routedCmLabel = typeof initialValues?.source_cm_label === 'string'
        ? initialValues.source_cm_label.trim()
        : '';
    const isCmCandidateHandoff = Boolean(routedCmRequestId && routedCmCandidateId);
    const routedCmSourceRef = useMemo<MolecularDynamicsStartingStructureRef | null>(
        () => isCmCandidateHandoff
            ? { kind: 'cm_candidate', id: routedCmRequestId, cm_candidate_id: routedCmCandidateId }
            : null,
        [isCmCandidateHandoff, routedCmRequestId, routedCmCandidateId],
    );
    const cmReturnTo = useMemo<string | null>(() => {
        const raw = typeof initialValues?.md_return_to === 'string'
            ? initialValues.md_return_to
            : typeof initialValues?.return_to === 'string'
                ? initialValues.return_to
                : null;
        return sanitizeRelativeReturnTo(raw);
    }, [initialValues?.md_return_to, initialValues?.return_to]);
    const userEditedJobNameRef = useRef<boolean>(Boolean(
        initialValues?.name
        || initialValues?.job_name
        || initialIntent?.name
        || (initialValues?.md_form && typeof initialValues.md_form === 'object' && !Array.isArray(initialValues.md_form)
            && typeof (initialValues.md_form as Record<string, unknown>).jobName === 'string'),
    ));
    const isResultsViewerDesignHandoff = Boolean(routedPredictionJobId && routedDesignId);
    const cloneSource = useMemo(
        () => (isResultsViewerDesignHandoff || isCmCandidateHandoff) ? null : resolveMolecularDynamicsCloneSource(initialValues || {}),
        [initialValues, isResultsViewerDesignHandoff, isCmCandidateHandoff],
    );
    const [selectedProfileId, setSelectedProfileId] = useState(String(initialValues?.md_selected_profile_id ?? native?.input.chemistry_profile_id ?? initialIntent?.chemistry_profile_id ?? initialChemistry?.profile_id ?? initialPreparation?.chemistry_profile_id ?? ''));
    const [selectedProfileDigest, setSelectedProfileDigest] = useState(String(initialValues?.md_selected_profile_digest ?? native?.input.chemistry_profile_sha256 ?? initialIntent?.chemistry_profile_sha256 ?? initialChemistry?.profile_sha256 ?? initialPreparation?.chemistry_profile_sha256 ?? ''));
    const returnedPredictionJobId = cloneSource?.kind === 'design' ? '' : routedPredictionJobId;
    const [sourceMode, setSourceMode] = useState<SourceMode>(
        (initialValues?.md_source_mode as SourceMode | undefined)
        ?? (isCmCandidateHandoff ? 'cm_candidate' : cloneSource?.kind === 'cm_candidate' ? 'cm_candidate' : cloneSource?.kind === 'design' ? 'design' : returnedPredictionJobId ? 'prediction' : 'rcsb'),
    );
    const [inspection, setInspection] = useState<MolecularDynamicsStartingStructureInspection | null>(null);
    const [admissionAuthority, setAdmissionAuthority] = useState<{
        sourceSha256: string;
        profileId: string;
        profileDigest: string;
    } | null>(null);
    const inspectionRequestGenerationRef = useRef(0);
    const activeInspectionShaRef = useRef<string | null>(null);
    const [viewerState, setViewerState] = useState<'idle' | 'loading' | 'loaded' | 'failed'>('idle');
    const [viewerLoadedSha256, setViewerLoadedSha256] = useState<string | null>(null);
    const [viewerError, setViewerError] = useState('');
    const [promotedSha256, setPromotedSha256] = useState<string | null>(null);
    const [sourceBusy, setSourceBusy] = useState(false);
    const [sourceError, setSourceError] = useState('');
    const [rcsbId, setRcsbId] = useState(String(initialValues?.md_rcsb_id ?? ''));
    const [uploadFile, setUploadFile] = useState<File | null>(null);
    const [predictionJobId, setPredictionJobId] = useState(String(initialValues?.md_prediction_job_id ?? returnedPredictionJobId));
    const loadedReturnedPredictionRef = useRef<string | null>(null);
    const loadedCmCandidateRef = useRef<string | null>(null);
    const [predictionPage, setPredictionPage] = useState<Gen2PredictionPage | null>(null);
    const [selectedPredictionCandidate, setSelectedPredictionCandidate] = useState<Gen2PredictionCandidate | null>(null);
    const retainedSequence = initialValues?.md_sequence_snapshot
        ? parseMolecularDynamicsHandoffUserSequence(initialValues.md_sequence_snapshot) : null;
    const [sequence, setSequence] = useState(retainedSequence?.sequence ?? '');
    const [sequenceName, setSequenceName] = useState(retainedSequence?.name ?? 'MD candidate');
    const [sequenceSource, setSequenceSource] = useState<'new' | 'saved'>(initialValues?.md_sequence_source === 'saved' ? 'saved' : 'new');
    const [savedSequenceId, setSavedSequenceId] = useState(retainedSequence?.id ?? '');
    const [designId, setDesignId] = useState(String(initialValues?.md_design_id ?? (cloneSource?.kind === 'design' ? cloneSource.id : '')));
    const [priorMdJobId, setPriorMdJobId] = useState(String(initialValues?.md_prior_job_id ?? (cloneSource?.kind === 'prior_md_input' ? cloneSource.id : '')));
    const [serverSearch, setServerSearch] = useState('');
    const [serverCursor, setServerCursor] = useState<string | null>(null);
    const [sequenceOffset, setSequenceOffset] = useState(0);
    const [requestedPredictionJobId, setRequestedPredictionJobId] = useState('');
    const [predictionCursor, setPredictionCursor] = useState<string | null>(null);
    const [preview, setPreview] = useState<MolecularDynamicsLaunchPreview | MolecularDynamicsNativePreview | null>(null);
    const [previewAuthorityIdentity, setPreviewAuthorityIdentity] = useState<string | null>(null);
    const [previewRequestAuthorityIdentity, setPreviewRequestAuthorityIdentity] = useState<string | null>(null);
    const previewRequestGenerationRef = useRef(0);
    const [isPreviewing, setIsPreviewing] = useState(false);
    const [isSubmitting, setIsSubmitting] = useState(false);
    const [submitError, setSubmitError] = useState('');
    const [placement, setPlacement] = useState(() => prepareExecutionPlacement({
        execution_target_id: Object.hasOwn(initialValues ?? {}, 'execution_target_id')
            ? initialValues!.execution_target_id as string | null : native?.execution_target_id,
        execution_policy: Object.hasOwn(initialValues ?? {}, 'execution_policy')
            ? initialValues!.execution_policy as MolecularDynamicsNativeDraft['execution_policy'] : native?.execution_policy,
    }));
    useEffect(() => {
        const changed = () => setPlacement(current => prepareExecutionPlacement({ execution_policy: current.execution_policy }));
        const policyChanged = () => setPlacement(current => prepareExecutionPlacement({ execution_target_id: current.execution_target_id }));
        window.addEventListener('bms:execution-target-change', changed);
        window.addEventListener('bms:execution-policy-change', policyChanged);
        return () => {
            window.removeEventListener('bms:execution-target-change', changed);
            window.removeEventListener('bms:execution-policy-change', policyChanged);
        };
    }, []);

    const chemistryProfiles = useMemo(
        () => chemistryCatalogQuery.data?.profiles ?? [],
        [chemistryCatalogQuery.data?.profiles],
    );
    const selectedProfile = chemistryProfiles.find((profile) => profile.id === selectedProfileId);
    const isCphmdProfile = isConstantPhChemistryProfile(selectedProfile);
    const profileDigestIsStale = Boolean(selectedProfile && selectedProfile.profile_sha256 !== selectedProfileDigest);
    const constraints = selectedProfile?.launch_constraints;
    const currentPreviewAuthorityIdentity = useMemo(() => JSON.stringify({
        placement, nativeEnabled, native,
        source_ref: inspection?.source_ref ?? null,
        expected_source_sha256: inspection?.identity.sha256 ?? null,
        admission: admissionAuthority,
        inspection_admission: inspection?.admission ?? null,
        viewer_state: viewerState,
        viewer_loaded_sha256: viewerLoadedSha256,
        promoted_sha256: promotedSha256,
        chemistry_profile_id: selectedProfileId,
        chemistry_profile_sha256: selectedProfile?.profile_sha256 ?? null,
        selected_profile_digest: selectedProfileDigest,
        catalog_digest: chemistryCatalogQuery.data?.catalog_digest ?? null,
        name: form.jobName,
        requested_settings: molecularDynamicsRequestedSettings(form),
        launch_context_id: launchContextId,
    }), [
        nativeEnabled, native, placement,
        admissionAuthority,
        chemistryCatalogQuery.data?.catalog_digest,
        form,
        inspection,
        launchContextId,
        promotedSha256,
        selectedProfile,
        selectedProfileDigest,
        selectedProfileId,
        viewerLoadedSha256,
        viewerState,
    ]);
    const currentPreviewAuthorityIdentityRef = useRef(currentPreviewAuthorityIdentity);
    currentPreviewAuthorityIdentityRef.current = currentPreviewAuthorityIdentity;

    const serverFilesQuery = useQuery({
        queryKey: ['molecular-dynamics', 'starting-structures', 'server-files', serverSearch, serverCursor],
        queryFn: async ({ signal }): Promise<MolecularDynamicsServerFilePage> => parseMolecularDynamicsServerFilePage(
            (await api.get<unknown>('/api/molecular-dynamics/starting-structures/server-files', { signal, params: { search: serverSearch, limit: 24, cursor: serverCursor ?? undefined } })).data,
        ),
        enabled: sourceMode === 'server_file',
        retry: false,
    });
    const savedSequencesQuery = useQuery({
        queryKey: ['molecular-dynamics', 'user-sequences', sequenceOffset],
        queryFn: async ({ signal }) => parseMolecularDynamicsHandoffUserSequencePage(
            (await api.get<unknown>('/api/user-sequences', { signal, params: { limit: 24, offset: sequenceOffset } })).data,
        ),
        enabled: sourceMode === 'prediction' && sequenceSource === 'saved',
        retry: false,
    });
    const predictionQuery = useQuery({
        queryKey: ['molecular-dynamics', 'prediction-candidates', requestedPredictionJobId, predictionCursor],
        queryFn: async ({ signal }) => parseMolecularDynamicsPredictionSourceCandidates((await api.get<unknown>(
            `/api/molecular-dynamics/prediction-jobs/${requestedPredictionJobId}/source-candidates`,
            { signal, params: { limit: 24, cursor: predictionCursor ?? undefined } },
        )).data, requestedPredictionJobId),
        enabled: sourceMode === 'prediction' && Boolean(requestedPredictionJobId),
        retry: false,
        refetchInterval: query => sourceMode === 'prediction' && query.state.data && !['completed', 'failed', 'cancelled'].includes(query.state.data.job.status) ? 5_000 : false,
    });
    useEffect(() => {
        if (predictionQuery.data) setPredictionPage(predictionQuery.data);
    }, [predictionQuery.data]);

    useEffect(() => {
        for (const [family, active] of [['prediction-candidates', sourceMode === 'prediction'], ['user-sequences', sourceMode === 'prediction' && sequenceSource === 'saved'], ['starting-structures', sourceMode === 'server_file']] as const) {
            if (!active) void queryClient.cancelQueries({ queryKey: ['molecular-dynamics', family] });
        }
    }, [sourceMode, sequenceSource, queryClient]);
    useEffect(() => () => {
        for (const family of ['prediction-candidates', 'user-sequences', 'starting-structures']) void queryClient.cancelQueries({ queryKey: ['molecular-dynamics', family] });
    }, [queryClient]);

    const invalidatePreview = () => {
        previewRequestGenerationRef.current += 1;
        setPreview(null);
        setPreviewAuthorityIdentity(null);
        setPreviewRequestAuthorityIdentity(null);
        setIsPreviewing(false);
        setSubmitError('');
    };
    const update = <K extends keyof MolecularDynamicsForm>(key: K, value: MolecularDynamicsForm[K]) => {
        invalidatePreview();
        setForm((current) => ({ ...current, [key]: value }));
    };

    useEffect(() => {
        previewRequestGenerationRef.current += 1;
        setPreview(null);
        setPreviewAuthorityIdentity(null);
        setPreviewRequestAuthorityIdentity(null);
        setIsPreviewing(false);
        setSubmitError('');
    }, [currentPreviewAuthorityIdentity]);

    useEffect(() => {
        if (nativeEnabled || !selectedProfile || profileDigestIsStale) return;
        setForm((current) => applyMolecularDynamicsProfileDefaults(current, selectedProfile));
    }, [nativeEnabled, initialValues, profileDigestIsStale, selectedProfile]);

    const inspectSource = async (
        sourceRef: MolecularDynamicsStartingStructureRef,
        chemistryProfile: MolecularDynamicsChemistryProfile | undefined = selectedProfile,
        sourceJobId?: string,
    ) => {
        const requestGeneration = ++inspectionRequestGenerationRef.current;
        const previousInspection = inspection;
        const sameSource = previousInspection != null && molecularDynamicsSourceKey(previousInspection.source_ref) === molecularDynamicsSourceKey(sourceRef);
        setSourceBusy(true);
        setSourceError('');
        setAdmissionAuthority(null);
        activeInspectionShaRef.current = null;
        if (!sameSource) {
            setInspection(null);
            setViewerState('loading');
            setViewerLoadedSha256(null);
            setViewerError('');
            setPromotedSha256(null);
        }
        invalidatePreview();
        try {
            const result = await api.post<unknown>(
                '/api/molecular-dynamics/starting-structures/inspect',
                { source_ref: sourceRef, chemistry_profile_id: chemistryProfile?.id ?? null },
            );
            if (requestGeneration !== inspectionRequestGenerationRef.current) return;
            const parsed = parseMolecularDynamicsStartingStructureInspection(result.data, sourceRef, chemistryProfile?.id);
            if (sourceJobId && parsed.identity.producer_job_id !== sourceJobId) {
                throw new Error('The supplied Design does not belong to the supplied source Job.');
            }
            if (previousInspection && previousInspection.identity.sha256 !== parsed.identity.sha256) {
                setViewerState('loading');
                setViewerLoadedSha256(null);
                setViewerError('');
                setPromotedSha256(null);
            }
            activeInspectionShaRef.current = parsed.identity.sha256;
            setInspection(parsed);
            setAdmissionAuthority(parsed.admission.state === 'admitted' && chemistryProfile
                ? {
                    sourceSha256: parsed.identity.sha256,
                    profileId: chemistryProfile.id,
                    profileDigest: chemistryProfile.profile_sha256,
                }
                : null);
        } catch (error) {
            if (requestGeneration === inspectionRequestGenerationRef.current) {
                setSourceError(displayError(error, 'Starting-structure inspection failed.'));
            }
        } finally {
            if (requestGeneration === inspectionRequestGenerationRef.current) {
                setSourceBusy(false);
            }
        }
    };

    const selectProfile = (profile: MolecularDynamicsChemistryProfile) => {
        setSelectedProfileId(profile.id);
        setSelectedProfileDigest(profile.profile_sha256);
        if (!isConstantPhChemistryProfile(profile)) {
            setPhLadderText('');
            setPhLadderError(null);
        }
        if (!nativeEnabled) setForm((current) => applyMolecularDynamicsProfileDefaults(current, profile));
        invalidatePreview();
        if (inspection && promotedSha256 === inspection.identity.sha256) {
            void inspectSource(inspection.source_ref, profile);
        }
    };

    useEffect(() => {
        if (!cloneSource || (nativeEnabled && native?.input.kind !== 'guided') || !chemistryCatalogQuery.data || inspection || sourceBusy) return;
        setSourceMode(cloneSource.kind === 'managed_fixture' ? 'fixture' : cloneSource.kind);
        void inspectSource(cloneSource, selectedProfile);
        // The clone source is immutable and should be admitted exactly once after catalog hydration.
        // eslint-disable-next-line react-hooks/exhaustive-deps
    }, [chemistryCatalogQuery.data, cloneSource, selectedProfile]);

    const uploadAndInspect = async () => {
        if (!uploadFile) return;
        const requestGeneration = ++inspectionRequestGenerationRef.current;
        setSourceBusy(true);
        setSourceError('');
        setInspection(null);
        setAdmissionAuthority(null);
        activeInspectionShaRef.current = null;
        setViewerState('loading');
        setViewerLoadedSha256(null);
        setViewerError('');
        setPromotedSha256(null);
        invalidatePreview();
        const body = new FormData();
        body.append('file', uploadFile);
        try {
            const uploaded = await api.post<unknown>('/api/molecular-dynamics/starting-structures/upload', body);
            if (requestGeneration !== inspectionRequestGenerationRef.current) return;
            const uploadedInspection = parseMolecularDynamicsStartingStructureInspection(uploaded.data);
            const inspected = await api.post<unknown>(
                '/api/molecular-dynamics/starting-structures/inspect',
                { source_ref: uploadedInspection.source_ref, chemistry_profile_id: selectedProfile?.id ?? null },
            );
            if (requestGeneration !== inspectionRequestGenerationRef.current) return;
            const parsed = parseMolecularDynamicsStartingStructureInspection(inspected.data, uploadedInspection.source_ref, selectedProfile?.id);
            activeInspectionShaRef.current = parsed.identity.sha256;
            setInspection(parsed);
            setAdmissionAuthority(parsed.admission.state === 'admitted' && selectedProfile
                ? {
                    sourceSha256: parsed.identity.sha256,
                    profileId: selectedProfile.id,
                    profileDigest: selectedProfile.profile_sha256,
                }
                : null);
        } catch (error) {
            if (requestGeneration === inspectionRequestGenerationRef.current) {
                setSourceError(displayError(error, 'Starting-structure upload failed.'));
            }
        } finally {
            if (requestGeneration === inspectionRequestGenerationRef.current) {
                setSourceBusy(false);
            }
        }
    };

    const loadPredictionCandidates = async () => {
        const normalizedJobId = predictionJobId.trim();
        if (normalizedJobId === requestedPredictionJobId && predictionCursor === null) {
            await predictionQuery.refetch();
            return;
        }
        setPredictionPage(null);
        setSelectedPredictionCandidate(null);
        setPredictionCursor(null);
        setRequestedPredictionJobId(normalizedJobId);
    };

    useEffect(() => {
        if (!routedCmSourceRef) return;
        const routeKey = `${routedCmSourceRef.id}:${routedCmSourceRef.cm_candidate_id}`;
        if (loadedCmCandidateRef.current === routeKey) return;
        loadedCmCandidateRef.current = routeKey;
        setSourceMode('cm_candidate');
        void inspectSource(routedCmSourceRef, selectedProfile);
        // Pinned CM candidate route is immutable for this mount generation.
        // eslint-disable-next-line react-hooks/exhaustive-deps
    }, [routedCmSourceRef]);

    useEffect(() => {
        if (!routedCmSourceRef || userEditedJobNameRef.current || routedCmLabel) return;
        if (!inspection || inspection.source_ref.kind !== 'cm_candidate') return;
        if (inspection.source_ref.id !== routedCmSourceRef.id || inspection.source_ref.cm_candidate_id !== routedCmSourceRef.cm_candidate_id) return;
        const nextName = defaultCmJobName(inspection.identity.label, routedCmSourceRef.cm_candidate_id || '');
        setForm((current) => (current.jobName === nextName ? current : { ...current, jobName: nextName }));
    }, [inspection, routedCmLabel, routedCmSourceRef]);

    useEffect(() => {
        if (!returnedPredictionJobId) return;
        const routeGeneration = `${returnedPredictionJobId}:${routedDesignId}:${JSON.stringify(initialValues?.source_ref)}`;
        if (loadedReturnedPredictionRef.current === routeGeneration) return;
        loadedReturnedPredictionRef.current = routeGeneration;
        if (initialValues?.source_ref) {
            const ref = initialValues.source_ref as MolecularDynamicsStartingStructureRef;
            setSourceMode(ref.kind === 'managed_fixture' ? 'fixture' : ref.kind);
            void inspectSource(ref, undefined, returnedPredictionJobId);
        } else if (routedDesignId) {
            // An exact ResultsViewer Design may come from any producer. The
            // existing Design resolver owns its bytes and source Job identity.
            setSourceMode('design');
            setDesignId(routedDesignId);
            void inspectSource((initialValues?.source_ref as MolecularDynamicsStartingStructureRef | undefined) ?? { kind: 'design', id: routedDesignId }, undefined, returnedPredictionJobId);
        } else {
            setSourceMode('prediction');
            void loadPredictionCandidates();
        }
        // The returned Job and optional exact Design IDs are immutable for this mounted route generation.
        // eslint-disable-next-line react-hooks/exhaustive-deps
    }, [returnedPredictionJobId, routedDesignId, initialValues?.source_ref]);

    const openPrediction = async () => {
        try {
            let sequenceId = savedSequenceId;
            if (sequenceSource === 'saved') {
                const selected = (retainedSequence?.id === savedSequenceId ? retainedSequence : null)
                    ?? savedSequencesQuery.data?.find((candidate) => candidate.id === savedSequenceId)
                    ?? (savedSequenceId ? parseMolecularDynamicsHandoffUserSequence((await api.get<unknown>(`/api/user-sequences/${savedSequenceId}`)).data, savedSequenceId) : null);
                if (!selected) throw new Error('Select one available saved sequence before opening Structure Prediction.');
                sequenceId = selected.id;
            } else {
                const values = buildMolecularDynamicsPredictionHandoff(sequence, sequenceName);
                const saved = await api.post<unknown>('/api/user-sequences', {
                    name: values.sequence_name,
                    sequence: values.sequence,
                });
                sequenceId = parseMolecularDynamicsHandoffUserSequence(saved.data).id;
            }
            const exact = retainedSequence?.id === sequenceId ? retainedSequence
                : parseMolecularDynamicsHandoffUserSequence((await api.get<unknown>(`/api/user-sequences/${sequenceId}`)).data, sequenceId);
            const draftId = crypto.randomUUID();
            const retainedDraft = {
                form: {
                    ...form,
                    native_intent: nativeEnabled ? native : undefined,
                },
                sequenceSnapshot: exact, sequenceSource,
                ...(initialValues?.complex_components !== undefined ? { complex_components: JSON.parse(JSON.stringify(initialValues.complex_components)) } : {}),
                ...(initialValues?.primary_chain_id !== undefined ? { primary_chain_id: JSON.parse(JSON.stringify(initialValues.primary_chain_id)) } : {}),
                selectedProfileId,
                selectedProfileDigest,
                destinationLaunchContextId: launchContextId,
                source_ref: inspection?.source_ref ?? cloneSource,
                return_to: initialValues?.md_return_to ?? initialValues?.return_to,
                ...placement,
            };
            const route = new URL(buildMolecularDynamicsPredictionRoute(sequenceId, draftId), window.location.origin);
            const search = new URLSearchParams(window.location.search);
            const project_id = search.get('project_id') ?? search.get('operation_project_id');
            const setup_context_id = search.get('setup_context_id') ?? search.get('operation_setup_context_id');
            const detour: Parameters<typeof savePredictionOperationDetour>[1] = {
                schema_version: 1 as const,
                composition: { source_sequence_id: sequenceId, sequence: exact.sequence,
                    ...(initialValues?.primary_chain_id !== undefined ? { primary_chain_id: JSON.parse(JSON.stringify(initialValues.primary_chain_id)) } : {}),
                    ...(initialValues?.complex_components ? { complex_components: JSON.parse(JSON.stringify(initialValues.complex_components)) } : {}) },
                round_plan: { schema_version: 2 as const, stages: [] }, md_draft: retainedDraft,
                destination_launch_context_id: launchContextId,
                ...(initialValues?.candidate_ref ? { candidate_ref: JSON.parse(JSON.stringify(initialValues.candidate_ref)) } : {}),
                ...(typeof initialValues?.md_return_to === 'string' && initialValues.md_return_to.startsWith('/designs/') ? { return_to: initialValues.md_return_to }
                    : typeof initialValues?.return_to === 'string' && initialValues.return_to.startsWith('/designs/') ? { return_to: initialValues.return_to } : {}),
            };
            if (project_id && setup_context_id) {
                await savePredictionOperationDetour({ project_id, setup_context_id }, detour);
                route.searchParams.set('operation_project_id', project_id);
                route.searchParams.set('operation_setup_context_id', setup_context_id);
            } else {
                const saved = await api.post<{ id: string }>('/api/molecular-dynamics/prediction-detours', detour);
                // Read the exact durable target before navigating; browser storage
                // remains a convenience and can be absent on return.
                await api.get(`/api/molecular-dynamics/prediction-detours/${saved.data.id}`);
                route.searchParams.set('md_operation_id', saved.data.id);
            }
            try { storeMolecularDynamicsDraft(sessionStorage, draftId, { ...retainedDraft, sequenceSnapshot: undefined }); } catch { /* Durable snapshot above is authority. */ }
            navigate(route.pathname + route.search);
        } catch (error) {
            setSourceError(displayError(error, 'Structure Prediction handoff failed.'));
        }
    };

    const formErrors = useMemo(() => {
        if (nativeEnabled && native?.input.kind !== 'guided') return [];
        const chemistryErrors = chemistryCatalogQuery.isPending
            ? ['Loading the deployed chemistry profile catalog.']
            : chemistryCatalogQuery.isError
                ? ['The deployed chemistry profile catalog is unavailable; launch is blocked.']
                : !selectedProfileId
                    ? ['Select a chemistry profile after promoting a starting structure.']
                    : validateMolecularDynamicsChemistryProfile(selectedProfile, 'gromacs', true, selectedProfileDigest);
        if (nativeEnabled) return chemistryErrors;
        return [
            ...validateMolecularDynamicsForm(form, selectedProfile, Boolean(inspection)),
            ...(isCphmdProfile && phLadderError ? [phLadderError] : []),
            ...chemistryErrors,
        ];
    }, [nativeEnabled, native?.input.kind, chemistryCatalogQuery.isError, chemistryCatalogQuery.isPending, form, inspection, isCphmdProfile, phLadderError, selectedProfile, selectedProfileDigest, selectedProfileId]);
    const scope = useMemo(() => estimateMolecularDynamicsScope(form), [form]);

    const guidedStructureReady = Boolean(
        !sourceBusy
        && inspection?.admission.state === 'admitted'
        && inspection.admission.profile_id === selectedProfileId
        && admissionAuthority?.sourceSha256 === inspection.identity.sha256
        && admissionAuthority.profileId === selectedProfileId
        && admissionAuthority.profileDigest === selectedProfileDigest
        && selectedProfile?.id === selectedProfileId
        && selectedProfile.profile_sha256 === selectedProfileDigest
        && selectedProfile.states.selectable
        && viewerState === 'loaded'
        && viewerLoadedSha256 === inspection?.identity.sha256
        && promotedSha256 === inspection?.identity.sha256
        && !profileDigestIsStale,
    );
    const typedReady = nativeEnabled
        ? Boolean(native && (native.input.kind !== 'guided' || (formErrors.length === 0 && guidedStructureReady)))
        : formErrors.length === 0 && guidedStructureReady;
    const previewIsCurrent = Boolean(
        typedReady
        && preview
        && previewAuthorityIdentity === currentPreviewAuthorityIdentity,
    );
    const previewRequestIsCurrent = isPreviewing
        && previewRequestAuthorityIdentity === currentPreviewAuthorityIdentity;

    const intent = (): MolecularDynamicsLaunchIntent | MolecularDynamicsNativeIntent => {
        if (nativeEnabled && native) {
            const input = native.input.kind === 'guided' && inspection && selectedProfile && chemistryCatalogQuery.data
                ? { ...native.input, source_ref: inspection.source_ref, expected_source_sha256: inspection.identity.sha256, chemistry_profile_id: selectedProfile.id, chemistry_profile_sha256: selectedProfile.profile_sha256, catalog_digest: chemistryCatalogQuery.data.catalog_digest } : native.input;
            return serializeMolecularDynamicsNativeDraft({ ...native, return_to: Object.hasOwn(native, 'return_to') ? native.return_to : (initialValues?.md_return_to as string | undefined), name: form.jobName, launch_context_id: launchContextId, input, stages: input.kind === 'compiled' ? [] : native.stages, ...placement });
        }
        if (!inspection || !selectedProfile || !chemistryCatalogQuery.data) throw new Error('Inspect and admit one starting structure before preview.');
        return buildMolecularDynamicsLaunchIntent({
            form,
            source: inspection,
            profile: selectedProfile,
            catalogDigest: chemistryCatalogQuery.data.catalog_digest,
            launchContextId,
            returnTo: initialIntent && Object.hasOwn(initialIntent, 'return_to') ? initialIntent.return_to as string | null : (initialValues?.md_return_to as string | undefined),
            ...placement,
        });
    };

    const buildLaunchPreviewRequest = (): MdLaunchPreviewRequest => ({
        schema_version: 'bms.md.launch-preview-request.v1', intent: intent(),
    });
    const nativeProvisionRequest = (() => {
        if (!typedReady) return null;
        try { return buildLaunchPreviewRequest(); } catch { return null; }
    })();

    const previewLaunch = async () => {
        const requestAuthorityIdentity = currentPreviewAuthorityIdentity;
        const requestGeneration = ++previewRequestGenerationRef.current;
        setPreview(null);
        setPreviewAuthorityIdentity(null);
        setPreviewRequestAuthorityIdentity(requestAuthorityIdentity);
        setSubmitError('');
        setIsPreviewing(true);
        try {
            const request = buildLaunchPreviewRequest();
            const launchIntent = request.intent;
            const result = await api.post<unknown>('/api/molecular-dynamics/launch-preview', request);
            if (requestGeneration !== previewRequestGenerationRef.current
                || requestAuthorityIdentity !== currentPreviewAuthorityIdentityRef.current) return;
            setPreview(launchIntent.schema_version === 'bms.md.launch-intent.v2' ? parseMolecularDynamicsNativePreview(result.data, launchIntent) : parseMolecularDynamicsLaunchPreview(result.data, launchIntent));
            setPreviewAuthorityIdentity(requestAuthorityIdentity);
        } catch (error) {
            if (requestGeneration === previewRequestGenerationRef.current
                && requestAuthorityIdentity === currentPreviewAuthorityIdentityRef.current) {
                setPreview(null);
                setPreviewAuthorityIdentity(null);
                setSubmitError(displayError(error, 'Molecular Dynamics preview failed.'));
            }
        } finally {
            if (requestGeneration === previewRequestGenerationRef.current
                && requestAuthorityIdentity === currentPreviewAuthorityIdentityRef.current) {
                setIsPreviewing(false);
                setPreviewRequestAuthorityIdentity(null);
            }
        }
    };

    const launchTyped = async () => {
        if (!preview || !previewIsCurrent) return;
        setSubmitError('');
        setIsSubmitting(true);
        try {
            const result = await api.post('/api/molecular-dynamics/launch', {
                schema_version: 'bms.md.launch-request.v1',
                intent: intent(),
                preview_digest: preview.preview_digest,
            });
            await queryClient.invalidateQueries({ queryKey: ['jobs'] });
            navigate(await completeCurrentLaunchContext(result.data) ?? '/');
        } catch (error) {
            setSubmitError(displayError(error, 'Molecular Dynamics launch failed.'));
        } finally {
            setIsSubmitting(false);
        }
    };

    const projectDraftJson = JSON.stringify({
        editor_state: {
            ...initialValues,
            name: form.jobName,
            job_name: form.jobName,
            md_form: { ...form, ...(nativeEnabled && native ? { native_intent: { ...native, name: form.jobName, ...placement } } : {}) },
            // Raw numeric editor text must survive Save even while incomplete.
            intent: nativeEnabled && native ? { ...native, name: form.jobName, ...placement }
                : initialIntent?.schema_version === 'bms.md.launch-intent.v1' ? {
                    ...initialIntent,
                    name: form.jobName,
                    requested_settings: molecularDynamicsRequestedSettings(form),
                    ...(inspection ? { source_ref: inspection.source_ref, expected_source_sha256: inspection.identity.sha256 } : {}),
                    chemistry_profile_id: selectedProfileId,
                    chemistry_profile_sha256: selectedProfileDigest,
                    ...placement,
                } : undefined,
            native_job_request: undefined,
            md_selected_profile_id: selectedProfileId,
            md_selected_profile_digest: selectedProfileDigest,
            md_source_mode: sourceMode,
            md_rcsb_id: rcsbId,
            md_prediction_job_id: predictionJobId,
            md_design_id: designId,
            md_prior_job_id: priorMdJobId,
        },
    });
    useEffect(() => {
        onDraftChange?.(JSON.parse(projectDraftJson) as Record<string, unknown>);
    }, [onDraftChange, projectDraftJson]);

    const activeInspectionSha256 = inspection?.identity.sha256 ?? null;
    const handleViewerLoadState = useMemo(() => {
        const generationSha256 = activeInspectionSha256;
        return (state: 'loading' | 'loaded' | 'failed', errorMessage?: string) => {
            if (!generationSha256 || activeInspectionShaRef.current !== generationSha256) return;
            setViewerState(state);
            setViewerLoadedSha256(state === 'loaded' ? generationSha256 : null);
            setViewerError(state === 'failed' ? (errorMessage ?? 'Mol* could not display this structure.') : '');
            if (state !== 'loaded') setPromotedSha256(null);
        };
    }, [activeInspectionSha256]);
    const viewerCurrent = viewerState === 'loaded' && viewerLoadedSha256 === activeInspectionSha256;
    const pinnedCmCandidate = routedCmSourceRef
        ?? (inspection?.source_ref.kind === 'cm_candidate' ? inspection.source_ref : null)
        ?? (cloneSource?.kind === 'cm_candidate' ? cloneSource : null);
    const isCmInspectionActive = Boolean(
        pinnedCmCandidate
        && inspection
        && inspection.source_ref.kind === 'cm_candidate'
        && inspection.source_ref.id === pinnedCmCandidate.id
        && inspection.source_ref.cm_candidate_id === pinnedCmCandidate.cm_candidate_id,
    );
    const activeSourceTab: Gen2StructureSourceTab = sourceMode === 'rcsb'
        ? 'rcsb'
        : sourceMode === 'upload'
            ? 'upload'
            : sourceMode === 'fixture'
                ? 'samples'
                : 'runs';
    const changeSourceTab = (tab: Gen2StructureSourceTab) => {
        invalidatePreview();
        setSourceMode(tab === 'samples' ? 'fixture' : tab === 'runs' ? 'prediction' : tab);
        setSourceError('');
    };

    return (
        <div className="mx-auto w-full space-y-5" data-bms-md-launcher="gen2">
            <ExecutionTargetPicker
                value={placement.execution_target_id}
                onChange={(execution_target_id: string | null) => {
                    invalidatePreview();
                    setPlacement((current) => ({ ...current, execution_target_id }));
                }}
                workflowRequest={nativeProvisionRequest ? { workflow_type: 'molecular_dynamics', request: nativeProvisionRequest } : null}
            />

            <header className="flex flex-wrap items-start justify-between gap-4">
                <div>
                    <button type="button" onClick={onBack} className="mb-3 rounded-lg border border-slate-700 px-3 py-1.5 text-xs text-slate-300 hover:bg-slate-800">← Back to workflows</button>
                    <div className="flex items-center gap-3"><h1 className="text-2xl font-bold text-slate-100">Molecular Dynamics</h1></div>
                    <p className="mt-2 max-w-3xl text-sm text-slate-400">Select a starting structure and chemistry, then preview and launch.</p>
                </div>
                <ModelDocumentationLinks topics={['gromacs', 'ambertools', 'parmed', 'mdanalysis']} title="MD references" compact summary="GROMACS 2026.2 simulation, AmberTools + ParmEd preparation, and MDAnalysis trajectory references." />
            </header>
            <Gen2StartingStructure returned={Boolean(returnedPredictionJobId && predictionPage)} />
            {pinnedCmCandidate && (
                <section
                    aria-label="Pinned conformational-mapping conformer"
                    data-bms-cm-candidate-banner="true"
                    className="rounded-xl border border-emerald-500/40 bg-emerald-500/10 px-4 py-3 text-emerald-100"
                >
                    <div className="flex flex-wrap items-start justify-between gap-3">
                        <div className="space-y-1">
                            <div className="flex flex-wrap items-center gap-2">
                                <span className="inline-flex items-center rounded-full border border-emerald-400/40 bg-emerald-500/20 px-2 py-0.5 text-[11px] font-semibold uppercase tracking-wider text-emerald-200">
                                    Pinned conformer
                                </span>
                                <span className="text-sm font-semibold text-emerald-50">
                                    {routedCmLabel || (isCmInspectionActive && inspection ? inspection.identity.label : pinnedCmCandidate.cm_candidate_id)}
                                </span>
                            </div>
                            <div className="text-xs text-emerald-200/80">
                                Candidate <span className="font-mono text-emerald-100">{pinnedCmCandidate.cm_candidate_id}</span>
                                {' · '}
                                CM request <span className="font-mono text-emerald-100">{pinnedCmCandidate.id}</span>
                            </div>
                            <div className="text-xs text-emerald-200/90">
                                {isCmInspectionActive && inspection ? (
                                    <>
                                        <span className="font-semibold text-emerald-300">SHA-256 verified</span>
                                        {' · '}
                                        <span className="break-all font-mono text-[11px] text-emerald-100/90">
                                            {inspection.identity.sha256}
                                        </span>
                                    </>
                                ) : sourceBusy ? (
                                    <span>Verifying pinned mmCIF SHA-256…</span>
                                ) : sourceError ? (
                                    <span className="text-amber-200">Verification failed — see source error below.</span>
                                ) : (
                                    <span>Awaiting server SHA-256 verification…</span>
                                )}
                            </div>
                        </div>
                        {cmReturnTo && (
                            <Link
                                to={cmReturnTo}
                                className="shrink-0 rounded-lg border border-emerald-400/40 bg-emerald-950/50 px-3 py-1.5 text-xs font-semibold text-emerald-100 transition hover:border-emerald-300 hover:bg-emerald-900/50"
                            >
                                ← Back to Conformational Mapping
                            </Link>
                        )}
                    </div>
                </section>
            )}

            <div className="grid gap-5 lg:grid-cols-[minmax(0,1fr)_22rem]">
                <div className="space-y-5">
                    <section className={panelClass}>
                        <SectionTitle children="Starting structure" note="Inspect and select exact coordinates." />
                        <label className={labelClass}>Job name<input className={inputClass} value={form.jobName} onChange={(event) => { userEditedJobNameRef.current = true; update('jobName', event.target.value); }} /></label>
                        <label className={`${labelClass} mt-4`}>Protocol<select aria-label="Protocol" className={inputClass} value={nativeEnabled ? native?.input.kind : 'original'} onChange={event => {
                            const kind = event.target.value; invalidatePreview();
                            if (kind === 'original') { setNativeEnabled(false); return; }
                            if (native) nativeModeDrafts.current[native.input.kind] = native;
                            setNativeEnabled(true);
                            const mode = kind as 'guided' | 'prepared' | 'compiled';
                            setNative(nativeModeDrafts.current[mode] ?? {
                                schema_version: 'bms.md.launch-intent.v2', name: form.jobName,
                                stages: mode === 'compiled' ? [] : structuredClone(native?.stages ?? []),
                                replicas: native?.replicas ?? 1, random_seed: native?.random_seed ?? 20260717,
                                execution: native?.execution ?? { ntmpi: 1, ntomp: form.ntomp, gpu_offload: 'auto', pin: 'on' },
                                input: mode === 'guided' ? { kind: 'guided', padding_nm: form.paddingNm, salt_molar: form.saltMolar, neutralize: form.neutralize ?? true, ...(form.ph != null ? { ph: form.ph } : {}), ...(form.ph_values?.length ? { ph_values: [...form.ph_values] } : {}), ...(form.titratable_groups?.length ? { titratable_groups: [...form.titratable_groups] } : {}) } : { kind: mode },
                            });
                        }}><option value="original">Original guided protocol (historical defaults)</option><option value="guided">Guided preparation → native protocol</option><option value="prepared">Prepared native system</option><option value="compiled">Compiled TPR / CPT</option></select></label>
                        {(!nativeEnabled || native?.input.kind === 'guided') && <>
                        <div className="mt-4"><Gen2StructureSourceSelector active={activeSourceTab} onChange={changeSourceTab} /></div>
                        {activeSourceTab === 'runs' && <label className={`${labelClass} mt-3`}>Existing source<select aria-label="Existing source" className={inputClass} value={sourceMode} onChange={event => setSourceMode(event.target.value as SourceMode)}>{pinnedCmCandidate && <option value="cm_candidate">Pinned CM conformer</option>}<option value="prediction">Prediction Job</option><option value="design">Design</option><option value="prior_md_input">Prior MD input</option><option value="server_file">Governed server file</option></select></label>}
                        {sourceMode !== 'prediction' && <button type="button" onClick={() => setSourceMode('prediction')} className="mt-4 w-full rounded-xl border border-violet-500/30 bg-violet-500/10 p-4 text-left"><span className="block text-sm font-semibold text-violet-100">Predict structure from sequence</span><span className="mt-1 block text-xs text-violet-200/70">Open Structure Prediction with your sequence.</span></button>}

                        <div className="mt-4 grid gap-4 xl:grid-cols-2">
                            <div className="rounded-xl border border-slate-800 bg-slate-950/45 p-4">
                                {sourceMode === 'fixture' && <div><h3 className="text-sm font-semibold text-slate-200">Verified managed fixture</h3><p className="mt-2 text-xs text-slate-500">RCSB 1AKI exact product bytes. Admission remains profile-specific and limited to the profile's declared validation scope.</p><button type="button" disabled={sourceBusy} onClick={() => void inspectSource({ kind: 'managed_fixture', id: '1aki-admitted-v1' })} className="mt-4 rounded-lg bg-cyan-500 px-3 py-2 text-sm font-semibold text-slate-950 disabled:opacity-50">Use verified 1AKI fixture</button></div>}
                                {sourceMode === 'rcsb' && <div><label className={labelClass}>RCSB accession<input className={inputClass} value={rcsbId} maxLength={4} placeholder="1AKI" onChange={(event) => setRcsbId(event.target.value.toUpperCase().replace(/[^A-Z0-9]/g, '').slice(0, 4))} /></label><button type="button" disabled={sourceBusy || rcsbId.length !== 4} onClick={() => void inspectSource({ kind: 'rcsb', id: rcsbId })} className="mt-3 rounded-lg bg-cyan-500 px-3 py-2 text-sm font-semibold text-slate-950 disabled:opacity-50">Retrieve and inspect</button></div>}
                                {sourceMode === 'upload' && <div><label className={labelClass}>PDB or mmCIF file<input className={`${inputClass} file:mr-3 file:rounded file:border-0 file:bg-cyan-500/15 file:px-2 file:py-1 file:text-cyan-200`} type="file" accept=".pdb,.cif,.mmcif" onChange={(event) => setUploadFile(event.target.files?.[0] || null)} /></label><button type="button" disabled={sourceBusy || !uploadFile} onClick={() => void uploadAndInspect()} className="mt-3 rounded-lg bg-cyan-500 px-3 py-2 text-sm font-semibold text-slate-950 disabled:opacity-50">Upload immutable bytes</button></div>}
                                {sourceMode === 'prediction' && <div className="space-y-4">
                                    <div>
                                        <h3 className="text-sm font-semibold text-slate-200">Predict structure from sequence</h3>
                                        <p className="mt-1 text-xs text-slate-500">Choose the predictor and its settings in Structure Prediction.</p>
                                        <div className="mt-3 flex gap-2">
                                            <button type="button" aria-pressed={sequenceSource === 'new'} onClick={() => setSequenceSource('new')} className="rounded-lg border border-slate-700 px-3 py-2 text-xs text-slate-200">Enter new sequence</button>
                                            <button type="button" aria-pressed={sequenceSource === 'saved'} onClick={() => setSequenceSource('saved')} className="rounded-lg border border-slate-700 px-3 py-2 text-xs text-slate-200">Use saved sequence</button>
                                        </div>
                                        {sequenceSource === 'new' ? <>
                                            <label className={`${labelClass} mt-3`}>Sequence name<input className={inputClass} value={sequenceName} onChange={(event) => setSequenceName(event.target.value)} /></label>
                                            <label className={`${labelClass} mt-3`}>Protein sequence<textarea className={`${inputClass} min-h-24 font-mono`} value={sequence} onChange={(event) => setSequence(event.target.value)} /></label>
                                        </> : <label className={`${labelClass} mt-3`}>Saved sequence<select data-md-saved-sequence className={inputClass} value={savedSequenceId} disabled={savedSequencesQuery.isPending || savedSequencesQuery.isError} onChange={(event) => setSavedSequenceId(event.target.value)}><option value="">Select a saved sequence</option>{savedSequencesQuery.data?.map((item) => <option key={item.id} value={item.id}>{item.name} · {item.length} aa</option>)}</select></label>}
                                        <button type="button" onClick={() => void openPrediction()} className="mt-3 rounded-lg border border-cyan-500/40 px-3 py-2 text-sm text-cyan-200">Open Structure Prediction</button>
                                    </div>
                                    <div className="border-t border-slate-800 pt-4"><label className={labelClass}>Completed prediction Job ID<input className={inputClass} value={predictionJobId} onChange={(event) => setPredictionJobId(event.target.value)} /></label><button type="button" disabled={sourceBusy || !predictionJobId.trim()} onClick={() => void loadPredictionCandidates()} className="mt-3 rounded-lg bg-cyan-500 px-3 py-2 text-sm font-semibold text-slate-950 disabled:opacity-50">Load prediction candidates</button></div>
                                </div>}
                                {sourceMode === 'candidate' && <p className="text-xs text-slate-300">Exact selected producer document. Changing another source does not retarget this selection.</p>}
                                {sourceMode === 'cm_candidate' && pinnedCmCandidate && <div className="space-y-2"><h3 className="text-sm font-semibold text-emerald-200">Pinned Conformational Mapping conformer</h3><p className="text-xs text-slate-400">Exact authoritative mmCIF for candidate <span className="font-mono text-slate-200">{pinnedCmCandidate.cm_candidate_id}</span> from request <span className="font-mono text-slate-200">{pinnedCmCandidate.id}</span>. Server SHA-256 verification binds the starting bytes.</p><button type="button" disabled={sourceBusy} onClick={() => void inspectSource(pinnedCmCandidate, selectedProfile)} className="mt-2 rounded-lg border border-emerald-500/40 bg-emerald-500/15 px-3 py-2 text-xs font-semibold text-emerald-100 disabled:opacity-50">Re-inspect pinned conformer</button></div>}
                                {sourceMode === 'design' && <div><label className={labelClass}>Completed Design ID<input className={inputClass} value={designId} onChange={(event) => setDesignId(event.target.value)} /></label><button type="button" disabled={sourceBusy || !designId.trim()} onClick={() => void inspectSource({ kind: 'design', id: designId.trim() })} className="mt-3 rounded-lg bg-cyan-500 px-3 py-2 text-sm font-semibold text-slate-950 disabled:opacity-50">Inspect Design</button></div>}
                                {sourceMode === 'prior_md_input' && <div><label className={labelClass}>Prior MD Job ID<input className={inputClass} value={priorMdJobId} onChange={(event) => setPriorMdJobId(event.target.value)} /></label><p className="mt-2 text-xs text-slate-500">Reopen the prior Job-owned immutable input; browser-visible host paths are never reused.</p><button type="button" disabled={sourceBusy || !priorMdJobId.trim()} onClick={() => void inspectSource({ kind: 'prior_md_input', id: priorMdJobId.trim() })} className="mt-3 rounded-lg bg-cyan-500 px-3 py-2 text-sm font-semibold text-slate-950 disabled:opacity-50">Inspect prior MD input</button></div>}
                                {sourceMode === 'server_file' && <div><label className={labelClass}>Search governed server files<input className={inputClass} value={serverSearch} onChange={(event) => { setServerSearch(event.target.value); setServerCursor(null); }} /></label>{serverFilesQuery.isError && <p className="mt-3 text-xs text-amber-300">The policy-controlled server-file browser is unavailable.</p>}<div className="mt-3 max-h-64 space-y-2 overflow-auto">{serverFilesQuery.data?.items.map((item) => <button key={item.id} type="button" onClick={() => void inspectSource({ kind: 'server_file', id: item.id })} className="block w-full rounded border border-slate-700 p-2 text-left text-xs text-slate-300"><span className="font-semibold">{item.label}</span><span className="ml-2 text-slate-500">{item.format.toUpperCase()} · {item.bytes.toLocaleString()} bytes</span></button>)}</div></div>}
                                {sourceMode === 'prediction' && predictionPage && <Gen2PredictionReturnBridge
                                    page={predictionPage}
                                    selectedId={selectedPredictionCandidate?.source_ref.id ?? null}
                                    onSelect={(candidate) => {
                                        setSelectedPredictionCandidate(candidate);
                                        void inspectSource(candidate.source_ref);
                                    }}
                                    onRunAnother={() => { setRequestedPredictionJobId(''); setPredictionCursor(null); setPredictionPage(null); setPredictionJobId(''); setSelectedPredictionCandidate(null); }}
                                />}
                                {sourceMode === 'server_file' && <div className="mt-3 flex gap-3"><button type="button" disabled={!serverCursor || serverFilesQuery.isFetching} onClick={() => setServerCursor(null)}>First files</button><button type="button" disabled={!serverFilesQuery.data?.next_cursor || serverFilesQuery.isFetching} onClick={() => setServerCursor(serverFilesQuery.data!.next_cursor)}>Next files</button></div>}
                                {sourceMode === 'prediction' && sequenceSource === 'saved' && <div className="mt-3 flex gap-3"><button type="button" disabled={sequenceOffset === 0 || savedSequencesQuery.isFetching} onClick={() => setSequenceOffset(offset => Math.max(0, offset - 24))}>Previous sequences</button><button type="button" disabled={savedSequencesQuery.data?.length !== 24 || savedSequencesQuery.isFetching} onClick={() => setSequenceOffset(offset => offset + 24)}>Next sequences</button></div>}
                                {sourceMode === 'prediction' && predictionPage && <div className="mt-3 flex gap-3"><button type="button" disabled={!predictionCursor || predictionQuery.isFetching} onClick={() => setPredictionCursor(null)}>First candidates</button><button type="button" disabled={!predictionPage.next_cursor || predictionQuery.isFetching} onClick={() => setPredictionCursor(predictionPage.next_cursor)}>Next candidates</button><button type="button" disabled={predictionQuery.isFetching} onClick={() => void predictionQuery.refetch()}>Refresh candidates</button></div>}
                                {predictionQuery.isError && sourceMode === 'prediction' && <p role="alert">{displayError(predictionQuery.error, 'Prediction candidates could not be loaded.')}</p>}
                                {sourceBusy && <p className="mt-3 text-xs text-cyan-300">Inspecting immutable starting-structure bytes…</p>}
                                {sourceError && <p role="alert" className="mt-3 rounded border border-red-500/30 bg-red-500/10 p-2 text-xs text-red-200">{sourceError}</p>}
                            </div>

                            <div>{inspection && <label className={labelClass}>PDB / mmCIF model number (explicit member)<input aria-label="Selected model number" className={inputClass} type="number" step={1} value={selectedModelNumber} onChange={e => setSelectedModelNumber(e.target.value)} /><button type="button" disabled={!selectedModelNumber || sourceBusy} onClick={() => { const ref = inspection.source_ref; const candidate = ref.candidate_ref; const member = Number(selectedModelNumber); void inspectSource(candidate?.kind === 'design' && candidate.document ? { ...ref, candidate_ref: { ...candidate, document: { ...candidate.document, model: member } }, model_number: undefined } : candidate?.kind === 'native_document' ? { ...ref, candidate_ref: { ...candidate, model: member }, model_number: undefined } : { ...ref, model_number: member }); }}>Inspect selected model</button></label>}
                            <Gen2StructureReviewPanel
                                inspection={inspection}
                                viewerState={viewerState}
                                viewerError={viewerError}
                                viewerCurrent={viewerCurrent}
                                promoted={promotedSha256 === inspection?.identity.sha256}
                                actionLabel={selectedPredictionCandidate && inspection?.source_ref.id === selectedPredictionCandidate.source_ref.id ? 'Use selected Design for MD' : 'Use this structure'}
                                onLoadStateChange={handleViewerLoadState}
                                onPromote={() => { if (inspection) setPromotedSha256(inspection.identity.sha256); }}
                            /></div>
                        </div>
                        <label className={`${labelClass} mt-4`}>Chemistry profile
                            <select data-md-chemistry-profile className={inputClass} value={profileDigestIsStale ? '' : selectedProfileId} disabled={chemistryCatalogQuery.isPending || chemistryCatalogQuery.isError || promotedSha256 !== inspection?.identity.sha256} onChange={(event) => {
                                const profile = chemistryProfiles.find((candidate) => candidate.id === event.target.value);
                                if (profile) selectProfile(profile);
                            }}>
                                <option value="">Select a deployed profile after structure review</option>
                                {chemistryProfiles.map((profile) => <option key={profile.id} value={profile.id} disabled={!profile.states.selectable}>{profile.display_name} — {profile.states.selectable ? 'selectable' : 'candidate only'}</option>)}
                            </select>
                        </label></>}
                    </section>
                    {nativeEnabled && native && <MolecularDynamicsNativeSettings value={native} onChange={value => { invalidatePreview(); setNative(value); }} />}
                    {!nativeEnabled && <section className={panelClass}>
                        <SectionTitle children="Simulation" note="Compiles straight into a canonical bms.md.job.v3 GROMACS 2026 protocol within profile bounds." />
                        <h3 className="mb-3 text-sm text-slate-300">Run</h3><div className="grid gap-4 md:grid-cols-3">
                            <Gen2WorkflowControl label="Independent replicas" value={form.replicas} min={1} max={constraints?.replicas ?? 8} step={1} onChange={(value) => update('replicas', value)} description={`Up to ${constraints?.replicas ?? 8} independent replicas for the selected profile.`} />
                            <Gen2WorkflowControl label="Base random seed" value={form.randomSeed} min={1} max={2147483647} step={1} setting="random_seed" onChange={(value) => update('randomSeed', value)} description="Replica i derives a deterministic independent seed." />
                            <Gen2WorkflowControl label="Production per replica" unit="ns" value={form.productionNs} min={0.001} max={constraints ? constraints.max_production_steps * form.timestepFs / 1_000_000 : 100} step={0.001} slider onChange={(value) => update('productionNs', value)} description="Production duration per replica within the selected profile's step cap." />
                        </div><h3 className="my-3 text-sm text-slate-300">Preparation</h3><div className="grid gap-4 md:grid-cols-3">
                            <Gen2WorkflowControl label="Box padding" unit="nm" value={form.paddingNm} min={0.5} max={5} step={0.1} onChange={(value) => update('paddingNm', value)} />
                            <Gen2WorkflowControl label="Salt" unit="M" value={form.saltMolar} min={0} max={2} step={0.01} onChange={(value) => update('saltMolar', value)} />
                            <label className={labelClass}>Neutralize system<span className="mt-3 flex items-center gap-2 normal-case tracking-normal text-slate-300"><input type="checkbox" checked={form.neutralize !== false} disabled /> Add counterions to neutralize net charge · Required by profile</span>{form.neutralize === false && <span role="alert" className="block normal-case tracking-normal text-amber-200">Saved OFF conflicts with profile policy. <button type="button" onClick={() => update('neutralize', true)} className="underline">Use profile neutralization</button></span>}</label>
                            <label className={labelClass}>
                                <span>pH</span>
                                <input
                                    aria-label="pH"
                                    data-md-setting="ph"
                                    className={inputClass}
                                    type="number"
                                    min={0}
                                    max={14}
                                    step={0.1}
                                    placeholder={isCphmdProfile ? '7.0' : 'Default'}
                                    value={form.ph ?? ''}
                                    onChange={(event) => {
                                        const raw = event.target.value.trim();
                                        if (raw === '') {
                                            update('ph', null);
                                        } else {
                                            const parsed = Number(raw);
                                            update('ph', Number.isFinite(parsed) ? parsed : null);
                                        }
                                    }}
                                />
                                <span className="mt-1 block normal-case tracking-normal text-[11px] font-normal text-slate-500">
                                    {isCphmdProfile
                                        ? 'Dynamic constant-pH target (0–14, default 7.0).'
                                        : 'Optional static PROPKA/PDB2PQR protonation pH (0–14).'}
                                </span>
                            </label>
                            {isCphmdProfile && (
                                <label className={`${labelClass} md:col-span-2`}>
                                    <span>Titration pH ladder</span>
                                    <input
                                        aria-label="Titration pH ladder"
                                        data-md-setting="ph_values"
                                        className={inputClass}
                                        type="text"
                                        placeholder="4.0, 5.0, 6.0, 7.0"
                                        value={phLadderText}
                                        onChange={(event) => {
                                            const nextText = event.target.value;
                                            setPhLadderText(nextText);
                                            const parsed = parseTitrationPhLadder(nextText);
                                            setPhLadderError(parsed.error);
                                            update('ph_values', parsed.values);
                                        }}
                                    />
                                    <span className="mt-1 block normal-case tracking-normal text-[11px] font-normal text-slate-500">
                                        Optional comma-separated pH windows for multi-pH titration (e.g. 4.0, 5.0, 6.0, 7.0).
                                    </span>
                                </label>
                            )}
                        </div><h3 className="my-3 text-sm text-slate-300">Equilibration</h3><div className="grid gap-4 md:grid-cols-3">
                            <Gen2WorkflowControl label="Temperature" unit="K" value={form.temperatureK} min={200} max={500} step={1} onChange={(value) => update('temperatureK', value)} />
                            <Gen2WorkflowControl label="Pressure" unit="bar" value={form.pressureBar} min={0.1} max={1000} step={0.1} onChange={(value) => update('pressureBar', value)} />
                            <Gen2WorkflowControl label="Timestep" unit="fs" value={form.timestepFs} min={0.5} max={2.0} step={0.5} onChange={(value) => update('timestepFs', value)} />
                            <Gen2WorkflowControl label="Minimization" unit="steps" value={form.minimizationSteps} min={1} max={constraints?.max_minimization_steps ?? 5_000_000} step={100} slider onChange={(value) => update('minimizationSteps', value)} />
                            <Gen2WorkflowControl label="NVT equilibration" unit="ps" value={form.nvtPs} min={0.002} max={constraints ? constraints.max_nvt_steps * form.timestepFs / 1000 : 10_000} step={0.5} slider onChange={(value) => update('nvtPs', value)} />
                            <Gen2WorkflowControl label="NPT equilibration" unit="ps" value={form.nptPs} min={0.002} max={constraints ? constraints.max_npt_steps * form.timestepFs / 1000 : 10_000} step={0.5} slider onChange={(value) => update('nptPs', value)} />
                        </div><h3 className="my-3 text-sm text-slate-300">Output and resources</h3><div className="grid gap-4 md:grid-cols-3">
                            <Gen2WorkflowControl label="Trajectory interval" unit="ps" value={form.trajectoryIntervalPs} min={0.002} max={form.productionNs * 1000} step={0.002} slider onChange={(value) => update('trajectoryIntervalPs', value)} />
                            <Gen2WorkflowControl label="Energy/log interval" unit="ps" value={form.energyIntervalPs} min={0.002} max={form.productionNs * 1000} step={0.002} slider onChange={(value) => update('energyIntervalPs', value)} />
                            <Gen2WorkflowControl label="Checkpoint interval" unit="minutes" value={form.checkpointIntervalMinutes} min={1} max={1440} step={1} slider onChange={(value) => update('checkpointIntervalMinutes', value)} />
                            <Gen2WorkflowControl label="CPU threads per replica" value={form.ntomp} min={1} max={128} step={1} onChange={(value) => update('ntomp', value)} description="Provider-neutral CPU request; GPU placement remains scheduler-owned." />
                        </div>
                        {selectedProfile && <div className="mt-4 rounded-lg border border-slate-700 bg-slate-950/50 p-3 text-xs text-slate-400">Engine <span className="text-slate-200">GROMACS</span> · profile chemistry <span className="text-slate-200">{constraints?.force_field} + {constraints?.water_model}</span> · scope <span className="text-slate-200">{selectedProfile.scientific_validation.scope.launch_scope}</span></div>}
                    </section>}

                </div>

                <aside className="space-y-4 lg:sticky lg:top-5 lg:self-start">
                    <section className={panelClass}>
                        <h2 className="text-sm font-semibold text-slate-200">Launch summary</h2>
                        {nativeEnabled ? <p className="mt-3 text-xs text-slate-300">{native?.input.kind} · {native?.stages.length} ordered stages · {native?.replicas} replicas per window · {native?.windows?.length ?? 0} explicit windows. Effective native time and output follow each stage MDP or the compiled TPR.</p> : <dl className="mt-4 space-y-3 text-xs"><div className="flex justify-between gap-3"><dt className="text-slate-500">Source</dt><dd className="max-w-40 truncate text-right text-slate-200">{inspection?.identity.label ?? 'Not inspected'}</dd></div><div className="flex justify-between gap-3"><dt className="text-slate-500">Profile admission</dt><dd className={inspection?.admission.state === 'admitted' ? 'text-cyan-300' : 'text-amber-300'}>{inspection?.admission.state ?? 'pending'}</dd></div><div className="flex justify-between gap-3"><dt className="text-slate-500">Engine</dt><dd className="text-slate-200" data-md-active-engine>GROMACS</dd></div><div className="flex justify-between gap-3"><dt className="text-slate-500">Replicas</dt><dd className="text-slate-200">{form.replicas}</dd></div><div className="flex justify-between gap-3"><dt className="text-slate-500">Aggregate simulation</dt><dd className="font-semibold text-cyan-300">{scope.aggregateSimulationNs.toLocaleString()} ns</dd></div><div className="flex justify-between gap-3"><dt className="text-slate-500">Steps / replica</dt><dd className="text-slate-200">{scope.productionStepsPerReplica.toLocaleString()}</dd></div><div className="flex justify-between gap-3"><dt className="text-slate-500">Total frames</dt><dd className="text-slate-200">{scope.totalTrajectoryFrames.toLocaleString()}</dd></div>{(form.ph != null || (form.ph_values && form.ph_values.length > 0)) && <div className="flex justify-between gap-3"><dt className="text-slate-500">{form.ph_values && form.ph_values.length > 0 ? 'Titration pH' : 'pH'}</dt><dd className="text-right text-slate-200">{form.ph_values && form.ph_values.length > 0 ? form.ph_values.join(', ') : form.ph}</dd></div>}</dl>}
                    </section>
                    {formErrors.length > 0 && <section className="rounded-xl border border-red-500/30 bg-red-500/8 p-4"><h2 className="text-xs font-semibold uppercase tracking-wider text-red-300">Resolve before preview</h2><ul className="mt-2 list-disc space-y-1 pl-4 text-xs text-red-200/80">{formErrors.map((error) => <li key={error}>{error}</li>)}</ul></section>}
                    {submitError && <div role="alert" className="rounded-xl border border-red-500/30 bg-red-500/8 p-3 text-xs text-red-200">{submitError}</div>}
                    {previewIsCurrent && preview && <section className="rounded-xl border border-cyan-500/30 bg-cyan-500/8 p-4 text-xs text-cyan-100"><div className="font-semibold">Effective request digest</div><p className="mt-2">Execution target: {preview.execution_target_id ?? 'Local'} · Successful result return: {preview.execution_policy.remote_result_policy}</p><div className="mt-2 break-all font-mono text-[10px]">{preview.preview_digest}</div>{preview.execution_plan && <p className="mt-2 break-all">Shared plan: {preview.execution_plan.plan_sha256}<br />Source: {preview.execution_plan.source_identity.revision}<br />Components: {[...preview.execution_plan.metadata.static_components, ...preview.execution_plan.metadata.dynamic_templates].map(row => row.component_key).join(', ')}</p>}{preview.warnings.map((warning) => <div key={warning.code} className="mt-2 text-amber-200">{warning.message}</div>)}{preview.blockers.map((blocker) => <div key={blocker.code} className="mt-2 text-red-200">{blocker.message}</div>)}<details className="mt-3"><summary className="cursor-pointer text-cyan-200">Effective JSON</summary><pre className="mt-2 max-h-64 overflow-auto whitespace-pre-wrap rounded bg-slate-950 p-2 text-[10px] text-slate-300">{JSON.stringify(sanitizeDisplayValue(preview.effective_request), null, 2)}</pre></details></section>}
                    {<><button type="button" disabled={!typedReady || previewRequestIsCurrent || isSubmitting} onClick={() => void previewLaunch()} className="w-full rounded-xl border border-cyan-500/50 px-4 py-3 text-sm font-bold text-cyan-200 disabled:cursor-not-allowed disabled:border-slate-700 disabled:text-slate-500">{previewRequestIsCurrent ? 'Compiling preview…' : 'Preview'}</button><button type="button" disabled={!previewIsCurrent || (preview?.blockers.length ?? 0) > 0 || isSubmitting} onClick={() => void launchTyped()} className="w-full rounded-xl bg-cyan-500 px-4 py-3 text-sm font-bold text-slate-950 disabled:cursor-not-allowed disabled:bg-slate-700 disabled:text-slate-500">{isSubmitting ? 'Materializing MD job…' : 'Launch'}</button></>}
                    <p className="text-center text-[11px] text-slate-600">Launch creates one scheduler-visible Job. Managed input references are resolved by the server; GPU placement and materialization remain server-owned.</p>
                </aside>
            </div>
        </div>
    );
}
