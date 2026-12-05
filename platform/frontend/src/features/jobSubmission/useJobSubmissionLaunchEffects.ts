import { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import { useLocation, useNavigate, useSearchParams } from 'react-router-dom';
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import {
    api,
    completeCurrentLaunchContext,
    EXECUTION_TARGET_STORAGE_KEY,
    submitJob,
    type StructureSourceSelection,
} from '../../lib/api';
import { binderAuthoringKey, readBinderAuthoringSession } from '../../lib/binderAuthoringSession';
import { loadPredictionOperationDetour } from '../../lib/binderSelectedRound';
import { deNovoAuthoringEnvelope } from '../../lib/deNovoAuthoring';
import { isDeNovoDestination, prepareDeNovoContinuation, type DeNovoDestination } from '../../lib/deNovoContinuation';
import type { DeNovoDraftPreparation } from '../../lib/deNovoDocumentCapture';
import { getLaunchContext } from '../../lib/projectManager';
import {
    DE_NOVO_TEMPLATE,
    deNovoNavigation,
    deNovoRouteValues,
    deNovoSearch,
    isDeNovoModel,
    type DeNovoNavigationState,
} from '../../components/deNovoWorkflowRoute';
import {
    buildMolecularDynamicsHandoffInitialValues,
    loadMolecularDynamicsDraft,
    parseMolecularDynamicsHandoffRoute,
} from '../../components/gen2StartingStructureState.js';
import { canonicalLauncherTemplateId } from '../../components/jobSubmissionTemplateState.js';
import { useProjectWorkflowSetup } from '../../components/project-manager/ProjectWorkflowSetup';
import {
    buildPreparedStructureRequest,
    resolvePreparedStructureScheduler,
} from './jobSubmissionHelpers';
import { useProjectJobCard } from './useProjectJobCard';

export function useJobSubmissionLaunchEffects() {
    const queryClient = useQueryClient();
    const navigate = useNavigate();
    const location = useLocation();
    const [searchParams, setSearchParams] = useSearchParams();
    const projectSetup = useProjectWorkflowSetup();
    const projectCard = useProjectJobCard();
    const projectDraftActive = projectSetup.active || projectCard.active;
    const [projectDraftValues, setProjectDraftValues] = useState<Record<string, UntypedApiValue>>({});
    const [projectActionError, setProjectActionError] = useState<string | null>(null);
    const [projectActionBusy, setProjectActionBusy] = useState(false);

    const [retainedBinderSession] = useState(() =>
        !projectDraftActive && !localStorage.getItem('clonedJobData')
            ? readBinderAuthoringSession(sessionStorage, binderAuthoringKey(location.search))
            : undefined,
    );
    useEffect(() => {
        if (!retainedBinderSession) return;
        if (retainedBinderSession.execution_target_id) {
            sessionStorage.setItem(EXECUTION_TARGET_STORAGE_KEY, retainedBinderSession.execution_target_id);
        } else {
            sessionStorage.removeItem(EXECUTION_TARGET_STORAGE_KEY);
        }
        window.dispatchEvent(new Event('bms:execution-target-change'));
    }, [retainedBinderSession]);

    const mdHandoff = useMemo(() => {
        const hasMdHandoff = searchParams.get('template') === 'molecular_dynamics'
            || ['source_sequence_id', 'return_template', 'md_draft_id', 'source_prediction_job_id', 'source_design_id', 'source_cm_request_id', 'source_cm_candidate_id', 'source_cm_label'].some((key) => searchParams.has(key));
        if (!hasMdHandoff) return { route: null, error: '' };
        try {
            return { route: parseMolecularDynamicsHandoffRoute(`?${searchParams.toString()}`), error: '' };
        } catch (error) {
            return { route: null, error: error instanceof Error ? error.message.slice(0, 512) : 'Invalid Molecular Dynamics handoff route.' };
        }
    }, [searchParams]);

    const operationProject = searchParams.get('operation_project_id');
    const operationSetup = searchParams.get('operation_setup_context_id');
    const standaloneMdOperation = searchParams.get('md_operation_id');
    const durableMdDetour = useQuery({
        queryKey: ['md-operation-detour', operationProject, operationSetup, standaloneMdOperation],
        queryFn: async () => standaloneMdOperation
            ? (await api.get<Awaited<ReturnType<typeof loadPredictionOperationDetour>>>(`/api/molecular-dynamics/prediction-detours/${standaloneMdOperation}`)).data
            : loadPredictionOperationDetour({ project_id: operationProject!, setup_context_id: operationSetup! }),
        enabled: Boolean(standaloneMdOperation || (operationProject && operationSetup)),
        retry: false,
    });
    const mdHandoffInitialValues = useMemo<Record<string, UntypedApiValue> | undefined>(() => {
        const route = mdHandoff.route;
        if (!route) return undefined;
        const savedDraft = durableMdDetour.data?.md_draft ?? (route.draftId ? loadMolecularDynamicsDraft(sessionStorage, route.draftId) : null);
        return buildMolecularDynamicsHandoffInitialValues(route, savedDraft) as Record<string, UntypedApiValue>;
    }, [mdHandoff.route, durableMdDetour.data]);

    const launchContextId = searchParams.get('launch_context_id')
        ?? (searchParams.get('template') === 'molecular_dynamics'
            && typeof mdHandoffInitialValues?.md_destination_launch_context_id === 'string'
            ? mdHandoffInitialValues.md_destination_launch_context_id
            : null);
    useEffect(() => {
        // Restore only MD's destination. The predictor must not claim the MD stage.
        if (searchParams.get('template') !== 'molecular_dynamics' || !launchContextId || searchParams.has('launch_context_id')) return;
        const restored = new URLSearchParams(searchParams);
        restored.set('launch_context_id', launchContextId);
        setSearchParams(restored, { replace: true });
    }, [searchParams, launchContextId, setSearchParams]);

    const launchContextQuery = useQuery({
        queryKey: ['launch-context', launchContextId],
        queryFn: ({ signal }) => getLaunchContext(launchContextId as string, signal),
        enabled: Boolean(launchContextId),
        retry: false,
    });
    const recoveredLaunchRef = useRef<string | null>(null);
    useEffect(() => {
        const recoveryJobId = launchContextQuery.data?.recovery_job_id;
        if (!recoveryJobId || recoveredLaunchRef.current === recoveryJobId) return;
        recoveredLaunchRef.current = recoveryJobId;
        void completeCurrentLaunchContext({ id: recoveryJobId }).then((returnUri) => {
            if (returnUri) navigate(returnUri);
        });
    }, [launchContextQuery.data?.recovery_job_id, navigate]);

    const bc2DirectEntry = searchParams.get('model') === 'bindcraft2';
    const bc2DirectMode = searchParams.get('mode') || 'campaign';
    const urlTemplate = searchParams.get('template');
    const legacyMutagenesisRoute = urlTemplate === 'mutagenesis';
    const normalizedUrlTemplate = legacyMutagenesisRoute ? 'structure_prediction' : canonicalLauncherTemplateId(urlTemplate);
    const routeTemplateId = bc2DirectEntry
        ? 'binder_design'
        : isDeNovoModel(normalizedUrlTemplate) || isDeNovoModel(searchParams.get('model'))
            ? DE_NOVO_TEMPLATE
            : normalizedUrlTemplate;

    const continuationSource = searchParams.get('source_structure');
    const continuationDestination = searchParams.get('continuation');
    const continuationState = searchParams.get('rfd4_state');
    const continuationKey = `${continuationDestination}:${continuationSource}:${continuationState}`;
    const appliedContinuation = useRef<string | null>(null);
    const continuationQuery = useQuery({
        queryKey: ['de-novo-continuation', continuationKey],
        enabled: Boolean(
            continuationSource
            && isDeNovoDestination(continuationDestination)
            && (!projectSetup.active || (projectSetup.setup && !projectSetup.settings.sequence_continuation)),
        ),
        staleTime: Infinity,
        retry: false,
        queryFn: () => prepareDeNovoContinuation(
            JSON.parse(continuationSource!) as StructureSourceSelection,
            continuationDestination as DeNovoDestination,
            continuationState ? JSON.parse(continuationState) : undefined,
        ),
    });

    const deNovoDraftRef = useRef<Record<string, unknown> | undefined>(undefined);
    const deNovoRoute = useMemo(() => deNovoRouteValues(searchParams), [searchParams]);
    const deNovoNavigationState = useMemo(() => deNovoNavigation(deNovoRoute), [deNovoRoute]);
    const navigateDeNovo = useCallback((state: DeNovoNavigationState, replace = false) => {
        const next = deNovoSearch(searchParams, state);
        if (next.toString() !== searchParams.toString()) {
            navigate({ pathname: location.pathname, search: `?${next}`, hash: location.hash }, { replace });
        }
    }, [searchParams, navigate, location.pathname, location.hash]);

    const deNovoPreparation = useRef<DeNovoDraftPreparation['current']>(null);
    const [deNovoCaptureError, setDeNovoCaptureError] = useState('');
    const prepareDeNovoDraft = async () => {
        await deNovoPreparation.current?.();
        return deNovoAuthoringEnvelope(deNovoDraftRef.current ?? {});
    };
    const reportDeNovoDraft = useCallback((draft: Record<string, unknown>) => {
        deNovoDraftRef.current = draft;
        if (projectDraftActive) setProjectDraftValues(deNovoAuthoringEnvelope(draft));
    }, [projectDraftActive]);
    useEffect(() => {
        const refresh = () => {
            if (deNovoDraftRef.current && projectDraftActive) {
                setProjectDraftValues(deNovoAuthoringEnvelope(deNovoDraftRef.current));
            }
        };
        window.addEventListener('bms:execution-target-change', refresh);
        window.addEventListener('bms:execution-policy-change', refresh);
        return () => {
            window.removeEventListener('bms:execution-target-change', refresh);
            window.removeEventListener('bms:execution-policy-change', refresh);
        };
    }, [projectDraftActive]);

    const preparedStructureModelId = launchContextQuery.data?.pinned_scheduler?.model_id;
    const isPreparedStructureFamily = ['boltz2', 'protenix', 'opendde'].includes(String(preparedStructureModelId));
    const preparedStructureScheduler = resolvePreparedStructureScheduler(launchContextQuery.data);
    const preparedStructureRequest = buildPreparedStructureRequest(preparedStructureScheduler);
    const submitPreparedStructure = useMutation({
        mutationFn: async () => {
            if (!preparedStructureRequest) {
                throw new Error('The prepared Project structure-prediction scheduler is unavailable.');
            }
            const response = await submitJob(preparedStructureRequest);
            return {
                response: response.data,
                returnUri: await completeCurrentLaunchContext(response.data),
            };
        },
        onSuccess: ({ returnUri }) => {
            queryClient.invalidateQueries({ queryKey: ['jobs'] });
            navigate(returnUri ?? '/');
        },
    });

    return {
        queryClient,
        navigate,
        location,
        searchParams,
        setSearchParams,
        projectSetup,
        projectCard,
        projectDraftValues,
        setProjectDraftValues,
        projectActionError,
        setProjectActionError,
        projectActionBusy,
        setProjectActionBusy,
        retainedBinderSession,
        mdHandoff,
        operationProject,
        operationSetup,
        standaloneMdOperation,
        durableMdDetour,
        mdHandoffInitialValues,
        launchContextId,
        launchContextQuery,
        bc2DirectEntry,
        bc2DirectMode,
        legacyMutagenesisRoute,
        routeTemplateId,
        continuationSource,
        continuationDestination,
        continuationKey,
        appliedContinuation,
        continuationQuery,
        deNovoDraftRef,
        deNovoRoute,
        deNovoNavigationState,
        navigateDeNovo,
        deNovoPreparation,
        deNovoCaptureError,
        setDeNovoCaptureError,
        prepareDeNovoDraft,
        reportDeNovoDraft,
        isPreparedStructureFamily,
        preparedStructureScheduler,
        preparedStructureRequest,
        submitPreparedStructure,
    };
}
