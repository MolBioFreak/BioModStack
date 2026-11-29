import { loadPredictionOperationDetour } from '../lib/binderSelectedRound';
import { isDeNovoDestination, prepareDeNovoContinuation, continuationRoleDefaults, nativeSequenceInput, type DeNovoDestination } from '../lib/deNovoContinuation';
import { SequenceContinuationWorkbenchHeader } from './SequenceContinuationWorkbenchHeader';
import { sourceResultReturn } from '../lib/sourceResultReturn';
import { deNovoAuthoringEnvelope, deNovoEditorState } from '../lib/deNovoAuthoring';
import { DeNovoDraftPreparationContext, type DeNovoDraftPreparation } from '../lib/deNovoDocumentCapture';
import { materializeExactStructure, type StructureSourceSelection } from '../lib/api';
import { launcherWorkflowTemplates, launcherExperimentalTemplates, visibleLauncherTemplates } from '../lib/launcherCatalog';


import { lazy, Suspense, useState, useEffect, useRef, useMemo, useCallback } from 'react';
import { foldCpTopologyMeaning, foldCpConfidenceCaveat } from './FoldCpTopologyControl';
import { ParamField, compactUiCopy } from './ModelParameterField';
const CalibyNativeForm = lazy(() => import('./CalibyNativeForm').then(m => ({ default: m.CalibyNativeForm })));
const ProtonPottsSettings = lazy(() => import('./ProtonPottsSettings').then(m => ({ default: m.ProtonPottsSettings })));
const LigandMPNNDesignForm = lazy(() => import('./LigandMPNNDesignForm').then(m => ({ default: m.LigandMPNNDesignForm })));
const NativeBinderGeneration = lazy(() => import('./NativeBinderGeneration').then(m => ({ default: m.NativeBinderGeneration })));
const BinderRoundSettings = lazy(() => import('./BinderRoundSettings').then(m => ({ default: m.BinderRoundSettings })));
import { binderAuthoringKey, readBinderAuthoringSession, writeBinderAuthoringSession } from '../lib/binderAuthoringSession';
import { hydrateBinderRound } from '../lib/binderRound';
import { binderEngineSearch, type BC2ShellSourceHandoff } from '../lib/binderShell';
import { canonicalBindCraft2Entry } from './tabs/BindCraft2Tab';
const BindCraft2LifecycleDraft = lazy(() => import('./BindCraft2Campaign').then(m => ({ default: m.BindCraft2LifecycleDraft })));
import { fetchNativeGenerationInventory, nativeBinderDraft, submitNativeBinderRequest, type NativeBinderModel, nativeBinderField } from '../lib/nativeBinderAuthoring';
import { FampnnAnalysisControls, fampnnOverridePayload, hydrateFampnnOverrides, fampnnUserParams } from './FampnnAnalysisControls';
import { Link, useLocation, useNavigate, useSearchParams } from 'react-router-dom';
import { useQuery, useMutation, useQueryClient } from '@tanstack/react-query';
import { api, EXECUTION_TARGET_STORAGE_KEY, completeCurrentLaunchContext, fetchModels, fetchModelById, submitJob, fetchTemplates, fetchTemplateById, fetchInputPresets, type Job } from '../lib/api';
import { getLaunchContext, type JsonObject } from '../lib/projectManager';
import { SequenceManagerModal } from './SequenceManagerModal';
import { TemplateManagerModal } from './TemplateManagerModal';
import { buildMutagenesisWorkflowRequest } from '../lib/mutagenesisWorkflowRequest';
const MutagenesisTemplate = lazy(() => import('./MutagenesisTemplate').then(m => ({ default: m.MutagenesisTemplate })));
const AntibodyDenovoTemplate = lazy(() => import('./AntibodyDenovoTemplate').then(m => ({ default: m.AntibodyDenovoTemplate })));

const StructurePredictionTemplate = lazy(() => import('./StructurePredictionTemplate').then(m => ({ default: m.StructurePredictionTemplate })));


const ProteinModificationTemplate = lazy(() => import('./ProteinModificationTemplate').then(m => ({ default: m.ProteinModificationTemplate })));
import { DE_NOVO_TEMPLATE, DE_NOVO_ROUTE_KEYS, deNovoSavedValues, deNovoRouteValues, deNovoNavigation, deNovoSearch, isDeNovoModel, type DeNovoNavigationState } from './deNovoWorkflowRoute';

const MolecularDynamicsTemplate = lazy(() => import('./MolecularDynamicsTemplate').then(m => ({ default: m.MolecularDynamicsTemplate })));
import {
    buildMolecularDynamicsHandoffInitialValues,
    loadMolecularDynamicsDraft,
    parseMolecularDynamicsHandoffRoute,
} from './gen2StartingStructureState.js';
const ConformationalMappingLauncher = lazy(() => import('./conformationalMapping/ConformationalMappingLauncher').then(m => ({ default: m.ConformationalMappingLauncher })));
import { LigandSelector, type LigandEntry } from './LigandSelector';
import { ModelDocumentationLinks, getModelDocumentationLinks, type ModelDocumentationTopic } from './ModelDocumentationLinks';
import { getDedicatedTemplateInitialValues, isDedicatedLauncherTemplate } from './jobSubmissionTemplateState.js';
import { getWorkflowModelTopics } from './workflowModelInventory.js';
import { isAntibodyPipelineMode } from '../lib/antibodyModes';
import { ModelIntegrationControl, useModelIntegrationConfig } from './ModelIntegrationControl';
import FrustratometerSettingsPanel from './frustratometer/FrustratometerSettingsPanel';
import { ExecutionTargetPicker } from './ExecutionTargetPicker';
import { ExecutionPolicyControl } from './ExecutionPolicyControl';
import { JobLauncherRecentRunsStrip, JobLauncherSavedTemplatesRail, useLauncherSavedTemplates } from './JobLauncherQuickStart';
import { initialExecutionPolicy, newJobExecutionPolicy, normalizeResultPolicy } from '../lib/executionPolicy';
import { ProjectTechnicalDetails, ProjectWorkflowSetupBanner, useProjectWorkflowSetup } from './project-manager/ProjectWorkflowSetup';
import {
    mergeFrustratometerLaunchParams,
    resolveFrustratometerWorkflowId,
} from './frustratometer/frustratometerLaunchParams';
import {
    cloneDefaultFrustratometerSettings,
    hydrateFrustratometerSettings,
    type FrustratometerSettings,
} from '../lib/frustratometerApi';


import { FileBrowser } from './FileBrowser';

const MODEL_DOCUMENTATION_TOPIC_KEYS = new Set<ModelDocumentationTopic>([
    'alphafold2', 'boltz2', 'boltzgen', 'caliby', 'chai1', 'confornets', 'disco', 'esmfold2',
    'fampnn', 'fold_cp', 'laproteina', 'ligandmpnn', 'ppiflow', 'proteinmpnn', 'protenix', 'rf3',
    'rfantibody',
]);

const getTemplateDocumentationTopics = (
    template: UntypedApiValue | null | undefined,
    launchParams?: UntypedApiValue | null,
): ModelDocumentationTopic[] => {
    const selectedTopic = String(
        launchParams?.workflow_model_topic
        || launchParams?.model_documentation_topic
        || launchParams?.mapping_model
        || template?.preset_params?.workflow_model_topic
        || template?.preset_params?.model_documentation_topic
        || ''
    ).trim() as ModelDocumentationTopic;
    if (selectedTopic && MODEL_DOCUMENTATION_TOPIC_KEYS.has(selectedTopic)) return [selectedTopic];

    const workflowTopics = getWorkflowModelTopics(template?.id || template?.model_id);
    if (workflowTopics.length > 0) return workflowTopics;

    const identity = `${template?.id || ''} ${template?.model_id || ''} ${template?.name || ''}`.toLowerCase();
    if (identity.includes('boltz_cp_experimental') || identity.includes('fold-cp')) return ['fold_cp', 'boltz2'];
    if (identity.includes('confornets')) return ['confornets'];
    if (identity.includes('esmfold2')) return ['esmfold2'];
    if (identity.includes('protein_modification_experimental') || identity.includes('protein_local_redesign') || identity.includes('local redesign')) return ['rfd4_proteina', 'disco', 'laproteina', 'complexa', 'proteinmpnn', 'fampnn', 'ligandmpnn', 'caliby', 'protonpottsmpnn', 'protenix', 'boltz2', 'esmfold2'];
    if (identity.includes('antibody_denovo') || identity.includes('nanobody') || identity.includes('rfantibody')) return ['boltzgen', 'ppiflow', 'bindcraft2', 'fampnn', 'caliby', 'proteinmpnn', 'protonpottsmpnn', 'protenix', 'boltz2', 'esmfold2'];

    if (identity.includes('structure_prediction') || identity.includes('structure prediction')) return ['boltz2', 'fold_cp', 'protenix', 'esmfold2'];
    if (identity.includes('molecular_dynamics') || identity.includes('gromacs')) return ['gromacs'];
    if (identity.includes('boltz')) return ['boltz2'];
    return [];
};

const getModelDocumentationTopics = (model: UntypedApiValue | null | undefined): ModelDocumentationTopic[] => {
    const workflowTopics = getWorkflowModelTopics(model?.id);
    if (workflowTopics.length > 0) return workflowTopics;

    const identity = `${model?.id || ''} ${model?.name || ''} ${model?.category || ''}`.toLowerCase();
    if (identity.includes('boltz_cp_experimental') || identity.includes('fold-cp')) return ['fold_cp', 'boltz2'];
    if (identity.includes('confornets')) return ['confornets'];
    if (identity.includes('esmfold2')) return ['esmfold2'];
    if (identity.includes('protenix')) return ['protenix'];
    if (identity.includes('rf3') || identity.includes('rosettafold')) return ['rf3'];
    if (identity.includes('rfd4_proteina') || identity.includes('rfd4-proteina')) return ['rfd4_proteina'];
    if (identity.includes('complexa')) return ['complexa'];
    if (identity.includes('bindcraft2')) return ['bindcraft2'];
    if (identity.includes('protonpottsmpnn')) return ['protonpottsmpnn'];
    if (identity.includes('antibody') || identity.includes('rfantibody')) return ['boltzgen', 'ppiflow', 'bindcraft2', 'fampnn', 'caliby', 'proteinmpnn', 'protonpottsmpnn', 'protenix', 'boltz2', 'esmfold2'];
    if (identity.includes('boltzgen')) return ['boltzgen'];
    if (identity.includes('boltz2') || identity.includes('boltz-2')) return ['boltz2'];
    return [];
};

const getCompactTemplateDescription = (template: UntypedApiValue): string => {
    switch (template.id) {
        case 'structure_prediction':
            return 'Predict proteins, nucleic acids, and complexes.';
        case 'antibody_denovo':
            return 'Generate, refine, validate, and review nanobody candidates.';

        case 'protein_modification_experimental':
        case 'protein_local_redesign':
            return 'Generate new proteins or remodel selected regions of an existing structure.';
        case 'boltz_cp_experimental':
            return 'NVIDIA Fold-CP predictor inside Structure Prediction.';
        case 'conformational_mapping':
            return 'Complete-complex Protenix v2 ensembles, canonical ConforNets/import alternatives, residue mapping, PyTorch Frustratometer landscapes, and support-ranked comparison.';
        case 'esmfold2':
            return 'ESMFold2 engine inside Structure Prediction.';
        case 'mutagenesis':
            return 'Build variant libraries and predict structures.';
        default:
            return template.short_description || template.summary || template.description || '';
    }
};

export function JobSubmission() {
    const [initialReturnPolicy, setInitialReturnPolicy] = useState(initialExecutionPolicy);
    const queryClient = useQueryClient();
    const navigate = useNavigate();
    const location = useLocation();
    const [searchParams, setSearchParams] = useSearchParams();
    const projectSetup = useProjectWorkflowSetup();
    const [retainedBinderSession] = useState(() => !projectSetup.active && !localStorage.getItem('clonedJobData')
        ? readBinderAuthoringSession(sessionStorage, binderAuthoringKey(location.search)) : undefined);
    useEffect(() => {
        if (!retainedBinderSession) return;
        if (retainedBinderSession.execution_target_id) sessionStorage.setItem(EXECUTION_TARGET_STORAGE_KEY, retainedBinderSession.execution_target_id);
        else sessionStorage.removeItem(EXECUTION_TARGET_STORAGE_KEY);
        window.dispatchEvent(new Event('bms:execution-target-change'));
    }, [retainedBinderSession]);
    const mdHandoff = useMemo(() => {
        const hasMdHandoff = searchParams.get('template') === 'molecular_dynamics'
            || ['source_sequence_id', 'return_template', 'md_draft_id', 'source_prediction_job_id', 'source_design_id'].some(key => searchParams.has(key));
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
    const durableMdDetour = useQuery({ queryKey: ['md-operation-detour', operationProject, operationSetup, standaloneMdOperation],
        queryFn: async () => standaloneMdOperation
            ? (await api.get<Awaited<ReturnType<typeof loadPredictionOperationDetour>>>(`/api/molecular-dynamics/prediction-detours/${standaloneMdOperation}`)).data
            : loadPredictionOperationDetour({ project_id: operationProject!, setup_context_id: operationSetup! }),
        enabled: Boolean(standaloneMdOperation || operationProject && operationSetup), retry: false });
    const mdHandoffInitialValues = useMemo<Record<string, UntypedApiValue> | undefined>(() => {
        const route = mdHandoff.route;
        if (!route) return undefined;
        const savedDraft = durableMdDetour.data?.md_draft ?? (route.draftId ? loadMolecularDynamicsDraft(sessionStorage, route.draftId) : null);
        return buildMolecularDynamicsHandoffInitialValues(route, savedDraft) as Record<string, UntypedApiValue>;
    }, [mdHandoff.route, durableMdDetour.data]);
    const launchContextId = searchParams.get('launch_context_id')
        ?? (searchParams.get('template') === 'molecular_dynamics'
            && typeof mdHandoffInitialValues?.md_destination_launch_context_id === 'string'
            ? mdHandoffInitialValues.md_destination_launch_context_id : null);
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
    const [wizardMode, setWizardMode] = useState<'templates' | 'experimental' | 'manual'>(() => searchParams.has('model') && !bc2DirectEntry && !isDeNovoModel(searchParams.get('model')) ? 'manual' : 'templates');

    // Read template from URL, allows page refresh and bookmarking
    const urlTemplate = searchParams.get('template');
    const routeTemplateId = bc2DirectEntry ? 'antibody_denovo' : isDeNovoModel(urlTemplate) || isDeNovoModel(searchParams.get('model'))
        ? DE_NOVO_TEMPLATE
        : urlTemplate;
    const [selectedTemplateId, setSelectedTemplateIdInternal] = useState<string | null>(routeTemplateId);
    const [engineChooserOpen, setEngineChooserOpen] = useState(false);

    const pendingTemplateRoute = useRef<string | null | undefined>(undefined);
    // Wrapper to sync state with URL
    const setSelectedTemplateId = useCallback((id: string | null) => {
        const canonicalId = id;
        pendingTemplateRoute.current = canonicalId;
        setSelectedTemplateIdInternal(canonicalId);
        setEngineChooserOpen(false);
        const next = new URLSearchParams(searchParams);
        if (canonicalId) {
            next.set('template', canonicalId);
        } else {
            next.delete('template');
        }
        next.delete('model'); next.delete('mode'); next.delete('engine');
        if (canonicalId !== DE_NOVO_TEMPLATE) DE_NOVO_ROUTE_KEYS.forEach(key => next.delete(key));
        setSearchParams(next, { replace: true });
    }, [searchParams, setSearchParams]);
    const [selectedModelId, setSelectedModelId] = useState<string | null>(() => bc2DirectEntry ? null : searchParams.get('model'));
    const [selectedModeId, setSelectedModeId] = useState<string | null>(() => bc2DirectEntry ? null : searchParams.get('mode'));
    useEffect(() => {
        const canonical = canonicalBindCraft2Entry(location.search);
        if (canonical !== location.search) setSearchParams(new URLSearchParams(canonical), { replace: true });
    }, [location.search, setSearchParams]);
    // Explicit model handoffs and mode changes must reopen the same editor on
    // refresh, without resurrecting the template or the retired model catalog.
    useEffect(() => {
        if (wizardMode !== 'manual' || !selectedModelId) return;
        const next = new URLSearchParams(searchParams);
        next.delete('template');
        next.delete('engine');
        next.set('model', selectedModelId);
        if (selectedModeId) next.set('mode', selectedModeId);
        else next.delete('mode');
        if (next.toString() !== searchParams.toString()) {
            pendingTemplateRoute.current = null;
            setSearchParams(next, { replace: true });
        }
    }, [wizardMode, selectedModelId, selectedModeId, searchParams, setSearchParams]);
    const [jobName, setJobName] = useState<string>(retainedBinderSession?.job_name ?? '');
    const [params, setParams] = useState<Record<string, UntypedApiValue>>({});
    // Keep user scopes in the canonical cloned/saved request state.
    const fampnnOverrides = params.fampnn_analysis_overrides;
    const setFampnnOverrides = (value: unknown) => setParams(previous => ({ ...previous, fampnn_analysis_overrides: value }));
    let fampnnError = '';
    try { hydrateFampnnOverrides(fampnnOverrides); } catch (error) { fampnnError = String(error); }

    const [explicitRunFrustratometer, setExplicitRunFrustratometer] = useState<boolean | undefined>(undefined);
    const [frustratometerSettings, setFrustratometerSettings] = useState<FrustratometerSettings>(() => (
        cloneDefaultFrustratometerSettings()
    ));
    const [showFileBrowser, setShowFileBrowser] = useState<string | null>(null);
    const [showSequenceManager, setShowSequenceManager] = useState(false);
    const [showTemplateManager, setShowTemplateManager] = useState(false);
    const [sequenceToSave, setSequenceToSave] = useState<{ sequence: string; name?: string } | null>(null);
    const [activeSequenceField, setActiveSequenceField] = useState<string>('sequence');
    const [ligands, setLigands] = useState<LigandEntry[]>([]);
    const [showAdvanced, setShowAdvanced] = useState(false);
    const [clonedValues, setClonedValues] = useState<Record<string, UntypedApiValue> | undefined>(() => retainedBinderSession ?? (bc2DirectEntry ? {
        model_id: 'bindcraft2', mode: bc2DirectMode, denovo_generator: 'bindcraft2',
        ...(searchParams.has('bc2_source_job_id') ? { bc2_source_job_id: searchParams.get('bc2_source_job_id') } : {}),
        ...(searchParams.has('bc2_action_options') ? { bc2_action_options: (() => { try { return JSON.parse(searchParams.get('bc2_action_options')!); } catch { return searchParams.get('bc2_action_options'); } })() } : {}),
    } : undefined));
    const continuationSource = searchParams.get('source_structure');
    const continuationDestination = searchParams.get('continuation');
    const continuationState = searchParams.get('rfd4_state');
    const continuationKey = `${continuationDestination}:${continuationSource}:${continuationState}`;
    const appliedContinuation = useRef<string | null>(null);
    const continuationQuery = useQuery({
        queryKey: ['de-novo-continuation', continuationKey],
        enabled: Boolean(continuationSource && isDeNovoDestination(continuationDestination)
            && (!projectSetup.active || (projectSetup.setup && !projectSetup.settings.sequence_continuation))),
        staleTime: Infinity, retry: false,
        queryFn: () => prepareDeNovoContinuation(JSON.parse(continuationSource!) as StructureSourceSelection, continuationDestination as DeNovoDestination, continuationState ? JSON.parse(continuationState) : undefined),
    });
    useEffect(() => {
        if (!continuationQuery.data || appliedContinuation.current === continuationKey || (projectSetup.active && (!projectSetup.setup || projectSetup.settings.sequence_continuation))) return;
        appliedContinuation.current = continuationKey;
        const preparedValues = continuationDestination === 'sequence'
            ? { sequence_continuation: true, ...continuationQuery.data, ...nativeSequenceInput(selectedModelId || 'proteinmpnn', continuationQuery.data._source_prepared, continuationQuery.data._source_native_prepared, selectedModeId || undefined) }
            : { ...continuationQuery.data, ...(continuationDestination?.startsWith('rfd4_') ? {
                native_recipe: continuationDestination === 'rfd4_partial' ? 'partial'
                    : continuationDestination === 'rfd4_inverse' ? 'inverse' : 'annotated',
            } : {}) };
        // Saved setup fields (including explicit empty roles) are authored values,
        // not missing defaults. Acquisition must not overwrite them on a cold load.
        const values = projectSetup.active ? { ...preparedValues, ...projectSetup.settings } : preparedValues;
        setClonedValues(values); setParams(values);
        setDedicatedTemplateVersion(version => version + 1);
    }, [continuationQuery.data, continuationKey, projectSetup.active, projectSetup.setup]);
    const deNovoDraftRef = useRef<Record<string, unknown> | undefined>(undefined);
    const deNovoRoute = useMemo(() => deNovoRouteValues(searchParams), [searchParams]);
    const deNovoNavigationState = useMemo(() => deNovoNavigation(deNovoRoute), [deNovoRoute]);
    const deNovoInitialValues = useMemo(() => ({ ...deNovoRoute, ...clonedValues }), [deNovoRoute, clonedValues]);
    const navigateDeNovo = useCallback((state: DeNovoNavigationState, replace = false) => {
        const next = deNovoSearch(searchParams, state);
        if (next.toString() !== searchParams.toString()) {
            navigate({ pathname: location.pathname, search: `?${next}`, hash: location.hash }, { replace });
        }
    }, [searchParams, navigate, location.pathname, location.hash]);
    const binderDraftRef = useRef<Record<string, UntypedApiValue> | undefined>(retainedBinderSession?.binder_workflow_draft);
    const [binderInitialDraft, setBinderInitialDraft] = useState<Record<string, UntypedApiValue> | undefined>(undefined);
    const binderNativeDrafts = useRef<Record<string, Record<string, UntypedApiValue>>>(retainedBinderSession?.binder_native_drafts ?? {});
    useEffect(() => {
        if (clonedValues?.binder_native_drafts && typeof clonedValues.binder_native_drafts === 'object') {
            binderNativeDrafts.current = { ...clonedValues.binder_native_drafts };
        }
    }, [clonedValues]);
    const [projectDraftValues, setProjectDraftValues] = useState<Record<string, UntypedApiValue>>({});
    const hydratedProjectSetup = useRef<string | null>(null);
    const [projectActionError, setProjectActionError] = useState<string | null>(null);
    const [projectActionBusy, setProjectActionBusy] = useState(false);
    const deNovoPreparation = useRef<DeNovoDraftPreparation['current']>(null);
    const [deNovoCaptureError, setDeNovoCaptureError] = useState('');
    const prepareDeNovoDraft = async () => {
        await deNovoPreparation.current?.();
        return deNovoAuthoringEnvelope(deNovoDraftRef.current ?? {});
    };
    const reportDeNovoDraft = useCallback((draft: Record<string, unknown>) => {
        deNovoDraftRef.current = draft;
        if (projectSetup.active) setProjectDraftValues(deNovoAuthoringEnvelope(draft));
    }, [projectSetup.active]);
    useEffect(() => {
        const refresh = () => { if (deNovoDraftRef.current && projectSetup.active) setProjectDraftValues(deNovoAuthoringEnvelope(deNovoDraftRef.current)); };
        window.addEventListener('bms:execution-target-change', refresh);
        window.addEventListener('bms:execution-policy-change', refresh);
        return () => { window.removeEventListener('bms:execution-target-change', refresh); window.removeEventListener('bms:execution-policy-change', refresh); };
    }, [projectSetup.active]);
    useEffect(() => {
        if (!projectSetup.active || !projectSetup.setup) { hydratedProjectSetup.current = null; return; }
        const identity = `${projectSetup.setup.project_id}:${projectSetup.setup.setup_context_id}`;
        if (hydratedProjectSetup.current === identity) return;
        hydratedProjectSetup.current = identity;
        setBinderInitialDraft(undefined);
        binderDraftRef.current = undefined;
        setClonedValues((projectSetup.settings.editor_state ?? projectSetup.settings) as Record<string, UntypedApiValue>);
        setProjectDraftValues(projectSetup.settings as Record<string, UntypedApiValue>);
        const draft = (projectSetup.settings.editor_state ?? projectSetup.settings) as Record<string, UntypedApiValue>;
        if ((draft.modification_mode || draft.generator) && draft.execution_policy) setInitialReturnPolicy({ remote_result_policy: normalizeResultPolicy(draft.execution_policy.remote_result_policy) });
        if ((draft.model_id === 'protonpottsmpnn' || draft.modification_mode || draft.generator) && Object.hasOwn(draft, 'execution_target_id')) {
            if (draft.execution_target_id) sessionStorage.setItem(EXECUTION_TARGET_STORAGE_KEY, draft.execution_target_id);
            else sessionStorage.removeItem(EXECUTION_TARGET_STORAGE_KEY);
            window.dispatchEvent(new Event('bms:execution-target-change'));
        }
        if (draft.sequence_continuation) appliedContinuation.current = continuationKey;
        binderNativeDrafts.current = { ...draft.binder_native_drafts };
        if (draft.binder_workflow_draft) binderDraftRef.current = draft.binder_workflow_draft;
        if ((['protonpottsmpnn', 'ppiflow', 'boltzgen', 'proteinmpnn', 'fampnn'].includes(String(draft.model_id))
            || (draft.model_id === 'caliby_experimental' && ['ensemble_design', 'sidechain_pack'].includes(draft.mode))
            || (draft.model_id === 'ligandmpnn' && ['ligand_aware', 'ntp_aware', 'metal_aware', 'dna_aware'].includes(draft.mode))) && typeof draft.mode === 'string') {
            setWizardMode('manual'); setSelectedTemplateId(null);
            setSelectedModelId(draft.model_id); setSelectedModeId(draft.mode);
            setParams(draft); setJobName(typeof draft.job_name === 'string' ? draft.job_name : '');
        }
    }, [projectSetup.active, projectSetup.setup?.project_id, projectSetup.setup?.setup_context_id, projectSetup.setup?.generation]);
    const molecularDynamicsInitialValues = useMemo<Record<string, UntypedApiValue>>(
        () => ({ ...(clonedValues || {}), ...(mdHandoffInitialValues || {}) }),
        [clonedValues, mdHandoffInitialValues],
    );
    const [dedicatedTemplateVersion, setDedicatedTemplateVersion] = useState(0);
    const hydratedLaunchContextRef = useRef<string | null>(null);
    useEffect(() => {
        const context = launchContextQuery.data;
        const scheduler = context?.pinned_scheduler as UntypedApiValue | null | undefined;
        const schedulerParams = scheduler?.params;
        if (
            !context?.launch_context_id
            || hydratedLaunchContextRef.current === context.launch_context_id
            || !scheduler
            || !['esmfold2', 'boltz2', 'protenix', 'molecular_dynamics'].includes(String(scheduler.model_id))
            || !schedulerParams
            || typeof schedulerParams !== 'object'
            || Array.isArray(schedulerParams)
        ) return;
        const paramsFromContext = schedulerParams as Record<string, UntypedApiValue>;
        const isMdContext = scheduler.model_id === 'molecular_dynamics';
        const loadedJobName = typeof scheduler.name === 'string' && scheduler.name.trim()
            ? scheduler.name
            : String(paramsFromContext.name || paramsFromContext.job_name || (isMdContext ? 'molecular_dynamics' : 'structure_prediction'));
        const nextValues: Record<string, UntypedApiValue> = isMdContext
            ? {
                name: loadedJobName,
                job_name: loadedJobName,
                model_id: scheduler.model_id,
                mode: scheduler.mode,
                intent: paramsFromContext,
            }
            : {
                ...paramsFromContext,
                name: loadedJobName,
                job_name: loadedJobName,
                model_id: scheduler.model_id,
                mode: scheduler.mode,
            };
        hydratedLaunchContextRef.current = context.launch_context_id;
        setClonedValues(nextValues);
        setParams(nextValues);
        setJobName(loadedJobName);
        if (isMdContext) {
            setWizardMode('templates');
            setSelectedTemplateId('molecular_dynamics');
            setSelectedModelId(null);
            setSelectedModeId(null);
        } else {
            setSelectedModelId(String(scheduler.model_id));
            setSelectedModeId(typeof scheduler.mode === 'string' ? scheduler.mode : null);
        }
        setDedicatedTemplateVersion((version) => version + 1);
    }, [launchContextQuery.data, setSelectedTemplateId]);
    const [templateManagerContext, setTemplateManagerContext] = useState<{
        currentParams?: Record<string, UntypedApiValue>;
        currentModelId?: string;
        currentMode?: string;
        baseTemplateId?: string;
    }>({});

    const openTemplateManager = async (context: {
        currentParams?: Record<string, UntypedApiValue>;
        currentModelId?: string;
        currentMode?: string;
        baseTemplateId?: string;
    }) => {
        const deNovo = isDeNovoModel(context.currentModelId) || context.baseTemplateId === DE_NOVO_TEMPLATE;
        setDeNovoCaptureError('');
        try {
            const prepare = deNovo ? deNovoPreparation.current : null;
            if (prepare) await prepare();
            setTemplateManagerContext(deNovo ? { ...context, currentParams: deNovoAuthoringEnvelope(prepare ? deNovoDraftRef.current ?? context.currentParams ?? {} : context.currentParams ?? {}) } : context);
            setShowTemplateManager(true);
        } catch (cause) {
            setDeNovoCaptureError(cause instanceof Error ? cause.message : String(cause));
        }
    };

    // Dedicated templates should not retain stale clone params once user navigates away.
    const handleDedicatedTemplateBack = () => {
        const returnTo = sourceResultReturn(searchParams.get('return_to'));
        if (returnTo) { navigate(returnTo); return; }
        if (selectedTemplateId === 'antibody_denovo') setBinderInitialDraft(binderDraftRef.current);
        setSelectedTemplateId(null);
        setClonedValues(undefined);
    };

    const openMdStructurePrediction = (values: Record<string, unknown>) => {
        setWizardMode('templates');
        setClonedValues(values as Record<string, UntypedApiValue>);
        setSelectedTemplateId('structure_prediction');
        setDedicatedTemplateVersion((version) => version + 1);
    };

    const handleTemplateCardSelect = (templateId: string) => {
        const retainedDeNovo = templateId === DE_NOVO_TEMPLATE ? deNovoDraftRef.current : undefined;
        const projectTemplate = projectSetup.setup
            ? new URLSearchParams(projectSetup.setup.setup_destination.split('?')[1] ?? '').get('template')
            : null;
        const retainedProject = projectSetup.active && projectTemplate === templateId
            ? projectDraftValues.editor_state ?? projectDraftValues
            : undefined;
        setClonedValues(retainedProject ?? retainedDeNovo ?? getDedicatedTemplateInitialValues(templateId));
        if (isDedicatedLauncherTemplate(templateId)) {
            setDedicatedTemplateVersion((prev) => prev + 1);
        }
        if (retainedDeNovo) {
            pendingTemplateRoute.current = DE_NOVO_TEMPLATE;
            setSelectedTemplateIdInternal(DE_NOVO_TEMPLATE);
            navigateDeNovo(deNovoNavigation(retainedDeNovo), true);
            return;
        }
        if (templateId === 'antibody_denovo') {
            const retained = binderDraftRef.current;
            if (retained?.model_id === 'bindcraft2' && retained.mode && retained.mode !== 'campaign') {
                setClonedValues(retained); setSelectedTemplateIdInternal(templateId);
                pendingTemplateRoute.current = templateId;
                const next = new URLSearchParams(searchParams); next.delete('template'); next.delete('engine');
                next.set('model', 'bindcraft2'); next.set('mode', retained.mode);
                setSearchParams(next, { replace: true });
                return;
            }
            if (retained?.denovo_generator) {
                pendingTemplateRoute.current = templateId;
                setSelectedTemplateIdInternal(templateId);
                setEngineChooserOpen(false);
                setSearchParams(new URLSearchParams(binderEngineSearch(searchParams.toString(), retained.denovo_generator)), { replace: true });
                return;
            }
            setSelectedTemplateId(templateId);
            setEngineChooserOpen(!retained && !clonedValues && Object.keys(binderNativeDrafts.current).length === 0 && !projectSetup.active && !searchParams.has('engine'));
            return;
        }
        setSelectedTemplateId(templateId);
    };

    const [cloningJobId, setCloningJobId] = useState<string | null>(null);

    const applyClonedJobData = useCallback((rawData: UntypedApiValue) => {
        const data = { ...rawData };
        // A saved Local choice must clear any unrelated launcher target.
        if (data.execution_target_id) {
            sessionStorage.setItem(EXECUTION_TARGET_STORAGE_KEY, data.execution_target_id);
        } else {
            sessionStorage.removeItem(EXECUTION_TARGET_STORAGE_KEY);
        }
        window.dispatchEvent(new Event('bms:execution-target-change'));
        data.params = fampnnUserParams(data.params || {});
        if (['bindcraft2', 'boltzgen', 'ppiflow', 'antibody_denovo', 'template_antibody_denovo'].includes(data.model_id)) data.params.binder_round = data.binder_round ?? null;
        else if (data.binder_round) data.params.binder_round = data.binder_round;
        if (data.sequence_design) data.params.sequence_design = data.sequence_design;
        if (data.source_structure) data.params.source_structure = data.source_structure;
        delete data.params.remote_result_policy;
        console.log('Loading cloned job data:', data);

        // Set common fields
        if (data.name) setJobName(data.name);

        // Determine routing
        if (data.model_id === 'bindcraft2') {
            setWizardMode('templates');
            setSelectedTemplateId('antibody_denovo');
            setClonedValues({ ...data.params, name: data.name, job_name: data.name, model_id: data.model_id, denovo_generator: 'bindcraft2', mode: data.mode });
        }
        else if (data.model_id === 'antibody_denovo' || data.model_id === 'template_antibody_denovo' || data.mode === 'antibody_denovo' || isAntibodyPipelineMode(data.mode) || data.params?.antibody_pipeline_steps) {
            setWizardMode('templates');
            setSelectedTemplateId('antibody_denovo');
            setClonedValues({ ...data.params, name: data.name, ...(data.mode !== undefined ? { mode: data.mode } : {}) });
        }
        else if ((data.params?.mutagenesis_variants || data.params?.mutation_variant)
            && ['boltz2', 'esmfold2'].includes(data.model_id)) {
            setWizardMode('templates');
            setSelectedTemplateId('mutagenesis');
            // Expanded child Jobs retain only their own sequence and components, not the library.
            const variants = data.params.mutation_variant && data.params.sequence
                ? [{ ...data.params.mutation_variant, name: data.params.sequence_name || data.params.mutation_variant.name,
                    sequence: data.params.sequence, mutations: [], complex_components: data.params.complex_components }]
                : data.params.mutagenesis_variants;
            setClonedValues({ ...data.params, name: data.name, model_id: data.model_id,
                pred_method: data.model_id === 'esmfold2' ? 'esmfold2' : 'boltz',
                mutagenesis_variants: variants });
            setDedicatedTemplateVersion(version => version + 1);
        }
        // 3. Fold-CP reopens as a predictor inside Structure Prediction.
        else if (data.model_id === 'boltz_cp_experimental') {
            setWizardMode('templates');
            setSelectedTemplateId('structure_prediction');
            setClonedValues({
                ...data.params,
                name: data.name,
                pred_method: 'fold_cp',
                execution_target_id: data.execution_target_id ?? null,
            });
        }
        // 4. ESMFold2 compatibility IDs reopen the parent Structure Prediction workflow.
        else if (data.model_id === 'esmfold2') {
            setWizardMode('templates');
            setSelectedTemplateId('structure_prediction');
            setClonedValues({
                ...data.params,
                name: data.name,
                pred_method: 'esmfold2',
            });
        }

        else if (data.model_id === 'molecular_dynamics') {
            setWizardMode('templates');
            setSelectedTemplateId('molecular_dynamics');
            setClonedValues({
                ...data.params,
                name: data.name,
                job_name: data.name,
                source_job_id: data.source_job_id,
                execution_target_id: data.execution_target_id ?? null,
                execution_policy: data.execution_policy ?? { remote_result_policy: 'manual' },
            });
        }
        else if (data.model_id === 'boltzgen' && data.mode === 'nanobody_binder' && !data.params?.native_generation_authoring) {
            setWizardMode('templates');
            setSelectedTemplateId('antibody_denovo');
            setClonedValues({ ...data.params, name: data.name, denovo_generator: 'boltzgen' });
        }

        // 6. Canonical conformational-mapping jobs reopen the one published canonical launcher.
        else if (data.model_id === 'conformational_mapping') {
            sessionStorage.removeItem('bms.conformational-mapping.launcher.v1');
            setWizardMode('templates');
            setSelectedTemplateId('conformational_mapping');
            setClonedValues({
                ...(getDedicatedTemplateInitialValues('conformational_mapping') || {}),
                ...data.params,
                name: data.name || data.params?.name || 'Conformational mapping',
            });
            setJobName(data.name || 'Conformational mapping');
        }
        else if (isDeNovoModel(data.model_id) || isDeNovoModel(data.params?.template_model_id)) {
            const draft = deNovoSavedValues(data.model_id, data.mode, {
                ...data.params, pinned_gpu: data.pinned_gpu,
                ...(Object.hasOwn(data, 'sequence_design') ? { sequence_design: data.sequence_design } : {}),
                ...(!Object.hasOwn(data, 'sequence_design') && !Object.hasOwn(data.params, 'sequence_design') ? { sequence_design_omitted: true } : {}),
                ...(Object.hasOwn(data, 'native_sources') ? { native_sources: data.native_sources } : {}),
                ...(Object.hasOwn(data, 'source_structure') ? { source_structure: data.source_structure } : {}),
                ...(Object.hasOwn(data, 'execution_policy') ? { execution_policy: data.execution_policy } : {}),
                execution_target_id: data.execution_target_id ?? null,
                name: data.name, job_name: data.name,
            });
            setWizardMode('templates');
            pendingTemplateRoute.current = DE_NOVO_TEMPLATE;
            setSelectedTemplateIdInternal(DE_NOVO_TEMPLATE);
            setSelectedModelId(null); setSelectedModeId(null);
            if (data.execution_policy) setInitialReturnPolicy({ remote_result_policy: normalizeResultPolicy(data.execution_policy.remote_result_policy) });
            setClonedValues(draft);
            setDedicatedTemplateVersion(version => version + 1);
            navigateDeNovo(deNovoNavigation(draft), true);
        }
        else if (['boltz2', 'protenix'].includes(data.model_id) && (data.source_structure || ['predict', 'complex'].includes(data.mode))) {
            setWizardMode('templates'); setSelectedTemplateId('structure_prediction');
            setClonedValues({ ...data.params, name: data.name, pred_method: data.params.pred_method ?? (data.model_id === 'boltz2' ? 'boltz' : 'protenix') });
        }
        // 7. Manual Mode
        else {
            setWizardMode('manual');
            setSelectedTemplateId(null);
            setSelectedModelId(data.model_id);
            setSelectedModeId(data.mode);
            setClonedValues(data.params);
            setParams(data.params);
        }
    }, [navigateDeNovo, setSelectedTemplateId]);

    const handleCloneRecentJob = useCallback(async (job: Job) => {
        setCloningJobId(job.id);
        try {
            let detailedJob: Job = job;
            if (api && typeof api.get === 'function') {
                try {
                    const res = await api.get<Job>(`/api/jobs/${encodeURIComponent(job.id)}`);
                    if (res?.data) detailedJob = res.data;
                } catch {
                    // Fall back to summary job payload if detail hydration fails.
                }
            }
            const cloneData = {
                name: `${detailedJob.name}_clone`,
                model_id: detailedJob.model_id,
                mode: detailedJob.mode,
                source_job_id: detailedJob.id,
                source_structure: detailedJob.source_structure,
                execution_target_id: detailedJob.execution_target_id ?? null,
                execution_policy: detailedJob.execution_policy ?? { remote_result_policy: 'manual' },
                params: detailedJob.params || {},
                binder_round: detailedJob.binder_round,
                sequence_design: detailedJob.sequence_design,
                pinned_gpu: detailedJob.pinned_gpu ?? null,
            };
            if (cloneData.execution_policy) {
                setInitialReturnPolicy({ remote_result_policy: normalizeResultPolicy(cloneData.execution_policy.remote_result_policy) });
            }
            applyClonedJobData(cloneData);
        } finally {
            setCloningJobId(null);
        }
    }, [applyClonedJobData]);

    // Check for cloned job data on mount
    useEffect(() => {
        if (continuationSource) return;
        const stored = localStorage.getItem('clonedJobData');
        if (stored) {
            try {
                const data = JSON.parse(stored);
                applyClonedJobData(data);
                // Clear storage
                localStorage.removeItem('clonedJobData');
            } catch (e) {
                console.error("Failed to parse cloned job data", e);
            }
        }
    }, [applyClonedJobData, continuationSource]);

    useEffect(() => {
        setExplicitRunFrustratometer(
            typeof params.run_frustratometer === 'boolean' ? params.run_frustratometer : undefined,
        );
        setFrustratometerSettings(hydrateFrustratometerSettings(params.frustratometer_settings));
    }, [params.run_frustratometer, params.frustratometer_settings]);

    const { data: modelsData } = useQuery({
        queryKey: ['models', 'compact'],
        queryFn: ({ signal }) => fetchModels(undefined, signal, true),
    });

    const { data: templatesData } = useQuery({
        queryKey: ['templates'],
        queryFn: () => fetchTemplates(),
    });

    // Dedicated launcher templates that use specialized components instead of API-driven config
    const dedicatedTemplateByModelId: Record<string, string> = {
        template_antibody_denovo: 'antibody_denovo',
        bindcraft2: 'antibody_denovo',

        protein_modification_experimental: 'protein_modification_experimental',
        protein_local_redesign: 'protein_modification_experimental',
        protein_cad_experimental: 'protein_modification_experimental',
        boltz_cp_experimental: 'structure_prediction',
        conformational_mapping: 'conformational_mapping',
        esmfold2: 'structure_prediction',
    };
    const visibleApiTemplates = useMemo(() => visibleLauncherTemplates(
        templatesData?.data ?? [], Boolean((window as UntypedApiValue).__DEBUG_MODE__)
    ), [templatesData]);
    const workflowTemplateCards = useMemo(() => {
        const preferredOrder = [
            'structure_prediction',
            'antibody_denovo',
            'protein_modification_experimental',
            'conformational_mapping',
            'molecular_dynamics',
            'mutagenesis',
        ];
        const combined = [...visibleApiTemplates.filter((t: UntypedApiValue) => !t.experimental), ...launcherWorkflowTemplates];
        return combined.sort((left: UntypedApiValue, right: UntypedApiValue) => {
            const leftIdx = preferredOrder.indexOf(left.id);
            const rightIdx = preferredOrder.indexOf(right.id);
            return (leftIdx === -1 ? 999 : leftIdx) - (rightIdx === -1 ? 999 : rightIdx);
        });
    }, [launcherWorkflowTemplates, visibleApiTemplates]);
    const experimentalTemplateCards = useMemo(
        () => [...visibleApiTemplates.filter((t: UntypedApiValue) => t.experimental), ...launcherExperimentalTemplates],
        [launcherExperimentalTemplates, visibleApiTemplates]
    );

    useEffect(() => {
        // Router transitions can lag local state by a render. Do not reopen the
        // previous template while an explicit native-model handoff clears its URL.
        if (pendingTemplateRoute.current !== undefined) {
            if (routeTemplateId !== pendingTemplateRoute.current) return;
            pendingTemplateRoute.current = undefined;
        }
        if (!routeTemplateId || routeTemplateId === selectedTemplateId) return;
        setEngineChooserOpen(false);
        if (routeTemplateId === 'boltz_cp_experimental') {
            setSelectedTemplateIdInternal('structure_prediction');
            setClonedValues((previous: UntypedApiValue) => ({ ...(previous || {}), pred_method: 'fold_cp' }));
            setWizardMode('templates');
            return;
        }
        const apiTemplate = visibleApiTemplates.find((template: UntypedApiValue) => template.id === routeTemplateId);
        if (!isDedicatedLauncherTemplate(routeTemplateId) && !apiTemplate) return;
        setSelectedTemplateIdInternal(routeTemplateId);
        setWizardMode(apiTemplate?.experimental ? 'experimental' : 'templates');
    }, [routeTemplateId, selectedTemplateId, visibleApiTemplates]);

    const routeUserTemplate = (template: UntypedApiValue) => {
        if (isDeNovoModel(template.model_id) || isDeNovoModel(template.base_template_id)) template = { ...template, params: deNovoEditorState(template.params ?? {}) };
        const loadedJobName = Object.hasOwn(template.params ?? {}, 'job_name') ? String(template.params.job_name ?? '')
            : Object.hasOwn(template.params ?? {}, 'name') ? String(template.params.name ?? '') : String(template.name ?? '');
        // Explicit Load replaces the whole authoring envelope. Cross-engine drafts
        // are navigation history, never an override of an explicitly loaded file.
        setBinderInitialDraft(undefined);
        binderDraftRef.current = template.params?.binder_workflow_draft;
        binderNativeDrafts.current = { ...template.params?.binder_native_drafts };
        if (Object.hasOwn(template.params ?? {}, 'execution_target_id')) {
            if (template.params.execution_target_id) sessionStorage.setItem(EXECUTION_TARGET_STORAGE_KEY, template.params.execution_target_id);
            else sessionStorage.removeItem(EXECUTION_TARGET_STORAGE_KEY);
            window.dispatchEvent(new Event('bms:execution-target-change'));
        }
        if (template.model_id === 'bindcraft2' && template.mode && template.mode !== 'campaign') {
            setWizardMode('templates'); setSelectedTemplateId('antibody_denovo');
            setClonedValues({ ...template.params, model_id: 'bindcraft2', mode: template.mode });
            setDedicatedTemplateVersion(version => version + 1);
            return;
        }
        if (isDeNovoModel(template.model_id) || isDeNovoModel(template.base_template_id)) {
            if (template.params?.execution_policy) setInitialReturnPolicy({ remote_result_policy: normalizeResultPolicy(template.params.execution_policy.remote_result_policy) });
            const draft = deNovoSavedValues(template.model_id ?? template.base_template_id, template.mode, {
                ...template.params,
                job_name: loadedJobName,
            });
            setWizardMode('templates');
            pendingTemplateRoute.current = DE_NOVO_TEMPLATE;
            setSelectedTemplateIdInternal(DE_NOVO_TEMPLATE);
            setSelectedModelId(null); setSelectedModeId(null);
            setClonedValues(draft);
            setDedicatedTemplateVersion(version => version + 1);
            navigateDeNovo(deNovoNavigation(draft), true);
            return;
        }
        // Historical generic BoltzGen templates can carry the old antibody card
        // identity. The explicit native model/mode remains the scientific owner.
        if (template.model_id === 'boltzgen' && template.mode && template.mode !== 'nanobody_binder') {
            setWizardMode('manual');
            setSelectedTemplateId(null);
            setSelectedModelId(template.model_id);
            setSelectedModeId(template.mode);
            setClonedValues(template.params || {});
            setParams(template.params || {});
            setJobName(loadedJobName);
            return;
        }
        const rawApiTemplateId = typeof template.base_template_id === 'string' ? template.base_template_id : null;
        const apiTemplateId = rawApiTemplateId === 'boltz_cp_experimental'
            ? 'structure_prediction'
            : rawApiTemplateId;
        const matchedApiTemplate = apiTemplateId
            ? visibleApiTemplates.find((candidate: UntypedApiValue) => candidate.id === apiTemplateId)
            : null;
        if (matchedApiTemplate) {
            if (apiTemplateId === 'conformational_mapping') {
                sessionStorage.removeItem('bms.conformational-mapping.launcher.v1');
            }
            setWizardMode(matchedApiTemplate.experimental ? 'experimental' : 'templates');
            setSelectedTemplateId(apiTemplateId);
            setClonedValues({
                ...(matchedApiTemplate.preset_params || {}),
                ...(template.params || {}),
                job_name: loadedJobName,
                name: loadedJobName,
            });
            setParams({ ...(matchedApiTemplate.preset_params || {}), ...(template.params || {}) });
            setJobName(loadedJobName);
            setSelectedModelId(null);
            setSelectedModeId(null);
            return;
        }

        const dedicatedTemplateId =
            (isDedicatedLauncherTemplate(apiTemplateId) && apiTemplateId) ||
            (template.model_id === 'boltzgen' && template.mode === 'nanobody_binder' && !template.params?.native_generation_authoring ? 'antibody_denovo' : template.model_id ? dedicatedTemplateByModelId[template.model_id] : null);

        if (dedicatedTemplateId) {
            const templateModelId = template.model_id || template.params?.template_model_id;
            const isLegacyEsmfold2 = templateModelId === 'esmfold2';
            const isLegacyFoldCp = templateModelId === 'boltz_cp_experimental' || rawApiTemplateId === 'boltz_cp_experimental';
            const isLegacyBoltzGen = templateModelId === 'boltzgen';
            if (dedicatedTemplateId === 'conformational_mapping') {
                sessionStorage.removeItem('bms.conformational-mapping.launcher.v1');
            }
            setWizardMode('templates');
            setSelectedTemplateId(dedicatedTemplateId);
            setDedicatedTemplateVersion((prev) => prev + 1);
            setClonedValues({
                ...template.params,
                name: loadedJobName,
                job_name: loadedJobName,
                template_model_id: isLegacyEsmfold2 || isLegacyFoldCp || isLegacyBoltzGen ? undefined : templateModelId,
                modification_mode: templateModelId === 'protein_local_redesign'
                    ? 'redesign_structure'
                    : template.params?.modification_mode,
                ...(isLegacyEsmfold2 ? { pred_method: 'esmfold2' } : {}),
                ...(isLegacyFoldCp ? { pred_method: 'fold_cp' } : {}),
                ...(isLegacyBoltzGen ? { denovo_generator: 'boltzgen' } : {}),
                ...(templateModelId === 'bindcraft2' ? { denovo_generator: 'bindcraft2', model_id: 'bindcraft2', mode: template.mode ?? template.params?.mode ?? 'campaign' } : {}),
                structure_launch_variant: template.params?.structure_launch_variant,
            });
            setJobName(loadedJobName);
            setSelectedModelId(null);
            setSelectedModeId(null);
            setParams({});
            return;
        }

        setWizardMode('manual');
        setSelectedTemplateId(null);
        setClonedValues(fampnnUserParams(template.params || {}));
        setParams(fampnnUserParams(template.params || {}));
        if (template.model_id) setSelectedModelId(template.model_id);
        if (template.mode) setSelectedModeId(template.mode);
        setJobName(loadedJobName);
    };

    const { data: selectedTemplateData } = useQuery({
        queryKey: ['template', selectedTemplateId],
        queryFn: () => selectedTemplateId ? fetchTemplateById(selectedTemplateId) : null,
        // Skip fetch for hardcoded templates - they don't exist in the API
        enabled: !!selectedTemplateId && !isDedicatedLauncherTemplate(selectedTemplateId),
    });
    const templateDetail = selectedTemplateData?.data?.data ?? selectedTemplateData?.data;



    const submitBinderRequest = async (jobData: Partial<Job>, draft = projectDraftValues) => {
        if (!projectSetup.active) return submitNativeBinderRequest({ ...jobData, ...(launchContextId ? { launch_context_id: launchContextId } : {}) });
        setProjectActionError(null);
        setProjectActionBusy(true);
        try {
            // Save the real editor request separately from source/UI provenance.
            const prepared = await projectSetup.startRun(JSON.parse(JSON.stringify({ ...draft, binder_native_drafts: binderNativeDrafts.current, native_job_request: jobData })) as JsonObject, { stayInEditor: true });
            const contextId = prepared.launch_context_id;
            if (!contextId) throw new Error('The native Project workflow did not return a launch context.');
            const context = await getLaunchContext(contextId);
            const request = context.pinned_scheduler as Partial<Job> | undefined;
            // Submit the server-normalized request, not recomputed form defaults.
            const response = await submitNativeBinderRequest({ ...(request ?? jobData), launch_context_id: contextId });
            const binding = await api.post<{ return_uri: string }>(`/api/launch-contexts/${encodeURIComponent(contextId)}/bind`, { job_id: response.data.id });
            return { ...response, data: { ...response.data, return_uri: binding.data.return_uri } };
        } catch (error) {
            setProjectActionError(error instanceof Error ? error.message : String(error));
            throw error;
        } finally { setProjectActionBusy(false); }
    };
    const submitMutation = useMutation({
        mutationFn: (jobData: Partial<Job>) => ['ppiflow', 'boltzgen', 'bindcraft2'].includes(jobData.model_id ?? '')
            ? submitBinderRequest(jobData) : submitJob(jobData),
        onSuccess: (response) => {
            queryClient.invalidateQueries({ queryKey: ['jobs'] });
            const returnUri = response.data?.return_uri;
            if (typeof returnUri === 'string' && returnUri.startsWith('/projects/') && !returnUri.startsWith('//')) {
                navigate(returnUri);
            } else {
                navigate('/');
            }
        },
        onError: (error: UntypedApiValue) => {
            console.error('Job submission failed:', error);
            const detail = error.response?.data?.detail;
            const message = typeof detail === 'object'
                ? JSON.stringify(detail, null, 2)
                : (detail || error.message || error);
            window.alert('Job Submission Failed:\n' + message);
        }
    });

    const models = (modelsData?.data ?? []).filter((model: UntypedApiValue) => !['protein_modification_experimental', 'protein_cad_experimental', 'protein_local_redesign', 'boltz_cp_experimental', 'conformational_mapping', 'esmfold2'].includes(model.id));
    const isNativeBinderGeneration = wizardMode === 'manual' && ['ppiflow', 'boltzgen'].includes(selectedModelId ?? '') && !!selectedModeId;
    const hasProteinBinderRound = isNativeBinderGeneration
        && ['protein_binder', 'peptide_binder', 'antibody_binder', 'nanobody_binder'].includes(selectedModeId ?? '');
    const hasNativeGenerationInventory = isNativeBinderGeneration
        && (selectedModelId === 'boltzgen' || ['protein_binder', 'peptide_binder', 'antibody_binder', 'nanobody_binder'].includes(selectedModeId ?? ''));
    // Choices are metadata only; resolve complete settings for the selected
    // model, including explicit experimental deep links omitted from the list.
    const selectedNativeModelQuery = useQuery({
        queryKey: ['model', selectedModelId],
        queryFn: ({ signal }) => fetchModelById(selectedModelId!, signal),
        enabled: wizardMode === 'manual' && !!selectedModelId,
    });
    const selectedModel = selectedNativeModelQuery.data?.data;
    const selectedMode = selectedModel?.modes.find((m: UntypedApiValue) => m.id === selectedModeId);
    const nativeGenerationQuery = useQuery({
        queryKey: ['native-generation-settings', selectedModelId, selectedModeId],
        queryFn: () => fetchNativeGenerationInventory(selectedModelId as NativeBinderModel, selectedModeId!),
        enabled: hasNativeGenerationInventory && !!selectedMode,
    });
    const nativeGenerationInventory = isNativeBinderGeneration ? nativeGenerationQuery.data : undefined;
    const resolvedFrustratometerWorkflowId = useMemo(() => {
        if (wizardMode === 'manual') {
            return resolveFrustratometerWorkflowId(selectedModelId, selectedModeId);
        }
        if (!selectedTemplateId || isDedicatedLauncherTemplate(selectedTemplateId) || !templateDetail) {
            return null;
        }

        const launchParams = { ...templateDetail.preset_params, ...params };
        let modelId = launchParams.template_model_id;
        let modeId = launchParams.template_mode_id;
        if (
            !(modelId && modeId)
            && launchParams.diffusion_method === 'boltzgen'
            && ligands.some((ligand) => ligand.type === 'dna' || ligand.type === 'rna')
        ) {
            modelId = 'boltz2';
            modeId = 'complex';
        }
        return resolveFrustratometerWorkflowId(modelId, modeId);
    }, [wizardMode, selectedModelId, selectedModeId, selectedTemplateId, templateDetail, params, ligands]);
    // Dedicated forms own their integration defaults. Only the generic stage
    // below consumes this parent's copy.
    const frustratometerIntegrationQuery = useModelIntegrationConfig('pytorch_frustratometer', undefined, !!resolvedFrustratometerWorkflowId);
    const configuredFrustratometerWorkflow = resolvedFrustratometerWorkflowId
        ? frustratometerIntegrationQuery.data?.workflows?.[resolvedFrustratometerWorkflowId]
        : undefined;
    const frustratometerConfigurationReady = !resolvedFrustratometerWorkflowId || (
        !frustratometerIntegrationQuery.isFetching
        && !frustratometerIntegrationQuery.isError
        && configuredFrustratometerWorkflow !== undefined
    );
    const runFrustratometer = explicitRunFrustratometer
        ?? configuredFrustratometerWorkflow?.default_enabled
        ?? false;

    const initializedModelParams = useRef<{ id: string | null; clone: typeof clonedValues } | null>(null);
    const initializedTemplateParams = useRef<{ id: string | null; clone: typeof clonedValues } | null>(null);
    // Refreshes may fill missing defaults, never replace saved/operator values.
    useEffect(() => {
        if (wizardMode === 'manual' && selectedModel) {
            initializedTemplateParams.current = null;
            const defaults: Record<string, UntypedApiValue> = {};
            const definitions = hasNativeGenerationInventory ? nativeGenerationInventory?.parameters || [] : selectedModel.params || [];
            const prior = initializedModelParams.current;
            const sameDraft = prior?.id === selectedModelId && prior?.clone === clonedValues;
            setParams(previous => {
                const saved = sameDraft ? previous : (continuationDestination === 'sequence' || clonedValues?.sequence_continuation)
                    ? { ...clonedValues, ...previous } : clonedValues || {};
                definitions.forEach((p: UntypedApiValue) => {
                    if (p.default !== undefined && !(p.aliases || []).some((alias: string) => Object.hasOwn(saved, alias))) defaults[p.name] = p.default;
                });
                const handoff = saved.binder_source_handoff as BC2ShellSourceHandoff | undefined;
                if (selectedModelId === 'boltzgen' && handoff?.framework) {
                    const field = definitions.find((p: UntypedApiValue) => nativeBinderField(p.name) === 'scaffold_path');
                    if (field && !Object.hasOwn(saved, field.name) && !(field.aliases || []).some((alias: string) => Object.hasOwn(saved, alias))) {
                        defaults[field.name] = handoff.framework.path;
                        const reference = handoff.bc2?.references.scaffold;
                        if (reference?.path === handoff.framework.path) defaults[`${field.name}_source_reference`] = { ...reference.source, path: reference.path };
                    }
                }
                return { ...defaults, ...saved };
            });
            initializedModelParams.current = { id: selectedModelId, clone: clonedValues };
        }
    }, [wizardMode, selectedModel, selectedModelId, clonedValues, nativeGenerationInventory, isNativeBinderGeneration]);

    // Initialize params when template changes (template mode)
    useEffect(() => {
        if (wizardMode !== 'manual' && templateDetail?.user_params) {
            initializedModelParams.current = null;
            const defaults: Record<string, UntypedApiValue> = {};
            templateDetail.user_params.forEach((p: UntypedApiValue) => {
                if (p.default !== undefined) defaults[p.name] = p.default;
            });
            const nextParams = { ...defaults, ...(clonedValues || {}) };
            const prior = initializedTemplateParams.current;
            const sameDraft = prior?.id === selectedTemplateId && prior?.clone === clonedValues;
            setParams(previous => sameDraft ? { ...defaults, ...previous } : nextParams);
            initializedTemplateParams.current = { id: selectedTemplateId, clone: clonedValues };
            const defaultTemplateName = nextParams.job_name || nextParams.name || nextParams.sequence_name || templateDetail.name || selectedTemplateId || '';
            if (defaultTemplateName && !sameDraft) {
                setJobName(prev => (clonedValues?.name || clonedValues?.job_name) ? String(defaultTemplateName) : (prev.trim() ? prev : String(defaultTemplateName)));
            }
        }
    }, [wizardMode, templateDetail, selectedTemplateId, clonedValues]);

    useEffect(() => {
        if (!selectedTemplateId || isDedicatedLauncherTemplate(selectedTemplateId)) {
            return;
        }
        const matchedTemplate = visibleApiTemplates.find((template: UntypedApiValue) => template.id === selectedTemplateId);
        if (matchedTemplate) {
            setWizardMode(matchedTemplate.experimental ? 'experimental' : 'templates');
        }
    }, [selectedTemplateId, visibleApiTemplates]);

    useEffect(() => {
        if (projectSetup.active && wizardMode === 'manual'
            && ((selectedModelId === 'caliby_experimental' && ['ensemble_design', 'sidechain_pack'].includes(selectedModeId || ''))
                || (selectedModelId === 'ligandmpnn' && ['ligand_aware', 'ntp_aware', 'metal_aware', 'dna_aware'].includes(selectedModeId || ''))
                || selectedModelId === 'protonpottsmpnn')
            && clonedValues && initializedModelParams.current?.clone === clonedValues) {
            setProjectDraftValues({ ...params, job_name: jobName, model_id: selectedModelId, mode: selectedModeId });
        }
        if (projectSetup.active && wizardMode === 'manual' && selectedModelId && ['boltzgen', 'ppiflow'].includes(selectedModelId)) {
            setProjectDraftValues({ ...nativeBinderDraft(params, jobName), model_id: selectedModelId, mode: selectedModeId, native_generation_authoring: true, binder_workflow_draft: binderDraftRef.current, binder_native_drafts: { ...binderNativeDrafts.current, [`${selectedModelId}:${selectedModeId}`]: nativeBinderDraft(params, jobName) } });
        }
    }, [projectSetup.active, wizardMode, selectedModelId, selectedModeId, params, jobName]);

    useEffect(() => {
        if (projectSetup.active) return;
        const persist = () => {
            if (isNativeBinderGeneration && initializedModelParams.current?.clone === clonedValues) {
                writeBinderAuthoringSession(sessionStorage, binderAuthoringKey(location.search), { ...nativeBinderDraft(params, jobName), binder_workflow_draft: binderDraftRef.current, binder_native_drafts: binderNativeDrafts.current });
            } else if (selectedTemplateId === 'antibody_denovo' && binderDraftRef.current) {
                writeBinderAuthoringSession(sessionStorage, binderAuthoringKey(location.search), { ...binderDraftRef.current, binder_native_drafts: binderNativeDrafts.current });
            }
        };
        persist();
        window.addEventListener('bms:execution-target-change', persist);
        return () => window.removeEventListener('bms:execution-target-change', persist);
    }, [projectSetup.active, isNativeBinderGeneration, selectedTemplateId, params, jobName, clonedValues, location.search]);

    const isSequenceContinuation = continuationDestination === 'sequence' || Boolean(params.sequence_continuation);
    const [sequencePreparationError, setSequencePreparationError] = useState<string | null>(null);
    // Convert only for the active PDB consumer. Cleanup prevents a late response
    // from replacing a different source, model, cleared input or reopened draft.
    useEffect(() => {
        setSequencePreparationError(null);
        const native = params._source_native_prepared;
        if (!isSequenceContinuation || !native || selectedModelId === 'caliby_experimental' || params.input_pdb || params.target_pdb) return;
        let current = true;
        const preparation = native.format === 'pdb' ? Promise.resolve(native)
            : materializeExactStructure({ path: native.path, expected_sha256: native.sha256, output_format: 'pdb', ...(native.model_number == null ? {} : { model_number: native.model_number }) });
        preparation.then(prepared => {
            if (current) setParams(previous => ({ ...previous, input_pdb: prepared.path, ...(selectedModelId === 'ligandmpnn' || selectedModelId === 'protonpottsmpnn' ? { target_pdb: prepared.path } : {}), _source_prepared: prepared }));
        }).catch(error => { if (current) setSequencePreparationError(String(error)); });
        return () => { current = false; };
    }, [isSequenceContinuation, selectedModelId, selectedModeId, params._source_native_prepared, params.input_pdb, params.target_pdb, clonedValues]);

    const sequenceDraft = () => {
        const { binder_native_drafts: _inactive, ...active } = params;
        return { ...active, sequence_continuation: true, job_name: jobName, model_id: selectedModelId, mode: selectedModeId,
            binder_native_drafts: { ...binderNativeDrafts.current, [`${selectedModelId}:${selectedModeId}`]: active } };
    };
    const switchSequenceModel = (model: string, mode: string) => {
        const { binder_native_drafts: _inactive, ...active } = params;
        binderNativeDrafts.current[`${selectedModelId}:${selectedModeId}`] = active;
        const next = binderNativeDrafts.current[`${model}:${mode}`] || {
            sequence_continuation: true, source_structure: params.source_structure,
            _source_prepared: params._source_prepared, _source_native_prepared: params._source_native_prepared,
            _continuation_chains: params._continuation_chains,
            ...(params._source_native_prepared ? continuationRoleDefaults(params._source_native_prepared, 'sequence') : {}),
            ...(params._source_prepared ? nativeSequenceInput(model, params._source_prepared, params._source_native_prepared, mode) : {}),
        };
        setClonedValues(next); setParams(next); setSelectedModelId(model); setSelectedModeId(mode);
    };

    // Handle param change
    const updateParam = (key: string, value: UntypedApiValue) => {
        appliedContinuation.current = continuationKey;
        // Replacing the consumed source retires the old ancestry, not sequence edits.
        setParams(prev => {
            const next = { ...prev, [key]: value };
            const ensemblePaths = (ensembles: UntypedApiValue) => (ensembles || []).flatMap((ensemble: UntypedApiValue) => (ensemble?.states || []).map((state: UntypedApiValue) => state?.path));
            const structurePaths = (structures: UntypedApiValue) => (structures || []).map((state: UntypedApiValue) => state?.path);
            const replaced = key === 'input_pdb' ? value !== prev.input_pdb
                : key === 'target_pdb' ? value !== prev.target_pdb
                : key === 'ensembles' ? JSON.stringify(ensemblePaths(value)) !== JSON.stringify(ensemblePaths(prev.ensembles))
                : key === 'structures' && JSON.stringify(structurePaths(value)) !== JSON.stringify(structurePaths(prev.structures));
            if (replaced) {
                const paths = (key === 'input_pdb' || key === 'target_pdb') ? [value]
                    : key === 'ensembles' ? ensemblePaths(value)
                    : structurePaths(value);
                next.source_structure = paths.length === 1 && paths[0] ? { path: paths[0], output_format: 'native' } : undefined;
                next._source_prepared = undefined; next._source_native_prepared = undefined; next._continuation_chains = undefined;
                if (key === 'target_pdb' && 'input_pdb' in next) delete next.input_pdb;
                if (key === 'input_pdb' && 'target_pdb' in next) delete next.target_pdb;
                // Inactive science settings survive; ancestry to a replaced source does not.
                for (const draft of Object.values(binderNativeDrafts.current)) {
                    delete draft.source_structure; delete draft._source_prepared; delete draft._source_native_prepared; delete draft._continuation_chains;
                    delete draft.input_pdb; delete draft.target_pdb; delete draft.ensembles; delete draft.structures;
                }
            }
            if (selectedModelId && selectedModeId) binderNativeDrafts.current[`${selectedModelId}:${selectedModeId}`] = nativeBinderDraft(next, jobName);
            return next;
        });
    };

    const getTemplateIconLabel = (template: UntypedApiValue) => {
        if (template.id === 'boltz_cp_experimental') return 'CP';
        if (template.id === 'conformational_mapping') return 'CM';
        if (template.id === 'molecular_dynamics') return 'MD';

        return template.icon === 'target' ? 'TG'
            : template.icon === 'flask' ? 'RF'
                : template.icon === 'dna' ? 'MU'
                    : template.icon === 'microscope' ? 'SP'
                        : template.icon === 'pill' ? 'BG'
                            : template.icon === 'binder' ? 'BC'
                                : template.icon === 'cube' ? 'PL'
                                    : 'OL';
    };

    const renderTemplateCard = (template: UntypedApiValue) => {
        const isSelected = selectedTemplateId === template.id;
        const docTopics = getTemplateDocumentationTopics(template);
        const docLinks = getModelDocumentationLinks(docTopics);
        const accentColor = template.id === 'molecular_dynamics' ? '#38BDF8' : (template.color || '#83A7FF');
        return (
            <div
                key={template.id}
                onClick={() => handleTemplateCardSelect(template.id)}
                className={`group flex min-h-[215px] min-w-0 cursor-pointer flex-col rounded-xl border border-t-2 p-4 transition-all ${
                    template.experimental
                        ? isSelected
                            ? 'border-orange-400/60 bg-orange-500/10 shadow-xl'
                            : 'border-orange-500/25 bg-orange-500/5 hover:border-orange-400/50 hover:shadow-lg'
                        : isSelected
                            ? 'border-[var(--accent-primary)] shadow-xl'
                            : 'border-[var(--border-primary)] hover:-translate-y-0.5 hover:border-[var(--border-secondary)] hover:bg-[var(--card-hover)] hover:shadow-lg'
                } bg-[var(--card-bg)] text-[var(--text-primary)]`}
                style={{
                    borderTopColor: accentColor,
                    boxShadow: isSelected
                        ? template.experimental
                            ? '0 10px 34px rgba(251, 146, 60, 0.18)'
                            : '0 8px 30px color-mix(in srgb, var(--accent-primary) 35%, transparent)'
                        : 'var(--shadow-card)',
                }}
            >
                <div className="mb-2.5 flex items-start justify-between gap-2.5">
                    <div className="flex min-w-0 items-center gap-2.5">
                        <div
                            className="flex h-9 w-9 shrink-0 items-center justify-center rounded-lg border text-xs font-extrabold tracking-wide"
                            style={{ backgroundColor: `${accentColor}20`, color: accentColor, borderColor: `${accentColor}40` }}
                        >
                            {getTemplateIconLabel(template)}
                        </div>
                        <h3 className="text-[15.5px] font-bold leading-snug text-[var(--text-primary)]">
                            {template.name}
                        </h3>
                    </div>
                    <div className="flex shrink-0 items-center gap-1.5">
                        {template.experimental && (
                            <span className="whitespace-nowrap rounded-full border border-orange-400/25 bg-orange-500/10 px-2 py-0.5 text-[10px] font-semibold uppercase tracking-[0.14em] text-orange-300">
                                Experimental Alpha
                            </span>
                        )}
                        {docLinks.length > 0 && (
                            <div className="group/docs relative inline-block" onClick={(event) => event.stopPropagation()}>
                                <span
                                    className="inline-flex whitespace-nowrap rounded-md border border-[var(--border-primary)] bg-[var(--bg-primary)]/70 px-2 py-0.5 text-[10px] font-bold uppercase tracking-[0.06em] text-[var(--text-secondary)] transition-colors group-hover/docs:border-blue-400/60 group-hover/docs:text-blue-200"
                                    aria-haspopup="true"
                                >
                                    Docs ({docLinks.length})
                                </span>
                                <div
                                    data-bms-workflow-doc-hover="true"
                                    className="pointer-events-none absolute right-0 top-full z-30 mt-1 hidden min-w-56 max-w-[min(28rem,80vw)] flex-wrap gap-1 rounded-lg border border-slate-700/80 bg-slate-950/95 p-2 shadow-2xl group-hover/docs:flex group-hover/docs:pointer-events-auto"
                                >
                                    {docLinks.map((link) => (
                                        <a
                                            key={link.href}
                                            href={link.href}
                                            target="_blank"
                                            rel="noreferrer"
                                            onClick={(event) => event.stopPropagation()}
                                            className="inline-flex rounded-md border border-slate-600 bg-slate-900 px-2 py-1 text-[10px] font-medium text-slate-200 transition-colors hover:border-blue-400/60 hover:text-blue-200"
                                        >
                                            {link.label}
                                        </a>
                                    ))}
                                </div>
                            </div>
                        )}
                    </div>
                </div>
                <p className="mb-3.5 text-xs leading-relaxed text-[var(--text-secondary)]">
                    {getCompactTemplateDescription(template)}
                </p>
                <div className="mt-auto flex flex-col gap-2.5 border-t border-[var(--border-primary)]/60 pt-2.5">
                    <div className="flex flex-wrap items-center gap-1 text-[11px]">
                        {template.stages.map((stage: UntypedApiValue, idx: number) => (
                            <div key={idx} className="flex items-center gap-1">
                                <span
                                    className="rounded border px-1.5 py-0.5 font-semibold leading-tight"
                                    style={{ backgroundColor: `${accentColor}1a`, color: accentColor, borderColor: `${accentColor}33` }}
                                >
                                    {stage.tool}
                                </span>
                                {idx < template.stages.length - 1 && (
                                    <span className="text-[var(--text-muted)]">→</span>
                                )}
                            </div>
                        ))}
                    </div>
                    <div className="flex justify-end">
                        <span className="text-xs font-semibold text-[var(--accent-primary)] transition-colors group-hover:text-[var(--link-hover)]">
                            Configure workflow &rarr;
                        </span>
                    </div>
                </div>
            </div>
        );
    };

    const isCalibyNative = selectedModelId === 'caliby_experimental' && ['ensemble_design', 'sidechain_pack'].includes(selectedModeId || '');
    const isLigandNative = selectedModelId === 'ligandmpnn' && ['ligand_aware', 'ntp_aware', 'metal_aware', 'dna_aware'].includes(selectedModeId || '');
    const renderSequenceScalar = (param: UntypedApiValue) => <ParamField key={param.name} param={param} params={params} updateParam={updateParam} setShowFileBrowser={setShowFileBrowser} setActiveSequenceField={setActiveSequenceField} setShowSequenceManager={setShowSequenceManager} setSequenceToSave={setSequenceToSave} ligandPresets={ligandPresets} />;

    // Filter params for current mode
    const visibleParams = useMemo(() => nativeGenerationInventory?.parameters ?? (selectedModel?.params || []).filter((p: UntypedApiValue) => {
        if (!selectedMode) return false;
        if (selectedMode.params && selectedMode.params.length > 0) {
            return selectedMode.params.includes(p.name);
        }
        return !p.hidden;
    }) ?? [], [selectedMode, selectedModel?.params, nativeGenerationInventory]);

    // Group visible params by ui_group
    const groupedParams = useMemo(() => {
        const groups: Record<string, UntypedApiValue[]> = {};
        visibleParams.forEach((p: UntypedApiValue) => {
            const group = p.ui_group || 'General';
            if (!groups[group]) groups[group] = [];
            groups[group].push(p);
        });
        // Sort params within each group by ui_order
        Object.values(groups).forEach(grp => {
            grp.sort((a, b) => (a.ui_order ?? 99) - (b.ui_order ?? 99));
        });
        return groups;
    }, [visibleParams]);

    // Check if ready to submit - works for both template mode and manual mode
    const isTemplateMode = wizardMode === 'templates' || wizardMode === 'experimental';
    const templateLaunchName = String(jobName || params.job_name || params.sequence_name || templateDetail?.name || selectedTemplateId || '').trim();

    const visibleTemplateParams = useMemo(() => {
        if (!templateDetail?.user_params) return [];
        return templateDetail.user_params.filter((param: UntypedApiValue) => {
            if (!param.condition) return true;
            const controllingParam = templateDetail.user_params.find((p: UntypedApiValue) => p.name === param.condition.param);
            const controllingValue = params[param.condition.param] !== undefined
                ? params[param.condition.param]
                : controllingParam?.default;
            return param.condition.values.includes(controllingValue);
        });
    }, [templateDetail, params]);

    // Only ParamField's ligand preset selector consumes this inventory.
    const ligandPresetFields = isTemplateMode && !isDedicatedLauncherTemplate(selectedTemplateId)
        ? visibleTemplateParams : wizardMode === 'manual' && !isNativeBinderGeneration && !isLigandNative && !isCalibyNative ? visibleParams : [];
    const { data: ligandPresetsData } = useQuery({
        queryKey: ['presets', 'ligand'],
        queryFn: () => fetchInputPresets('ligand'),
        enabled: ligandPresetFields.some((field: UntypedApiValue) => field.preset_type === 'ligand'),
    });
    const ligandPresets = ligandPresetsData?.data ?? [];

    const groupedTemplateParams = useMemo(() => {
        const groups: Record<string, UntypedApiValue[]> = {};
        visibleTemplateParams.forEach((p: UntypedApiValue) => {
            const group = p.ui_group || 'General';
            if (!groups[group]) groups[group] = [];
            groups[group].push(p);
        });
        Object.values(groups).forEach(grp => {
            grp.sort((a, b) => (a.ui_order ?? 99) - (b.ui_order ?? 99));
        });
        return groups;
    }, [visibleTemplateParams]);

    const templateManagerParams = useMemo(() => {
        const baseParams = isTemplateMode && templateDetail
            ? {
                ...(templateDetail.preset_params || {}),
                ...params,
                job_name: templateLaunchName,
            }
            : params;
        return configuredFrustratometerWorkflow
            ? mergeFrustratometerLaunchParams(fampnnUserParams(baseParams), runFrustratometer, frustratometerSettings)
            : fampnnUserParams(baseParams);
    }, [
        isTemplateMode,
        params,
        templateDetail,
        templateLaunchName,
        configuredFrustratometerWorkflow,
        runFrustratometer,
        frustratometerSettings,
    ]);

    const missingRequiredTemplateParams = isTemplateMode && templateDetail?.user_params
        ? templateDetail.user_params
            .filter((param: UntypedApiValue) => param.required)
            .filter((param: UntypedApiValue) => {
                const value = params[param.name] ?? param.default;
                return value === undefined || value === null || String(value).trim() === '';
            })
            .map((param: UntypedApiValue) => param.label || param.name)
        : [];
    const fampnnLaunchParams = isTemplateMode ? { ...templateDetail?.preset_params, ...params } : params;
    const usesFampnn = wizardMode === 'manual' && selectedModelId === 'fampnn';
    // BoltzGen skips sequence design, and
    // non-dedicated generic FA-MPNN parents are not in the admitted caller inventory.
    const unsupportedFampnnParent = isTemplateMode && !isDedicatedLauncherTemplate(selectedTemplateId)
        && (fampnnLaunchParams.seq_method === 'fampnn' || fampnnLaunchParams.seq_design_fampnn === true);
    const activeFampnnOverrides = fampnnLaunchParams.fampnn_analysis_overrides;
    if (usesFampnn) {
        try { hydrateFampnnOverrides(activeFampnnOverrides); } catch (error) { fampnnError = String(error); }
    } else { fampnnError = ''; }
    if (unsupportedFampnnParent) fampnnError = 'This general/binder template is not an admitted FA-MPNN caller. Launch remains disabled; use the standalone or local-redesign launcher.';
    const genericFampnnControl = usesFampnn ? <FampnnAnalysisControls value={activeFampnnOverrides} onChange={setFampnnOverrides}
        summaryDefault="Declared input protein residues"
        mutationDefault="Declared input protein residues" /> : null;
    const allMissingRequiredTemplateParams = missingRequiredTemplateParams;
    const nativeBinderModeMissing = wizardMode === 'manual' && ['boltzgen', 'ppiflow'].includes(selectedModelId ?? '') && !selectedMode;
    const isReady = !nativeBinderModeMissing && !fampnnError && frustratometerConfigurationReady && Boolean(
        (isTemplateMode && selectedTemplateId && templateLaunchName && templateDetail && allMissingRequiredTemplateParams.length === 0) ||
        (wizardMode === 'manual' && jobName && selectedModelId && selectedModeId)
    );
    const launchBlockedReason = nativeBinderModeMissing
        ? 'The selected native mode is not advertised by the current model registry.'
        : !frustratometerConfigurationReady
        ? 'PyTorch Frustratometer integration configuration is unavailable. Launch is blocked.'
        : !isReady
        ? (isTemplateMode && selectedTemplateId && allMissingRequiredTemplateParams.length > 0
            ? `Required: ${allMissingRequiredTemplateParams.join(', ')}`
            : 'Select a workflow and complete required fields')
        : '';

    const buildWorkflowRequest = (): Partial<Job> | null => {
        // Get template data - handle both axios response wrapper and direct data
        const templateData = templateDetail;

        if (isTemplateMode && templateData) {
            // Template mode: merge preset params with user params
            const mergedParams = fampnnUserParams({ ...templateData.preset_params, ...params });
            delete mergedParams.fampnn_analysis_overrides;
            delete mergedParams.source_structure; delete mergedParams._source_prepared; delete mergedParams._source_native_prepared;
            const templateModelIdOverride = mergedParams.template_model_id;
            const templateModeIdOverride = mergedParams.template_mode_id;
            delete mergedParams.template_model_id;
            delete mergedParams.template_mode_id;

            // Determine the Nextflow profile based on template type
            // Priority: rfd_mode (binder/monomer) > diffusion_method (boltzgen) > pred_method (structure prediction/validation) > skip_rfd (fampnn_predict)
            let nextflowProfile = '';
            let effectiveModelId = 'template_' + (selectedTemplateId || 'unknown');

            if (templateModelIdOverride && templateModeIdOverride) {
                effectiveModelId = templateModelIdOverride;
                nextflowProfile = templateModeIdOverride;
            } else if (mergedParams.diffusion_method === 'boltzgen') {
                // Check if this is complex PREDICTION (DNA/RNA present) vs DESIGN
                const hasNucleicAcid = ligands.some(l => l.type === 'dna' || l.type === 'rna');
                if (hasNucleicAcid) {
                    // DNA/RNA complex prediction - use Boltz-2, NOT BoltzGen
                    nextflowProfile = 'complex';
                    effectiveModelId = 'boltz2';
                } else {
                    // BoltzGen ligand-aware binder design template
                    nextflowProfile = 'boltzgen';
                    effectiveModelId = 'boltzgen';
                }
            } else if (mergedParams.pred_method) {
                // Structure prediction templates - map pred_method to model_id and mode
                const structurePredictionMethodMap: Record<string, { model_id: string; mode: string }> = {
                    boltz: { model_id: 'boltz2', mode: 'predict' },
                    fold_cp: { model_id: 'boltz_cp_experimental', mode: 'design' },
                    boltz_api: { model_id: 'boltz_api', mode: 'predict' },
                    protenix: { model_id: 'protenix', mode: 'predict' },
                    esmfold2: { model_id: 'esmfold2', mode: 'predict' },
                    boltz_protenix: { model_id: 'boltz2', mode: 'complex' },
                };
                const compatibilityMethodMap: Record<string, { model_id: string; mode: string }> = {
                    boltz: { model_id: 'boltz2', mode: 'predict' },
                    rf3: { model_id: 'rf3', mode: 'predict' },
                    protenix: { model_id: 'protenix', mode: 'predict' },
                    both: { model_id: 'boltz2', mode: 'predict' },
                    all: { model_id: 'boltz2', mode: 'predict' },
                };
                const predMethodMap = selectedTemplateId === 'structure_prediction'
                    ? structurePredictionMethodMap
                    : compatibilityMethodMap;
                const mapping = predMethodMap[mergedParams.pred_method];
                if (mapping) {
                    effectiveModelId = mapping.model_id;
                    nextflowProfile = mapping.mode;
                } else if (selectedTemplateId === 'structure_prediction') {
                    return null;
                } else {
                    nextflowProfile = mergedParams.pred_method;
                }
            } else if (mergedParams.skip_rfd === true) {
                // DNA polymerase or similar - skip diffusion, just sequence design + prediction
                nextflowProfile = 'fampnn_predict';
                effectiveModelId = 'proteinmpnn';
            } else {
                // Fallback to template ID
                nextflowProfile = selectedTemplateId || 'binder_denovo';
            }

            const governedMergedParams = resolvedFrustratometerWorkflowId
                ? mergeFrustratometerLaunchParams(mergedParams, runFrustratometer, frustratometerSettings)
                : mergedParams;


            // Add complex_components if ligands are selected
            const finalParams = ligands.length > 0 ? {
                ...governedMergedParams,
                complex_components: [
                    { type: 'protein', id: 'A', sequence: governedMergedParams.sequence || params.sequence },
                    ...ligands.map(l => ({ type: l.type, id: l.id, ccd: l.ccd, smiles: l.smiles, sequence: l.sequence, name: l.name }))
                ]
            } : governedMergedParams;

            return {
                name: templateLaunchName,
                source_structure: params.source_structure,
                execution_target_id: sessionStorage.getItem(EXECUTION_TARGET_STORAGE_KEY) || null,
                model_id: effectiveModelId,
                mode: nextflowProfile,
                params: finalParams,
            };
        } else if (selectedModelId && selectedModeId) {
            if (nativeBinderModeMissing) return null;
            // Manual mode

            // Filter params to only include those defined in the selected mode
            const filteredParams: Record<string, UntypedApiValue> = {};
            if (selectedMode && selectedMode.params) {
                (nativeGenerationInventory?.parameters.flatMap(parameter => [parameter.name, ...(parameter.aliases || [])]) || selectedMode.params).forEach((paramName: string) => {
                    // Empty native sequence settings (e.g. omit_AAs or a
                    // cleared optional target chain) are values, not defaults.
                    const preserveNativeEmpty = isCalibyNative || isLigandNative || ['protonpottsmpnn', 'fampnn', 'proteinmpnn', 'boltzgen', 'ppiflow'].includes(selectedModelId);
                    if (params[paramName] !== undefined && (params[paramName] !== '' || preserveNativeEmpty)) {
                        filteredParams[paramName] = params[paramName];
                    }
                });
            } else {
                // Fallback if no params defined in mode (shouldn't happen for well-defined models)
                Object.assign(filteredParams, params);
            }

            delete filteredParams.binder_native_drafts; delete filteredParams.sequence_continuation;
            delete filteredParams.source_structure; delete filteredParams._source_prepared; delete filteredParams._continuation_chains; delete filteredParams._source_native_prepared;
            for (const key of Object.keys(filteredParams)) {
                if (!(key in fampnnUserParams(filteredParams)) || key === 'fampnn_analysis_overrides') delete filteredParams[key];
            }

            // specific check for ntp_type to ensure it's not sent if empty even if in params list
            if (!isLigandNative && filteredParams['ntp_type'] === '') {
                delete filteredParams['ntp_type'];
            }

            const governedFilteredParams = resolvedFrustratometerWorkflowId
                ? mergeFrustratometerLaunchParams(filteredParams, runFrustratometer, frustratometerSettings)
                : filteredParams;

            // Add complex_components if ligands are selected (e.g. for Complex Prediction)
            const proteinSeq = governedFilteredParams.sequence || governedFilteredParams.protein_sequence;

            const finalParams = ligands.length > 0 ? {
                ...governedFilteredParams,
                complex_components: [
                    { type: 'protein', id: 'A', sequence: proteinSeq },
                    ...ligands.map(l => ({ type: l.type, id: l.id, ccd: l.ccd, smiles: l.smiles, sequence: l.sequence, name: l.name }))
                ]
            } : governedFilteredParams;

            return {
                name: jobName,
                source_structure: params.source_structure,
                execution_target_id: sessionStorage.getItem(EXECUTION_TARGET_STORAGE_KEY) || null,
                model_id: selectedModelId,
                mode: selectedModeId,
                ...(hasProteinBinderRound ? { binder_round: hydrateBinderRound(params).binder_round } : {}),
                params: finalParams,
                ...(selectedModelId === 'fampnn' ? fampnnOverridePayload(fampnnOverrides) : {}),
            };
        }
        return null;
    };
    // Dedicated forms own separate live state; don't substitute a generic request.
    const workflowRequest = (isTemplateMode && isDedicatedLauncherTemplate(selectedTemplateId)) || !frustratometerConfigurationReady || (usesFampnn && !!fampnnError) ? null : buildWorkflowRequest();
    const handleSubmit = () => {
        if (!isReady) return;
        const request = buildWorkflowRequest();
        if (request) submitMutation.mutate(request);
    };
    const genericFrustratometerControl = resolvedFrustratometerWorkflowId ? (
        <div
            className="rounded-xl border border-cyan-900/70 bg-cyan-950/15 p-4"
            data-job-submission-frustratometer
        >
            {configuredFrustratometerWorkflow ? (
                <ModelIntegrationControl
                    modelId="pytorch_frustratometer"
                    workflowId={resolvedFrustratometerWorkflowId}
                    checked={runFrustratometer}
                    onChange={(checked) => {
                        setExplicitRunFrustratometer(checked);
                        setParams((previous) => ({ ...previous, run_frustratometer: checked }));
                    }}
                    fallbackLabel="Frustration analysis"
                    integration={frustratometerIntegrationQuery.data}
                    settingsControl={(
                        <FrustratometerSettingsPanel
                            value={frustratometerSettings}
                            onChange={(settings) => {
                                setFrustratometerSettings(settings);
                                setParams((previous) => ({ ...previous, frustratometer_settings: settings }));
                            }}
                            compact
                        />
                    )}
                />
            ) : (
                <p role="alert" className="text-sm text-amber-300">
                    PyTorch Frustratometer integration configuration is unavailable. Launch is blocked.
                </p>
            )}
        </div>
    ) : null;

    // Dedicated templates that handle their own header/navigation
    const dedicatedTemplates = ['mutagenesis', 'antibody_denovo', 'structure_prediction', 'protein_modification_experimental', 'molecular_dynamics', 'conformational_mapping'];
    const showMainHeader = !isNativeBinderGeneration && (!selectedTemplateId || !dedicatedTemplates.includes(selectedTemplateId));
    const hasPendingCloneOrRoute = Boolean(
        routeTemplateId
        || continuationSource
        || (typeof window !== 'undefined' && window.localStorage.getItem('clonedJobData'))
    );
    const isChooserLanding = showMainHeader && !selectedTemplateId && wizardMode !== 'manual' && !isSequenceContinuation && !hasPendingCloneOrRoute;
    const savedTemplatesQuery = useLauncherSavedTemplates(isChooserLanding && !projectSetup.active);

    const preparedStructureModelId = launchContextQuery.data?.pinned_scheduler?.model_id;
    const isPreparedStructureFamily = ['boltz2', 'protenix'].includes(String(preparedStructureModelId));
    const preparedStructureScheduler = (() => {
        const context = launchContextQuery.data;
        const scheduler = context?.pinned_scheduler;
        if (!scheduler || typeof scheduler !== 'object' || Array.isArray(scheduler)) return null;
        const modelId = scheduler.model_id;
        const mode = scheduler.mode;
        const name = scheduler.name;
        const pinnedParams = scheduler.params;
        if (
            !context?.launch_context_id
            || context.state !== 'reserved'
            || !['boltz2', 'protenix'].includes(String(modelId))
            || mode !== 'predict'
            || typeof name !== 'string'
            || !name.trim()
            || !pinnedParams
            || typeof pinnedParams !== 'object'
            || Array.isArray(pinnedParams)
        ) return null;
        return {
            context,
            name,
            modelId: String(modelId),
            mode: String(mode),
            params: pinnedParams as Record<string, UntypedApiValue>,
        };
    })();
    const preparedStructureRequest = preparedStructureScheduler ? {
                name: preparedStructureScheduler.name,
                model_id: preparedStructureScheduler.modelId,
                mode: preparedStructureScheduler.mode,
                params: preparedStructureScheduler.params,
                launch_context_id: preparedStructureScheduler.context.launch_context_id,
                ...(preparedStructureScheduler.context.pinned_gpu === null
                    ? {}
                    : { pinned_gpu: preparedStructureScheduler.context.pinned_gpu }),
            } : null;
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

    if (continuationDestination !== 'sequence' && continuationSource && (continuationQuery.isPending || (continuationQuery.data && appliedContinuation.current !== continuationKey))) {
        return <p role="status">Preparing selected structure for the editor…</p>;
    }
    if (continuationDestination !== 'sequence' && continuationSource && continuationQuery.isError) return <p role="alert">{String(continuationQuery.error)}</p>;
    if (preparedStructureScheduler && !projectSetup.active) {
        return (
            <div className="min-h-screen bg-slate-950 p-6 text-slate-100">
                <main className="mx-auto max-w-4xl space-y-5">
                    <section className="rounded-2xl border border-blue-500/40 bg-blue-950/30 p-5">
                        <h1 className="text-xl font-semibold">Confirm prepared Project structure prediction</h1>
                        <ExecutionTargetPicker workflowRequest={preparedStructureRequest} />
                        <p className="mt-2 text-sm text-blue-100/80">
                            This request is immutable. BioModStack will submit the exact server-pinned scheduler values; the native structure form cannot recompute or edit them.
                        </p>
                        <dl className="mt-4 grid gap-3 text-xs sm:grid-cols-2">
                            <div><dt className="text-slate-400">Project</dt><dd className="break-all font-mono">{preparedStructureScheduler.context.project_id}</dd></div>
                            <div><dt className="text-slate-400">Preparation</dt><dd className="break-all font-mono">{preparedStructureScheduler.context.preparation_id}</dd></div>
                            <div><dt className="text-slate-400">Model / mode</dt><dd className="font-mono">{preparedStructureScheduler.modelId} / {preparedStructureScheduler.mode}</dd></div>
                            <div><dt className="text-slate-400">Job name</dt><dd>{preparedStructureScheduler.name}</dd></div>
                        </dl>
                    </section>
                    <section className="rounded-2xl border border-slate-800 bg-slate-900/70 p-5">
                        <h2 className="text-sm font-semibold">Exact pinned scientific request</h2>
                        <pre className="mt-3 max-h-[32rem] overflow-auto rounded-lg bg-slate-950 p-4 text-xs text-slate-300">{JSON.stringify(preparedStructureScheduler.params, null, 2)}</pre>
                    </section>
                    {submitPreparedStructure.error && <p role="alert" className="rounded-lg border border-red-500/40 bg-red-950/40 p-3 text-sm text-red-100">{String(submitPreparedStructure.error instanceof Error ? submitPreparedStructure.error.message : submitPreparedStructure.error)}</p>}
                    <button
                        type="button"
                        disabled={submitPreparedStructure.isPending}
                        onClick={() => submitPreparedStructure.mutate()}
                        className="rounded-lg bg-blue-500 px-4 py-2 text-sm font-semibold text-white disabled:cursor-not-allowed disabled:opacity-50"
                    >
                        {submitPreparedStructure.isPending ? 'Submitting exact prepared request…' : 'Submit exact prepared request'}
                    </button>
                </main>
            </div>
        );
    }
    if (launchContextId && launchContextQuery.isLoading) {
        return <div className="min-h-screen bg-slate-950 p-6 text-slate-100"><main className="mx-auto max-w-3xl rounded-2xl border border-blue-500/40 bg-blue-950/30 p-5">Resolving immutable Project launch authority…</main></div>;
    }
    if (launchContextId && launchContextQuery.isError) {
        return <div className="min-h-screen bg-slate-950 p-6 text-slate-100"><main role="alert" className="mx-auto max-w-3xl rounded-2xl border border-red-500/40 bg-red-950/40 p-5">Project launch is blocked because the launch context is invalid, expired, claimed, or unavailable.</main></div>;
    }
    if (isPreparedStructureFamily) {
        return <div className="min-h-screen bg-slate-950 p-6 text-slate-100"><main role="alert" className="mx-auto max-w-3xl rounded-2xl border border-red-500/40 bg-red-950/40 p-5">Project launch is blocked because the prepared Boltz-2/Protenix scheduler authority is incomplete or is not reserved by a Project Run Group.</main></div>;
    }
    if ((standaloneMdOperation || operationProject && operationSetup) && durableMdDetour.isPending) return <p>Loading saved MD operation…</p>;
    if (durableMdDetour.error) return <p role="alert">{String(durableMdDetour.error)}</p>;
    if (projectSetup.active && (projectSetup.isLoading || (projectSetup.setup && hydratedProjectSetup.current !== `${projectSetup.setup.project_id}:${projectSetup.setup.setup_context_id}`))) {
        return <div className="min-h-screen bg-slate-950 p-6 text-slate-100">Loading Project workflow setup…</div>;
    }
    if (projectSetup.active && (projectSetup.error || !projectSetup.setup)) {
        return <div role="alert" className="min-h-screen bg-slate-950 p-6 text-red-200">Project workflow setup is unavailable or invalid.</div>;
    }

    const browserDefaultPolicy = newJobExecutionPolicy().remote_result_policy;
    const savedTemplates = savedTemplatesQuery.data ?? [];

    return (
        <Suspense fallback={<p role="status">Loading selected editor…</p>}>
        <div className="min-h-screen px-4 py-5 sm:px-6">
            <div className={`${selectedTemplateId === 'protein_modification_experimental' ? 'max-w-none' : 'max-w-[2240px]'} mx-auto w-full`}>
            {!isSequenceContinuation && sourceResultReturn(searchParams.get('return_to')) && (
                <button type="button" onClick={handleDedicatedTemplateBack} className="mb-3 rounded-lg border border-slate-700 bg-[#151d2e] px-3 py-2 text-sm font-medium text-slate-200 transition-colors hover:border-slate-500 hover:bg-slate-800">Back to selected result</button>
            )}
            {isSequenceContinuation && (
                <SequenceContinuationWorkbenchHeader
                    selectedModelId={selectedModelId ?? 'proteinmpnn'}
                    selectedModeId={selectedModeId ?? 'design'}
                    onSelectModelMode={(model, mode) => switchSequenceModel(model, mode)}
                    sourceStructure={params.source_structure}
                    chains={Array.isArray(params._continuation_chains) ? params._continuation_chains : undefined}
                    designChain={
                        selectedModelId === 'ligandmpnn' ? params.designed_chains
                        : selectedModelId === 'protonpottsmpnn' ? params.binder_chain
                        : selectedModelId === 'caliby_binder' ? params.binder_chains
                        : selectedModelId === 'caliby_experimental' ? undefined
                        : (params.design_chain ?? params.chains_to_design)
                    }
                    targetChain={
                        selectedModelId === 'ligandmpnn' ? params.fixed_chains
                        : selectedModelId === 'caliby_binder' ? params.target_chains
                        : (selectedModelId === 'protonpottsmpnn' || selectedModelId === 'caliby_experimental') ? undefined
                        : params.target_chain
                    }
                    onBack={sourceResultReturn(searchParams.get('return_to')) ? handleDedicatedTemplateBack : undefined}
                />
            )}
            {isSequenceContinuation && (sequencePreparationError || continuationQuery.error) && <p role="alert">{sequencePreparationError || String(continuationQuery.error)}</p>}
            {projectSetup.setup && <><ProjectWorkflowSetupBanner setup={projectSetup.setup}/><section className="mb-4 mt-4 flex flex-wrap items-center gap-2 rounded-xl border border-blue-500/30 bg-blue-950/20 p-3"><button type="button" className="rounded-lg border border-blue-400 px-3 py-2 text-xs font-semibold text-blue-200" disabled={projectActionBusy} onClick={async () => {
                setProjectActionBusy(true); setProjectActionError(null);
                try { await projectSetup.saveDraft((selectedTemplateId === DE_NOVO_TEMPLATE ? await prepareDeNovoDraft() : isSequenceContinuation ? sequenceDraft() : selectedModelId === 'protonpottsmpnn' ? { ...projectDraftValues, execution_target_id: sessionStorage.getItem(EXECUTION_TARGET_STORAGE_KEY) || null } : projectDraftValues) as JsonObject); }
                catch (error) { setProjectActionError(error instanceof Error ? error.message : String(error)); }
                finally { setProjectActionBusy(false); }
            }}>Save draft</button>{selectedTemplateId === 'antibody_denovo'
                ? <span className="text-xs text-blue-200">Launch with the native editor below; this Project remains the destination.</span>
                : <button type="button" className="rounded-lg bg-blue-500 px-3 py-2 text-xs font-semibold text-white" disabled={projectActionBusy || (isNativeBinderGeneration && !isReady)} onClick={async () => {
                    if (isNativeBinderGeneration) { handleSubmit(); return; }
                    setProjectActionBusy(true); setProjectActionError(null);
                    try { await projectSetup.startRun((selectedTemplateId === DE_NOVO_TEMPLATE ? await prepareDeNovoDraft() : isSequenceContinuation ? sequenceDraft() : selectedModelId === 'protonpottsmpnn' ? { ...projectDraftValues, execution_target_id: sessionStorage.getItem(EXECUTION_TARGET_STORAGE_KEY) || null } : projectDraftValues) as JsonObject); }
                    catch (error) { setProjectActionError(error instanceof Error ? error.message : String(error)); }
                    finally { setProjectActionBusy(false); }
                }}>Start run</button>}{projectActionError && <p role="alert">{projectActionError}</p>}<ProjectTechnicalDetails setup={projectSetup.setup}/></section></>}
            {!isChooserLanding && !isNativeBinderGeneration && !(isTemplateMode && ['structure_prediction', 'mutagenesis', 'antibody_denovo', 'protein_modification_experimental', 'molecular_dynamics', 'conformational_mapping'].includes(selectedTemplateId ?? '')) && <ExecutionTargetPicker workflowRequest={workflowRequest} />}
            {!isChooserLanding && !isNativeBinderGeneration && selectedTemplateId !== DE_NOVO_TEMPLATE && selectedTemplateId !== 'antibody_denovo' && <ExecutionPolicyControl initialPolicy={initialReturnPolicy} />}
            {launchContextId && (
                <aside className="mb-4 rounded-lg border border-blue-500/40 bg-blue-950/40 px-4 py-3 text-sm text-blue-100" aria-label="Project launch destination">
                    {launchContextQuery.isLoading && 'Resolving Project launch destination…'}
                    {launchContextQuery.isError && 'Project launch destination is invalid, expired, claimed, or unavailable.'}
                    {launchContextQuery.data && (
                        <>
                            <div className="font-semibold">Verified Project launch destination</div>
                            <div className="mt-1 font-mono text-xs">
                                Project {launchContextQuery.data.project_id} · Global Experiment {launchContextQuery.data.global_experiment_id} · Domain Experiment {launchContextQuery.data.domain_experiment_id}
                            </div>
                        </>
                    )}
                </aside>
            )}
            {mdHandoff.error && (
                <aside role="alert" className="mb-4 rounded-lg border border-red-500/40 bg-red-950/40 px-4 py-3 text-sm text-red-100">
                    {mdHandoff.error}
                </aside>
            )}
            {/* Main header - hidden when dedicated templates are active */}
            {showMainHeader && (
                <header className="mb-4 flex flex-wrap items-center justify-between gap-3">
                    <div className="flex min-w-0 items-center gap-3.5">
                        <Link
                            to="/"
                            className="inline-flex items-center whitespace-nowrap rounded-lg border border-[var(--border-primary)] bg-[var(--bg-secondary)]/80 px-3 py-1.5 text-xs font-medium text-[var(--text-secondary)] transition-colors hover:border-[var(--border-secondary)] hover:text-[var(--text-primary)]"
                        >
                            &larr; Dashboard
                        </Link>
                        <div className="min-w-0">
                            <h1 className="text-2xl font-bold tracking-tight text-[var(--text-primary)]">
                                New Experiment
                            </h1>
                            <p className="mt-0.5 text-sm text-[var(--text-secondary)]">
                                Choose a workflow to configure inputs and launch a job.
                            </p>
                        </div>
                    </div>
                    {/* 2. Mode Toggle: workflow cards only; the raw model-picker tab stays hidden for now. */}
                    <div className="flex flex-wrap items-center gap-2.5">
                        <div
                            className="inline-flex items-center gap-0.5 rounded-lg border border-[var(--border-primary)] bg-[var(--bg-primary)]/75 p-0.5 text-xs font-semibold"
                            role="group"
                            aria-label="Launcher mode"
                        >
                            <button
                                type="button"
                                data-count={workflowTemplateCards.length}
                                onClick={() => {
                                    setWizardMode('templates');
                                    setSelectedModelId(null);
                                    setSelectedModeId(null);
                                    setSelectedTemplateId(null);
                                    setClonedValues(undefined);
                                }}
                                className={`inline-flex items-center whitespace-nowrap rounded-md px-3 py-1.5 transition-colors after:ml-1.5 after:rounded-full after:bg-[var(--accent-primary)]/20 after:px-1.5 after:py-0.5 after:text-[11px] after:tabular-nums after:text-[var(--text-primary)] after:content-[attr(data-count)] ${wizardMode === 'templates'
                                    ? 'bg-[var(--accent-primary)]/18 text-[#a9c2ff] ring-1 ring-inset ring-[var(--accent-primary)]/45'
                                    : 'text-[var(--text-secondary)] hover:text-[var(--text-primary)]'
                                    }`}
                            >
                                Workflows
                            </button>
                            <button
                                type="button"
                                data-count={experimentalTemplateCards.length}
                                onClick={() => {
                                    setWizardMode('experimental');
                                    setSelectedModelId(null);
                                    setSelectedModeId(null);
                                    setSelectedTemplateId(null);
                                    setClonedValues(undefined);
                                }}
                                className={`inline-flex items-center whitespace-nowrap rounded-md px-3 py-1.5 transition-colors after:ml-1.5 after:rounded-full after:bg-slate-400/15 after:px-1.5 after:py-0.5 after:text-[11px] after:tabular-nums after:text-[var(--text-secondary)] after:content-[attr(data-count)] ${wizardMode === 'experimental'
                                    ? 'bg-orange-500/15 text-orange-200 ring-1 ring-inset ring-orange-400/45'
                                    : 'text-[var(--text-secondary)] hover:text-[var(--text-primary)]'
                                    }`}
                            >
                                Experimental
                            </button>
                        </div>
                        {isChooserLanding && (
                            <button
                                type="button"
                                data-count={!savedTemplatesQuery.isLoading ? savedTemplates.length : undefined}
                                onClick={() => openTemplateManager({})}
                                className={`inline-flex items-center whitespace-nowrap rounded-lg border border-[var(--border-secondary)] bg-[var(--bg-secondary)] px-3 py-1.5 text-xs font-semibold text-[var(--text-primary)] transition-colors hover:bg-[var(--bg-tertiary)] ${!savedTemplatesQuery.isLoading
                                    ? 'after:ml-1.5 after:rounded-full after:bg-slate-400/15 after:px-1.5 after:py-0.5 after:text-[11px] after:tabular-nums after:text-[var(--text-secondary)] after:content-[attr(data-count)]'
                                    : ''}`}
                            >
                                Template Manager
                            </button>
                        )}
                    </div>
                </header>
            )}

            {isChooserLanding && !isNativeBinderGeneration && (
                <div
                    aria-label="Execution defaults"
                    className="mb-5 flex flex-wrap items-center justify-between gap-4 rounded-xl border border-[var(--border-primary)] bg-[var(--bg-secondary)]/92 px-4 py-2.5"
                >
                    <ExecutionTargetPicker compact workflowRequest={workflowRequest} />
                    <div className="hidden h-6 w-px bg-[var(--border-primary)] xl:block" aria-hidden="true" />
                    <ExecutionPolicyControl compact initialPolicy={initialReturnPolicy} />
                </div>
            )}

            <main className="w-full space-y-6">

                {wizardMode === 'manual' && selectedModelId && (!selectedModel || selectedNativeModelQuery.isError) && (
                    <div role={selectedNativeModelQuery.isError ? 'alert' : 'status'}>
                        {selectedNativeModelQuery.isError ? (selectedModel ? 'Selected model settings refresh failed. Retaining last successful settings.' : 'Selected model settings unavailable.') : `Loading ${models.find((model: UntypedApiValue) => model.id === selectedModelId)?.name ?? selectedModelId} settings…`}
                        {selectedNativeModelQuery.isError && <button type="button" onClick={() => void selectedNativeModelQuery.refetch()}>Retry model settings</button>}
                    </div>
                )}
                <section>
                    {/* Templates Mode */}
                    {(wizardMode === 'templates' || wizardMode === 'experimental') && (
                        <div className="space-y-4">
                            {selectedTemplateId === 'mutagenesis' ? (
                                <MutagenesisTemplate
                                    key={`mutagenesis:${dedicatedTemplateVersion}`}
                                    initialValues={clonedValues}
                                    onDraftChange={draft => { if (projectSetup.active) setProjectDraftValues(draft); }}
                                    onOpenTemplateManager={openTemplateManager}
                                    onBack={handleDedicatedTemplateBack}
                                    onSubmit={async (jobNamePrefix, variants, predictorConfig) => {
                                        // MUTAGENESIS BATCH: Single API call with all variants
                                        // Each variant regenerates its own MSA (no shared reference MSA)

                                        console.log('[MUTAGENESIS BATCH] Submitting', variants.length, 'variants as single batch');
                                        if (predictorConfig.msa_reference_sequence) {
                                            console.log('[MUTAGENESIS BATCH] Ignoring reference MSA (mutants regenerate MSAs)');
                                        }


                                        try {
                                            await submitMutation.mutateAsync(buildMutagenesisWorkflowRequest(jobNamePrefix, variants, predictorConfig));
                                            queryClient.invalidateQueries({ queryKey: ['jobs'] });
                                        } catch (error) {
                                            console.error("[MUTAGENESIS BATCH] Submission failed", error);
                                        }
                                    }}
                                />
                            ) : selectedTemplateId === 'antibody_denovo' && clonedValues?.model_id === 'bindcraft2' && clonedValues.mode && clonedValues.mode !== 'campaign' ? (
                                <BindCraft2LifecycleDraft key={`bc2-action:${dedicatedTemplateVersion}:${clonedValues.mode}`}
                                    initialValues={clonedValues} onBack={handleDedicatedTemplateBack}
                                    onDraftChange={draft => { binderDraftRef.current = draft; if (projectSetup.active) setProjectDraftValues(draft); }}
                                    onSubmitRequest={submitBinderRequest} />
                            ) : selectedTemplateId === 'antibody_denovo' ? (
                                <AntibodyDenovoTemplate
                                    key={`antibody_denovo:${dedicatedTemplateVersion}`}
                                    onBack={handleDedicatedTemplateBack}
                                    initialValues={clonedValues}
                                    initialDraft={binderInitialDraft}
                                    initialEngineChooserOpen={engineChooserOpen}
                                    onLoadTemplate={routeUserTemplate}
                                    onSubmitRequest={submitBinderRequest}
                                    onDraftChange={draft => {
                                        binderDraftRef.current = draft;
                                        if (!projectSetup.active) writeBinderAuthoringSession(sessionStorage, binderAuthoringKey(location.search), { ...draft, binder_native_drafts: binderNativeDrafts.current });
                                        if (projectSetup.active) setProjectDraftValues({ ...draft, binder_native_drafts: binderNativeDrafts.current });
                                    }}
                                    onOpenNativeRoute={route => {
                                        setBinderInitialDraft(binderDraftRef.current);
                                        const destinationKey = 'templateId' in route ? route.templateId : `${route.modelId}:${route.mode}`;
                                        const inherited: Record<string, UntypedApiValue> = binderDraftRef.current ? hydrateBinderRound(binderDraftRef.current) : {};
                                        const sources = route.sources as BC2ShellSourceHandoff | undefined;
                                        if (sources?.bc2) inherited.binder_source_handoff = sources;
                                        // Only native fields shared by these contracts inherit sources.
                                        // Never turn context into a seed complex or infer binder chain roles.
                                        if ('modelId' in route && ['boltzgen', 'ppiflow'].includes(route.modelId) && ['protein_binder', 'antibody_binder', 'nanobody_binder', 'peptide', 'peptide_binder'].includes(route.mode)) {
                                            const target = route.sources?.target;
                                            if (target) {
                                                // Keep source identity/role context in the UI draft. The
                                                // registry whitelist below remains the scientific request.
                                                if (target.reference) inherited.target_source = target.reference;
                                                if ('modelNumber' in target) inherited.target_model_number = target.modelNumber;
                                                if ('chain' in target) inherited.selected_chain = target.chain;
                                                if (target.chain && route.modelId === 'boltzgen') inherited.target_chains = target.chain;
                                                if (target.chain && route.modelId === 'ppiflow' && route.mode === 'protein_binder') inherited.target_chain = target.chain;
                                                if ('residues' in target) inherited.selected_residues = target.residues;
                                                // Keep the exact governed document; the receiving source
                                                // owner handles explicit conformation and checked conversion.
                                                inherited.target_pdb = target.path;
                                                inherited.target_pdb_source_reference = { name: target.name || target.path, ...target.reference, path: target.path, ...(target.modelNumber == null ? {} : { modelNumber: target.modelNumber }) };
                                            }
                                            if (route.modelId === 'ppiflow' && ['antibody_binder', 'nanobody_binder'].includes(route.mode)) {
                                                if (route.sources?.framework) {
                                                    inherited.framework_pdb = route.sources.framework.path;
                                                    const reference = sources?.bc2?.references.scaffold;
                                                    inherited.framework_pdb_source_reference = reference && reference.path === inherited.framework_pdb ? { ...reference.source, path: reference.path } : { name: route.sources.framework.name || 'BC2 scaffold', path: inherited.framework_pdb };
                                                }
                                                if (route.sources?.target?.chain) inherited.antigen_chain = route.sources.target.chain;
                                            }
                                        }
                                        const destination = { ...inherited, ...(binderNativeDrafts.current[destinationKey] ?? {}), ...route.initialDraft };
                                        for (const field of ['target_pdb', 'framework_pdb', 'scaffold_path']) {
                                            const reference = destination[`${field}_source_reference`];
                                            if (reference?.path !== destination[field]) delete destination[`${field}_source_reference`];
                                        }
                                        if (destination.target_source?.path !== destination.target_pdb) delete destination.target_source;
                                        setClonedValues(destination);
                                        setParams(destination);
                                        if (typeof destination.job_name === 'string') setJobName(destination.job_name);
                                        if ('templateId' in route) {
                                            setWizardMode('experimental');
                                            setSelectedTemplateId(route.templateId);
                                        } else {
                                            setWizardMode('manual');
                                            setSelectedTemplateId(null);
                                            setSelectedModelId(route.modelId);
                                            setSelectedModeId(route.mode);
                                        }
                                    }}
                                />
                            ) : selectedTemplateId === 'structure_prediction' ? (
                                <StructurePredictionTemplate
                                    key={`${selectedTemplateId}:${dedicatedTemplateVersion}`}
                                    onBack={durableMdDetour.data && mdHandoff.route?.draftId ? () => {
                                        const back = new URLSearchParams(searchParams);
                                        back.set('template', 'molecular_dynamics');
                                        back.delete('source_sequence_id'); back.delete('return_template');
                                        navigate(`/submit?${back}`);
                                    } : handleDedicatedTemplateBack}
                                    onOpenTemplateManager={openTemplateManager}
                                    initialValues={durableMdDetour.data ? { ...durableMdDetour.data.composition, md_exact_sequence: durableMdDetour.data.composition.sequence } : clonedValues}
                                    onDraftChange={projectSetup.active ? setProjectDraftValues : undefined}
                                    sourceSequenceId={durableMdDetour.data ? null : mdHandoff.route?.sourceSequenceId ?? null}
                                    mdDraftId={mdHandoff.route?.draftId ?? null}
                                    returnTemplate={mdHandoff.route?.returnTemplate ?? null}
                                />
                            ) : selectedTemplateId === 'protein_modification_experimental' ? (
                                <DeNovoDraftPreparationContext.Provider value={deNovoPreparation}>
                                {deNovoCaptureError && <p role="alert">{deNovoCaptureError}</p>}
                                <ProteinModificationTemplate
                                    launchContextId={launchContextId}
                                    key={`de-novo:${dedicatedTemplateVersion}`}
                                    onBack={handleDedicatedTemplateBack}
                                    initialValues={deNovoInitialValues}
                                    navigationState={deNovoNavigationState}
                                    onNavigationChange={navigateDeNovo}
                                    onOpenTemplateManager={openTemplateManager}
                                    onDraftChange={reportDeNovoDraft}
                                    runDetails={<details className="rounded-lg border border-[var(--border-primary)] bg-[var(--bg-secondary)] p-3"><summary className="cursor-pointer text-sm text-[var(--text-secondary)]">Transfer policy</summary><ExecutionPolicyControl initialPolicy={initialReturnPolicy} /></details>}
                                />
                                </DeNovoDraftPreparationContext.Provider>

                            ) : selectedTemplateId === 'molecular_dynamics' ? (
                                <MolecularDynamicsTemplate
                                    key={`molecular_dynamics:${dedicatedTemplateVersion}`}
                                    onBack={handleDedicatedTemplateBack}
                                    initialValues={molecularDynamicsInitialValues}
                                    onDraftChange={projectSetup.active ? setProjectDraftValues : undefined}
                                    launchContextId={launchContextId}
                                    onOpenStructurePrediction={openMdStructurePrediction}
                                />
                            ) : selectedTemplateId === 'conformational_mapping' ? (
                                <ConformationalMappingLauncher
                                    key={`conformational_mapping:${dedicatedTemplateVersion}`}
                                    onBack={handleDedicatedTemplateBack}
                                    initialValues={{
                                        ...(getDedicatedTemplateInitialValues('conformational_mapping') || {}),
                                        ...(templateDetail?.preset_params || {}),
                                        ...(clonedValues || {}),
                                    }}
                                    onDraftChange={projectSetup.active ? setProjectDraftValues : undefined}
                                />
                            ) : wizardMode === 'experimental' ? (
                                <>
                                    <div className="flex flex-wrap items-center justify-between gap-2">
                                        <p className="text-xs font-bold uppercase tracking-[0.06em] text-[var(--text-secondary)]">
                                            Choose active alpha:
                                        </p>
                                        <span className="text-xs text-[var(--text-muted)]">
                                            Alpha: launch controls here; method docs linked.
                                        </span>
                                    </div>
                                    <div data-bms-workflow-cards-grid="true" className="grid grid-cols-1 gap-3.5 md:grid-cols-2 xl:grid-cols-3">
                                        {experimentalTemplateCards.map((template: UntypedApiValue) =>
                                            renderTemplateCard(template)
                                        )}
                                    </div>
                                    {experimentalTemplateCards.length === 0 && (
                                        <div className="rounded-xl border border-[var(--border-primary)] bg-[var(--card-bg)] px-4 py-6 text-sm text-[var(--text-secondary)]">
                                            No experimental workflows are currently exposed in this branch.
                                        </div>
                                    )}
                                </>
                            ) : (
                                <>
                                    <div className={projectSetup.active
                                        ? 'grid grid-cols-1 gap-4'
                                        : 'grid grid-cols-1 items-stretch gap-4 xl:grid-cols-[minmax(0,1fr)_330px] 2xl:grid-cols-[minmax(0,1fr)_390px]'}
                                    >
                                        <div className="flex min-w-0 flex-col">
                                            <div className="mb-3 flex flex-wrap items-center justify-between gap-2">
                                                <span className="text-xs font-bold uppercase tracking-[0.06em] text-[var(--text-secondary)]">
                                                    Workflows ({workflowTemplateCards.length})
                                                </span>
                                                <span className="text-xs text-[var(--text-muted)]">
                                                    Click a workflow to open its native configuration form
                                                </span>
                                            </div>
                                            <div data-bms-workflow-cards-grid="true" className="grid grid-cols-1 gap-3.5 md:grid-cols-2 xl:grid-cols-3">
                                                {workflowTemplateCards.map((template: UntypedApiValue) =>
                                                    renderTemplateCard(template)
                                                )}
                                            </div>
                                            <div className="mt-3 rounded-lg border border-[var(--border-primary)]/80 bg-[var(--bg-primary)]/50 px-3 py-2 text-[11.5px] leading-relaxed text-[var(--text-muted)]">
                                                <strong className="text-[var(--text-secondary)]">(i) Remote transfer policy:</strong> Browser default is <strong className="text-[var(--text-secondary)]">{browserDefaultPolicy}</strong>. Saved per job; failed transfers require explicit retry and failure diagnostics are always manual. Clones and retries preserve the saved job policy without altering scientific settings.
                                            </div>
                                        </div>
                                        {!projectSetup.active && (
                                            <JobLauncherSavedTemplatesRail
                                                templates={savedTemplates}
                                                isLoading={savedTemplatesQuery.isLoading}
                                                onSelectTemplate={routeUserTemplate}
                                                onOpenTemplateManager={() => openTemplateManager({})}
                                            />
                                        )}
                                    </div>
                                    {!projectSetup.active && (
                                        <JobLauncherRecentRunsStrip
                                            enabled={isChooserLanding && wizardMode === 'templates'}
                                            cloningJobId={cloningJobId}
                                            onCloneJob={handleCloneRecentJob}
                                        />
                                    )}
                                </>
                            )}
                        </div>
                    )}

                </section>
                {selectedTemplateId === 'antibody_denovo' && <ExecutionPolicyControl initialPolicy={initialReturnPolicy} />}

                {/* 3. Template Configuration - Only show if template selected and NOT a dedicated template */}
                {selectedTemplateId && !isDedicatedLauncherTemplate(selectedTemplateId) && templateDetail && (
                    <section className="animate-in fade-in slide-in-from-bottom-4 duration-500" data-bms-template-config-shell="true">
                        <div className="rounded-2xl border border-slate-700 bg-slate-900/45 p-6 shadow-xl">
                            <div className="mb-6 flex flex-wrap items-start justify-between gap-4">
                                <div>
                                    <button
                                        type="button"
                                        onClick={handleDedicatedTemplateBack}
                                        className="mb-3 inline-flex items-center rounded-lg border border-slate-700 px-3 py-1.5 text-xs font-medium text-slate-300 transition-colors hover:bg-slate-800 hover:text-white"
                                    >
                                        ← Back to workflows
                                    </button>
                                    <h2 className="flex items-center gap-2 text-xl font-semibold text-slate-100">
                                        <span className={`h-6 w-1.5 rounded-full ${templateDetail.experimental ? 'bg-orange-400' : 'bg-emerald-500'}`} />
                                        {templateDetail.name}
                                        {templateDetail.experimental && (
                                            <span className="rounded-full border border-orange-400/25 bg-orange-500/10 px-2 py-0.5 text-[10px] font-semibold uppercase tracking-[0.14em] text-orange-300">
                                                Experimental Alpha
                                            </span>
                                        )}
                                    </h2>
                                    <p className="mt-1 max-w-3xl text-sm text-slate-400">
                                        {compactUiCopy(templateDetail.description || templateDetail.goal || '', 170)}
                                    </p>
                                </div>
                                <ModelDocumentationLinks
                                    topics={getTemplateDocumentationTopics(templateDetail, params)}
                                    summary="Model docs update from the selected workflow model; launch controls stay here."
                                    compact
                                    className="min-w-[18rem] flex-1 md:max-w-xl"
                                />
                            </div>

                            <div className="mb-6 flex flex-wrap items-center gap-2 border-y border-slate-800 py-3 text-[11px]">
                                {templateDetail.stages.map((stage: UntypedApiValue, idx: number) => (
                                    <div key={idx} className="flex items-center gap-2">
                                        <span className="rounded-md bg-slate-800 px-2 py-1 font-medium text-slate-300">
                                            {stage.tool}
                                        </span>
                                        {idx < templateDetail.stages.length - 1 && (
                                            <span className="text-slate-600">→</span>
                                        )}
                                    </div>
                                ))}
                            </div>

                            <div className="space-y-6">
                                {['Inputs', 'Mapping Mode', 'Model Orchestration', 'Outputs', 'Advanced'].filter(group => groupedTemplateParams[group]).map((groupName) => (
                                    <div key={groupName} className={groupName === 'Advanced' ? 'rounded-xl border border-slate-700/60' : ''}>
                                        {groupName === 'Advanced' ? (
                                            <button
                                                type="button"
                                                onClick={() => setShowAdvanced(!showAdvanced)}
                                                className="flex w-full items-center justify-between rounded-xl bg-slate-800/45 px-4 py-3 text-left transition-colors hover:bg-slate-800/70"
                                            >
                                                <span className="flex items-center gap-2 text-sm font-medium text-slate-300">
                                                    <span className="h-4 w-1 rounded-full bg-slate-500" />
                                                    Advanced / Runtime Paths
                                                </span>
                                                <span className="text-xs text-slate-500">{showAdvanced ? '▲' : '▼'}</span>
                                            </button>
                                        ) : (
                                            <h3 className="mb-3 flex items-center gap-2 text-sm font-semibold text-slate-300">
                                                <span className={`h-4 w-1 rounded-full ${groupName === 'Inputs' ? 'bg-emerald-500' : groupName === 'Outputs' ? 'bg-purple-500' : 'bg-blue-500'}`} />
                                                {groupName}
                                            </h3>
                                        )}
                                        {(groupName !== 'Advanced' || showAdvanced) && (
                                            <div className={`${groupName === 'Advanced' ? 'p-4 ' : ''}grid grid-cols-1 gap-4 md:grid-cols-2`}>
                                                {groupedTemplateParams[groupName].map((param: UntypedApiValue) => (
                                                    <ParamField
                                                        key={param.name}
                                                        param={param}
                                                        params={params}
                                                        updateParam={updateParam}
                                                        setShowFileBrowser={setShowFileBrowser}
                                                        setActiveSequenceField={setActiveSequenceField}
                                                        setShowSequenceManager={setShowSequenceManager}
                                                        setSequenceToSave={setSequenceToSave}
                                                        ligandPresets={ligandPresets}
                                                    />
                                                ))}
                                            </div>
                                        )}
                                    </div>
                                ))}
                            </div>

                            {unsupportedFampnnParent && <p role="alert">{fampnnError}</p>}
                            {genericFrustratometerControl}

                            {(templateDetail?.preset_params?.pred_method ||
                                selectedTemplateId?.includes('structure') ||
                                selectedTemplateId?.includes('predict')) && (
                                    <LigandSelector
                                        ligands={ligands}
                                        setLigands={setLigands}
                                        showCustomSmiles={true}
                                    />
                                )}
                        </div>
                    </section>
                )}

                {/* 4. Configure - Only show if model selected (Manual Mode) */}
                {wizardMode === 'manual' && selectedModel && (
                    <section className="animate-in fade-in slide-in-from-bottom-4 duration-500">
                        <div className="bg-slate-800/30 border border-slate-700 rounded-xl p-6">
                            <h2 className="text-lg font-semibold text-slate-200 mb-6 flex items-center gap-2">
                                <span className="w-1.5 h-6 bg-blue-500 rounded-full" />
                                {isNativeBinderGeneration ? 'De Novo Binder Design' : 'Configuration'}
                            </h2>

                            <ModelDocumentationLinks
                                topics={getModelDocumentationTopics(selectedModel)}
                                summary="Docs linked; launch controls here."
                                compact
                                className="mb-6"
                            />

                            <div className="space-y-6">
                                {(isCalibyNative || isLigandNative || ['protonpottsmpnn', 'proteinmpnn', 'fampnn', 'boltz_cp_experimental'].includes(selectedModelId ?? '')) && <label className="block text-sm text-slate-300">
                                    Job name
                                    <input aria-label={selectedModelId === 'boltz_cp_experimental' ? 'Fold-CP job name' : 'Sequence job name'} className="mt-2 w-full rounded-lg border border-slate-700 bg-slate-900 p-3" value={jobName} onChange={event => setJobName(event.target.value)} />
                                </label>}
                                {['boltzgen', 'ppiflow'].includes(selectedModelId ?? '') && <label className="block text-sm text-[var(--text-secondary)]">
                                    Job name
                                    <input aria-label="Native binder job name" className="mt-2 w-full rounded-lg border border-[var(--border-primary)] bg-[var(--bg-tertiary)] p-3 text-[var(--text-primary)]"
                                        value={jobName} onChange={event => {
                                            const name = event.target.value;
                                            setJobName(name);
                                            binderNativeDrafts.current[`${selectedModelId}:${selectedModeId}`] = nativeBinderDraft(params, name);
                                        }} />
                                </label>}
                                {/* Mode Selection */}
                                <div>
                                    <label className="block text-sm font-medium text-slate-400 mb-2">
                                        Workflow Mode
                                    </label>
                                    <select
                                        value={selectedModeId || ''}
                                        onChange={(e) => {
                                            const mode = e.target.value;
                                            if (isSequenceContinuation && selectedModelId) { switchSequenceModel(selectedModelId, mode); return; }
                                            if (['boltzgen', 'ppiflow'].includes(selectedModelId ?? '')) {
                                                binderNativeDrafts.current[`${selectedModelId}:${selectedModeId}`] = nativeBinderDraft(params, jobName);
                                                const sourceContext = Object.fromEntries(Object.entries(params).filter(([key]) => ['target_pdb', 'target_source', 'target_model_number', 'selected_chain', 'selected_residues', 'binder_source_handoff', 'framework_pdb'].includes(key) || /_source_reference$|_inspection_residues$|_inspection_view$/.test(key)));
                                                const draft = { ...sourceContext, ...binderNativeDrafts.current[`${selectedModelId}:${mode}`] };
                                                setClonedValues(draft);
                                                setParams(draft);
                                                setJobName(typeof draft.job_name === 'string' ? draft.job_name : '');
                                            }
                                            setSelectedModeId(mode);
                                        }}
                                        className="w-full bg-slate-900 border border-slate-700 rounded-lg px-4 py-2.5 text-white focus:ring-2 focus:ring-blue-500 outline-none"
                                    >
                                        <option value="" disabled>Select a mode...</option>
                                        {(selectedModel.modes || [])
                                            .filter((mode: UntypedApiValue) => mode.id !== 'dna_complex' && !mode.selected_only && (!mode.compatibility_only || mode.id === selectedModeId)) // Keep an explicitly reopened legacy request, never offer it for new selection.
                                            .map((mode: UntypedApiValue) => (
                                                <option key={mode.id} value={mode.id}>
                                                    {mode.name}
                                                </option>
                                            ))}
                                    </select>
                                    {selectedMode && (
                                        <p className="mt-2 text-sm text-slate-500">{selectedMode.compatibility_only ? selectedMode.description : compactUiCopy(selectedMode.description, 120)}</p>
                                    )}
                                </div>

                                {isNativeBinderGeneration && selectedMode && <>
                                    <button type="button" onClick={() => {
                                        binderNativeDrafts.current[`${selectedModelId}:${selectedModeId}`] = nativeBinderDraft(params, jobName);
                                        const saved = binderDraftRef.current ?? params.binder_workflow_draft;
                                        const source = params.target_source;
                                        const inherited = { target_pdb: params.target_pdb ?? params.boltzgen_target_pdb_path,
                                            target_source: source, selected_chain: params.target_chain ?? params.antigen_chain ?? params.target_chains,
                                            selected_residues: params.selected_residues, target_model_number: params.target_model_number };
                                        setBinderInitialDraft({ ...inherited, ...saved });
                                        setClonedValues(undefined);
                                        setWizardMode('templates'); setSelectedTemplateId('antibody_denovo');
                                        setEngineChooserOpen(true);
                                    }}>Change generation engine</button>
                                    {nativeGenerationQuery.error && <p role="status" className="text-sm text-amber-500">{nativeGenerationQuery.error.message} Catalog controls remain available; the native inventory may contain additional settings.</p>}
                                    <NativeBinderGeneration key={`${selectedModelId}:${selectedModeId}`} model={selectedModelId as NativeBinderModel} mode={selectedModeId!}
                                        generationSlot={hasProteinBinderRound ? <BinderRoundSettings values={params} onChange={draft => setParams(previous => ({ ...previous, ...draft }))} /> : undefined}
                                        parameters={visibleParams} values={params} profile={nativeGenerationInventory ? { profile: nativeGenerationInventory.profile, assets: nativeGenerationInventory.assets } : undefined} nativeBehavior={nativeGenerationInventory?.native_behavior} onBrowse={setShowFileBrowser}
                                        onPatch={patch => setParams(previous => {
                                            const next = { ...previous, ...patch };
                                            binderNativeDrafts.current[`${selectedModelId}:${selectedModeId}`] = nativeBinderDraft(next, jobName);
                                            return next;
                                        })} />
                                </>}
                                {isCalibyNative && <CalibyNativeForm mode={selectedModeId!} parameters={visibleParams} values={params} onChange={updateParam} renderScalar={renderSequenceScalar} />}
                                {selectedModelId === 'protonpottsmpnn' && <ProtonPottsSettings parameters={visibleParams} values={params} onChange={updateParam} renderScalar={renderSequenceScalar} />}
                                {isLigandNative && <LigandMPNNDesignForm parameters={visibleParams} values={params} onChange={updateParam} renderScalar={renderSequenceScalar} />}
                                {selectedModelId === 'boltz_cp_experimental' && <aside className="text-xs text-slate-400">
                                    <p>{foldCpTopologyMeaning}</p>
                                    {(params.cp_topology ?? params.bcp_cp_topology) === '1d' && <p role="note" className="mt-2 text-amber-200">{foldCpConfidenceCaveat}</p>}
                                </aside>}
                                {/* Other models, including interface_context, retain their existing editor. */}
                                {!isNativeBinderGeneration && !isCalibyNative && !isLigandNative && selectedModelId !== 'protonpottsmpnn' && selectedMode && Object.keys(groupedParams).length > 0 && (
                                    <div className="space-y-6 pt-6 border-t border-slate-700/50">
                                        {/* Render groups in preferred order */}
                                        {['Inputs', 'General'].filter(g => groupedParams[g]).map(groupName => (
                                            <div key={groupName}>
                                                {groupName !== 'General' && (
                                                    <h3 className="text-sm font-semibold text-slate-300 mb-4 flex items-center gap-2">
                                                        <span className={`w-1 h-4 rounded-full ${groupName === 'Inputs' ? 'bg-emerald-500' : 'bg-blue-500'}`} />
                                                        {groupName}
                                                    </h3>
                                                )}
                                                <div className="grid grid-cols-1 md:grid-cols-2 gap-4">
                                                    {groupedParams[groupName].map((param: UntypedApiValue) => (
                                                        <ParamField key={param.name} param={param} params={params} updateParam={updateParam} setShowFileBrowser={setShowFileBrowser} setActiveSequenceField={setActiveSequenceField} setShowSequenceManager={setShowSequenceManager} setSequenceToSave={setSequenceToSave} ligandPresets={ligandPresets} />
                                                    ))}
                                                </div>
                                            </div>
                                        ))}

                                        {/* Advanced section - collapsible */}
                                        {groupedParams['Advanced'] && (
                                            <div className="border border-slate-700/50 rounded-lg overflow-hidden">
                                                <button
                                                    type="button"
                                                    onClick={() => setShowAdvanced(!showAdvanced)}
                                                    className="w-full flex items-center justify-between px-4 py-3 bg-slate-800/50 hover:bg-slate-800/70 transition-colors"
                                                >
                                                    <span className="text-sm font-medium text-slate-400 flex items-center gap-2">
                                                        <span className="w-1 h-4 rounded-full bg-slate-500" />
                                                        Advanced Settings
                                                    </span>
                                                    <span className="text-slate-500 text-xs">{showAdvanced ? '▲' : '▼'}</span>
                                                </button>
                                                {showAdvanced && (
                                                    <div className="p-4 grid grid-cols-1 md:grid-cols-2 gap-4">
                                                        {groupedParams['Advanced'].map((param: UntypedApiValue) => (
                                                            <ParamField key={param.name} param={param} params={params} updateParam={updateParam} setShowFileBrowser={setShowFileBrowser} setActiveSequenceField={setActiveSequenceField} setShowSequenceManager={setShowSequenceManager} setSequenceToSave={setSequenceToSave} ligandPresets={ligandPresets} />
                                                        ))}
                                                    </div>
                                                )}
                                            </div>
                                        )}
                                    </div>
                                )
                                }

                                {genericFampnnControl}
                                {genericFrustratometerControl}

                                {/* Ligand Selector for Complex Prediction mode in manual/advanced mode */}
                                {selectedModeId === 'complex' && (
                                    <div className="pt-6 border-t border-slate-700/50">
                                        <LigandSelector
                                            ligands={ligands}
                                            setLigands={setLigands}
                                            showCustomSmiles={true}
                                        />
                                    </div>
                                )}
                            </div>
                        </div>
                    </section>
                )}

                {isNativeBinderGeneration && <section aria-label="Native binder execution settings" className="space-y-4">
                    <ExecutionTargetPicker workflowRequest={workflowRequest} />
                    <ExecutionPolicyControl initialPolicy={initialReturnPolicy} />
                </section>}

                {/* Submit Button - Hide on workflow chooser landing and dedicated templates (they have their own) */}
                {!isDedicatedLauncherTemplate(selectedTemplateId) && !isChooserLanding && (
                    <div className="flex justify-end gap-3 pt-4 pb-12">
                        {/* Save as Template Button */}
                        {(isTemplateMode || (wizardMode === 'manual' && selectedModelId)) && (
                            <button
                                onClick={() => openTemplateManager({
                                    currentParams: isNativeBinderGeneration ? { ...nativeBinderDraft(templateManagerParams, jobName), execution_target_id: sessionStorage.getItem(EXECUTION_TARGET_STORAGE_KEY) || null, native_generation_authoring: true, binder_workflow_draft: binderDraftRef.current, binder_native_drafts: { ...binderNativeDrafts.current, [`${selectedModelId}:${selectedModeId}`]: nativeBinderDraft(params, jobName) } } : templateManagerParams,
                                    currentModelId: selectedModelId || templateDetail?.preset_params?.template_model_id || undefined,
                                    currentMode: selectedModeId || templateDetail?.preset_params?.template_mode_id || undefined,
                                    baseTemplateId: selectedTemplateId || undefined,
                                })}
                                className="inline-flex min-w-[12rem] items-center justify-center rounded-xl border border-slate-600 bg-slate-900/60 px-6 py-3.5 text-sm font-semibold text-slate-100 transition-all hover:bg-slate-800"
                            >
                                Template Manager
                            </button>
                        )}
                        <button
                            onClick={handleSubmit}
                            disabled={!isReady || submitMutation.isPending}
                            title={!isReady ? launchBlockedReason : undefined}
                            className={`inline-flex min-w-[12rem] items-center justify-center rounded-xl border px-6 py-3.5 text-sm font-semibold transition-all ${isReady
                                ? 'border-blue-500/40 bg-blue-500/15 text-blue-200 hover:bg-blue-500/20'
                                : 'border-slate-700 bg-slate-900/60 text-slate-500 cursor-not-allowed'
                                }`}
                        >
                            {submitMutation.isPending ? 'Launching Job...' : 'Launch Experiment'}
                        </button>
                        {!isReady && launchBlockedReason && selectedTemplateId && (
                            <div className="self-center text-xs text-slate-500">{launchBlockedReason}</div>
                        )}
                    </div>
                )}
            </main>
            </div>

            {/* Loading Overlay for Batch Submission */}
            {submitMutation.isPending && selectedTemplateId === 'mutagenesis' && (
                <div className="fixed inset-0 bg-black/80 backdrop-blur-sm z-[100] flex items-center justify-center">
                    <div className="bg-slate-900 border border-slate-700 p-8 rounded-2xl shadow-2xl flex flex-col items-center">
                        <div className="w-16 h-16 border-4 border-accent/30 border-t-accent rounded-full animate-spin mb-4" />
                        <h3 className="text-xl font-bold text-white mb-2">Submitting Batch Jobs...</h3>
                        <p className="text-slate-400">Please wait while we launch your variant library.</p>
                    </div>
                </div>
            )}

            {/* File Browser Modal */}
            {showFileBrowser && (
                <FileBrowser
                    onSelect={(path) => {
                        updateParam(showFileBrowser, path);
                        setShowFileBrowser(null);
                    }}
                    onCancel={() => setShowFileBrowser(null)}
                />
            )}

            {/* Sequence Manager Modal */}
            <SequenceManagerModal
                isOpen={showSequenceManager}
                onClose={() => {
                    setShowSequenceManager(false);
                    setSequenceToSave(null);
                }}
                onSelect={(seq) => {
                    // Load selected sequence into the current sequence param
                    updateParam(activeSequenceField, seq.sequence);
                    if (seq.name && activeSequenceField === 'sequence') updateParam('sequence_name', seq.name);
                }}
                initialSequence={sequenceToSave?.sequence || ''}
                initialName={sequenceToSave?.name || ''}
            />

            {/* Template Manager Modal */}
            <TemplateManagerModal
                isOpen={showTemplateManager}
                onClose={() => {
                    setShowTemplateManager(false);
                    setTemplateManagerContext({});
                }}
                onSelect={routeUserTemplate}
                currentParams={templateManagerContext.currentParams}
                currentModelId={templateManagerContext.currentModelId}
                currentMode={templateManagerContext.currentMode}
                baseTemplateId={templateManagerContext.baseTemplateId}
            />
        </div>
        </Suspense>
    );
}
