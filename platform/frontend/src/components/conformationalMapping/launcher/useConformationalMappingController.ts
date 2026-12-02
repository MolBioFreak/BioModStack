import { useEffect, useMemo, useRef, useState } from 'react';
import { useMutation, useQuery } from '@tanstack/react-query';
import { useNavigate } from 'react-router-dom';
import {
    cmApiError,
    cmSourceContentUrl,
    inspectCmFrustratometerSource,
    submitCmRequest,
    type CmBackend,
    type CmTask,
} from '../conformationalMappingApi';
import { completeCurrentLaunchContext, EXECUTION_TARGET_STORAGE_KEY } from '../../../lib/api';
import {
    normalizeResultPolicy,
    setDraftExecutionPolicy,
    submissionExecutionPolicy,
    type ExecutionPolicy,
} from '../../../lib/executionPolicy';
import { useModelIntegrationConfig } from '../../ModelIntegrationControl';
import type { FrustratometerSettings } from '../../../lib/frustratometerApi';
import { serializeConformationalMappingTemplateDraft } from '../../jobSubmissionTemplateState';
import {
    asObject,
    backendDisplayLabel,
    cmCoordinateCardinality,
    enforceCmFrustratometerSettings,
    formatSelectedInputContext,
    hasSelectedInputContextValue,
    identityStringArray,
    integerList,
    parseBioEmu2Contacts,
    sourceIdentityContext,
} from './helpers';
import { hydrateState } from './hydrateState';
import { buildCmSubmitPayload, buildLauncherSummaries, validateLauncherState } from './payloadAndValidation';
import {
    DEFAULT_BIOEMU2_SAMPLES,
    DEFAULT_BIOEMU2_SEEDS,
    DEFAULT_STATE,
    STATE_KEY,
    type BioEmu2ContactDraft,
    type ConformationalMappingLauncherProps,
    type LauncherState,
} from './types';
import { useCmSourceBrowser } from './useCmSourceBrowser';

interface CmPlacementState {
    execution_target_id: string | null;
    execution_policy: ExecutionPolicy;
}

const extractInitialCmPlacement = (initialValues?: Record<string, unknown>): {
    hasTarget: boolean;
    execution_target_id: string | null;
    hasPolicy: boolean;
    execution_policy: ExecutionPolicy;
} => {
    const requestObj = asObject(initialValues?.request);
    const rootObj = asObject(initialValues);
    const targetSource = requestObj && Object.prototype.hasOwnProperty.call(requestObj, 'execution_target_id')
        ? requestObj
        : rootObj && Object.prototype.hasOwnProperty.call(rootObj, 'execution_target_id')
            ? rootObj
            : null;
    const policySource = requestObj && asObject(requestObj.execution_policy)
        ? asObject(requestObj.execution_policy)
        : rootObj && asObject(rootObj.execution_policy)
            ? asObject(rootObj.execution_policy)
            : null;
    const rawTarget = targetSource?.execution_target_id;
    return {
        hasTarget: targetSource !== null,
        execution_target_id: typeof rawTarget === 'string' && rawTarget.trim() ? rawTarget.trim() : null,
        hasPolicy: policySource !== null,
        execution_policy: {
            remote_result_policy: normalizeResultPolicy(policySource?.remote_result_policy),
        },
    };
};

const readSessionExecutionTarget = (): string | null => {
    if (typeof window === 'undefined') return null;
    const raw = window.sessionStorage.getItem(EXECUTION_TARGET_STORAGE_KEY);
    return raw && raw.trim() ? raw.trim() : null;
};

export function useConformationalMappingController({
    initialValues,
    initialValuesSource,
    onDraftChange,
    services,
}: ConformationalMappingLauncherProps) {
    const navigate = useNavigate();
    const [form, setForm] = useState<LauncherState>(() => hydrateState(initialValues, initialValuesSource));
    const [initialPlacement] = useState(() => extractInitialCmPlacement(initialValues));
    const [placement, setPlacement] = useState<CmPlacementState>(() => ({
        execution_target_id: initialPlacement.hasTarget
            ? initialPlacement.execution_target_id
            : readSessionExecutionTarget(),
        execution_policy: initialPlacement.hasPolicy
            ? initialPlacement.execution_policy
            : submissionExecutionPolicy(),
    }));
    const [frustratometerSelectionSourceId, setFrustratometerSelectionSourceId] = useState('');
    const frustratometerIntegrationQuery = useModelIntegrationConfig(
        'pytorch_frustratometer', services?.loadFrustratometerIntegration,
    );
    const configuredFrustratometerWorkflow = frustratometerIntegrationQuery.data?.workflows?.conformational_mapping;
    const frustratometerConfigurationReady = Boolean(
        !frustratometerIntegrationQuery.isPending
        && !frustratometerIntegrationQuery.isFetching
        && !frustratometerIntegrationQuery.isError
        && configuredFrustratometerWorkflow,
    );
    const [idempotencyKey, setIdempotencyKey] = useState(() => crypto.randomUUID());
    const [error, setError] = useState<string | null>(
        typeof initialValues?.cm_clone_error === 'string' && initialValues.cm_clone_error.trim()
            ? initialValues.cm_clone_error
            : null,
    );

    const update = <K extends keyof LauncherState>(key: K, value: LauncherState[K]) =>
        setForm((current) => ({ ...current, [key]: value }));
    useEffect(() => {
        if (onDraftChange) return;
        sessionStorage.setItem(STATE_KEY, JSON.stringify(form));
    }, [form, onDraftChange]);
    useEffect(() => {
        if (initialPlacement.hasTarget && typeof window !== 'undefined') {
            if (initialPlacement.execution_target_id) {
                window.sessionStorage.setItem(EXECUTION_TARGET_STORAGE_KEY, initialPlacement.execution_target_id);
            } else {
                window.sessionStorage.removeItem(EXECUTION_TARGET_STORAGE_KEY);
            }
            window.dispatchEvent(new Event('bms:execution-target-change'));
        }
        if (initialPlacement.hasPolicy) {
            setDraftExecutionPolicy(initialPlacement.execution_policy);
        }
    }, [initialPlacement]);
    useEffect(() => {
        if (typeof window === 'undefined') return;
        const onTargetChange = () => setPlacement((current) => ({
            ...current,
            execution_target_id: readSessionExecutionTarget(),
        }));
        const onPolicyChange = () => setPlacement((current) => ({
            ...current,
            execution_policy: submissionExecutionPolicy(),
        }));
        window.addEventListener('bms:execution-target-change', onTargetChange);
        window.addEventListener('bms:execution-policy-change', onPolicyChange);
        return () => {
            window.removeEventListener('bms:execution-target-change', onTargetChange);
            window.removeEventListener('bms:execution-policy-change', onPolicyChange);
        };
    }, []);

    const sourceBrowser = useCmSourceBrowser({ form, setForm, update, setError, services });
    const { exactSources, sourceRegistry, structureSources, localPreviewUrl, setSourceKind } = sourceBrowser;

    const selectedSnapshot = exactSources.find((source) => source.source_id === form.snapshotId && source.source_kind === 'complex_snapshot');
    const isComplexSnapshotBackend = form.backend === 'protenix_v2_ensemble' || form.backend === 'opendde_v2_ensemble' || form.backend === 'bioemu2_ensemble';
    const frustratometerRequestedSourceId = isComplexSnapshotBackend
        ? form.snapshotId
        : form.backend === 'confornets'
            ? form.sequenceId
            : form.importIds[0] || '';
    const selectedSource = exactSources.find((source) => source.source_id === frustratometerRequestedSourceId && (
        (isComplexSnapshotBackend && source.source_kind === 'complex_snapshot')
        || (form.backend === 'confornets' && source.source_kind === 'protein_sequence')
        || (form.backend === 'external_import' && ['structure_upload', 'structure_artifact'].includes(source.source_kind))
    ));
    const frustratometerInspectionSourceId = selectedSource
        && ['complex_snapshot', 'protein_sequence', 'structure_upload', 'structure_artifact'].includes(selectedSource.source_kind)
        ? selectedSource.source_id : '';
    const frustratometerSourceInspection = useQuery({
        queryKey: ['cm-frustratometer-source-inspection', frustratometerInspectionSourceId],
        queryFn: () => (services?.inspectFrustratometerSource || inspectCmFrustratometerSource)(frustratometerInspectionSourceId),
        enabled: Boolean(form.frustratometerEnabled && frustratometerInspectionSourceId),
        retry: false,
    });
    const frustratometerInspectionReady = Boolean(
        frustratometerRequestedSourceId
        && frustratometerInspectionSourceId === frustratometerRequestedSourceId
        && !frustratometerSourceInspection.isFetching
        && !frustratometerSourceInspection.isError
        && frustratometerSourceInspection.data,
    );
    const previousFrustratometerSourceId = useRef(frustratometerRequestedSourceId);
    useEffect(() => {
        if (previousFrustratometerSourceId.current === frustratometerRequestedSourceId) return;
        previousFrustratometerSourceId.current = frustratometerRequestedSourceId;
        setFrustratometerSelectionSourceId('');
        setForm((current) => {
            if (!current.frustratometerSettings.chains || current.frustratometerSettings.chains.length === 0) return current;
            return {
                ...current,
                frustratometerSettings: enforceCmFrustratometerSettings({ ...current.frustratometerSettings, chains: null }),
            };
        });
    }, [frustratometerRequestedSourceId]);
    const updateFrustratometerSettings = (settings: FrustratometerSettings) => {
        const enforced = enforceCmFrustratometerSettings(settings);
        const chainsChanged = JSON.stringify(enforced.chains) !== JSON.stringify(form.frustratometerSettings.chains);
        setForm((current) => ({ ...current, frustratometerSettings: enforced }));
        setFrustratometerSelectionSourceId((current) => {
            if (!enforced.chains || enforced.chains.length === 0) return '';
            if (current && current === frustratometerRequestedSourceId) return current;
            return frustratometerInspectionReady && chainsChanged ? frustratometerRequestedSourceId : '';
        });
    };

    const selectedInputIdentity = useMemo(() => selectedSource ? sourceIdentityContext(selectedSource) : null, [selectedSource]);
    const selectedCheckpoint = exactSources.find((source) => source.source_id === form.checkpointId && source.source_kind === 'confornets_checkpoint' && source.managed_checkpoint === true);
    const selectedConfig = exactSources.find((source) => source.source_id === form.configId && source.source_kind === 'confornets_config');
    const selectedTransfer = exactSources.find((source) => source.source_id === form.transferId && source.source_kind === 'confornets_state');
    const referenceSources = form.referenceIds.flatMap((id) => {
        const source = exactSources.find((candidate) => candidate.source_id === id);
        return source && ['structure_upload', 'structure_artifact'].includes(source.source_kind) ? [source] : [];
    });
    const availableChainIds = useMemo(() => {
        if (form.backend === 'confornets') {
            return selectedSource?.submission_policy?.chain_id ? [selectedSource.submission_policy.chain_id] : [];
        }
        return identityStringArray(selectedInputIdentity?.chains);
    }, [form.backend, selectedInputIdentity?.chains, selectedSource?.submission_policy?.chain_id]);
    const inspectedChains = useMemo(() => {
        const data = frustratometerInspectionReady ? frustratometerSourceInspection.data : null;
        if (!data) return availableChainIds;
        const fromInspection = Array.from(new Set(
            data.protein_entities
                .map((entity) => entity.auth_asym_id || entity.label_asym_id || entity.pdb_chain_id || entity.entity_instance_id)
                .filter((value): value is string => Boolean(value && value.trim())),
        ));
        return fromInspection.length > 0 ? fromInspection : availableChainIds;
    }, [availableChainIds, frustratometerInspectionReady, frustratometerSourceInspection.data]);

    const seedValues = useMemo(() => integerList(form.seeds), [form.seeds]);
    const stepValues = useMemo(() => integerList(form.savedSteps), [form.savedSteps]);
    const snapshotTargetIds = useMemo(
        () => Array.isArray(selectedSnapshot?.metadata.target_ids)
            ? selectedSnapshot.metadata.target_ids.filter((item): item is string => typeof item === 'string') : [],
        [selectedSnapshot?.metadata.target_ids],
    );
    const candidatePoolCount = cmCoordinateCardinality({
        backend: form.backend, task: form.task,
        targetCount: Math.max(snapshotTargetIds.length, selectedSnapshot ? 1 : 0),
        seedCount: seedValues?.length || 0, samples: form.samples,
        referenceCount: form.referenceIds.length, runs: form.runs,
        savedStepCount: stepValues?.length || 0, networkCount: form.networks, importCount: form.importIds.length,
        bioemu2SamplingKind: form.bioemu2SamplingKind, bioemu2PropagationMode: form.bioemu2PropagationMode,
        bioemu2X0Count: form.bioemu2X0Ids.length, bioemu2RolloutSteps: form.bioemu2RolloutSteps,
    });
    const expectedCount = form.backend === 'confornets' && form.task === 'diversity'
        ? (form.outputCount ?? candidatePoolCount) : candidatePoolCount;
    const selectedInputBytes = form.backend === 'external_import'
        ? form.importIds.reduce((total, id) => total + (sourceRegistry.find((source) => source.source_id === id)?.bytes || 0), 0)
        : selectedSnapshot?.bytes || 0;
    const planningMiBPerCandidate = (form.backend === 'protenix_v2_ensemble' || form.backend === 'opendde_v2_ensemble') ? 80 : form.backend === 'bioemu2_ensemble' ? 40 : form.backend === 'confornets' ? 45 : 24;
    const parsedBioEmu2Contacts = useMemo(() => parseBioEmu2Contacts(form.bioemu2Contacts), [form.bioemu2Contacts]);
    const estimatedStorageGiB = (selectedInputBytes + expectedCount * planningMiBPerCandidate * 1024 * 1024) / (1024 ** 3);

    const validationErrors = useMemo(() => validateLauncherState({
        form, frustratometerConfigurationReady, frustratometerRequestedSourceId, frustratometerSelectionSourceId,
        frustratometerInspectionReady, seedValues, stepValues, selectedSnapshot, snapshotTargetIds,
        structureSources, parsedBioEmu2ContactsErrors: parsedBioEmu2Contacts.errors, selectedSource,
        selectedCheckpoint, selectedConfig, selectedTransfer, referenceSourcesCount: referenceSources.length,
        candidatePoolCount, expectedCount,
    }), [candidatePoolCount, expectedCount, form, frustratometerConfigurationReady, frustratometerInspectionReady,
        frustratometerRequestedSourceId, frustratometerSelectionSourceId, parsedBioEmu2Contacts.errors, referenceSources.length, seedValues,
        selectedCheckpoint, selectedConfig, selectedSnapshot, selectedSource, selectedTransfer, snapshotTargetIds, stepValues, structureSources]);

    const buildPayload = (requireValid = true) => ({
        ...buildCmSubmitPayload({
            form, idempotencyKey, validationErrors, seedValues, stepValues,
            parsedBioEmu2Contacts: parsedBioEmu2Contacts.contacts, candidatePoolCount, requireValid,
        }),
        execution_target_id: placement.execution_target_id,
        execution_policy: placement.execution_policy,
    });
    const effectivePayload = validationErrors.length === 0 ? buildPayload() : null;
    const projectDraftJson = JSON.stringify({
        backend: form.backend,
        request: serializeConformationalMappingTemplateDraft(form.backend, buildPayload(false) as unknown as Record<string, unknown>),
    });
    useEffect(() => {
        onDraftChange?.(JSON.parse(projectDraftJson) as Record<string, unknown>);
    }, [onDraftChange, projectDraftJson]);

    const { scientificSummary, expectedOutputsSummary } = buildLauncherSummaries({
        effectivePayload, selectedSource, selectedCheckpoint, selectedConfig, structureSources, sourceRegistry, candidatePoolCount,
    });

    const submit = useMutation({
        mutationFn: async () => (services?.submitRequest || submitCmRequest)(buildPayload()),
        onSuccess: async (receipt) => {
            setIdempotencyKey(crypto.randomUUID());
            const returnUri = await completeCurrentLaunchContext(receipt);
            navigate(returnUri ?? `/designs/${receipt.request_id}`, { state: { cmSubmissionReceipt: receipt } });
        },
        onError: (value) => setError(cmApiError(value, 'Conformational-mapping submission failed.')),
    });

    const taskChanged = (task: CmTask) => setForm((current) => ({
        ...current, task,
        referenceIds: task === 'mse' ? current.referenceIds : [],
        transferId: task === 'transfer' ? current.transferId : '',
        networks: task === 'diversity' ? Math.max(2, current.networks) : 1,
        runs: task === 'transfer' ? 1 : current.runs,
        savedSteps: task === 'transfer' ? '0' : task === 'mse' ? String(current.maxSteps) : current.savedSteps,
    }));
    const backendChanged = (backend: CmBackend) => {
        setForm((current) => {
            const enteringBioEmu2 = backend === 'bioemu2_ensemble' && current.backend !== 'bioemu2_ensemble';
            const leavingBioEmu2Defaults = current.backend === 'bioemu2_ensemble' && backend !== 'bioemu2_ensemble'
                && current.seeds === DEFAULT_BIOEMU2_SEEDS && current.samples === DEFAULT_BIOEMU2_SAMPLES;
            const nextSeeds = enteringBioEmu2 ? DEFAULT_BIOEMU2_SEEDS
                : backend === 'confornets' ? String(integerList(leavingBioEmu2Defaults ? DEFAULT_STATE.seeds : current.seeds)?.[0] ?? 101)
                    : leavingBioEmu2Defaults ? DEFAULT_STATE.seeds : current.seeds;
            const nextSamples = enteringBioEmu2 ? DEFAULT_BIOEMU2_SAMPLES : leavingBioEmu2Defaults ? DEFAULT_STATE.samples : current.samples;
            return {
                ...current, backend, referenceBackend: backend, seeds: nextSeeds, samples: nextSamples,
                referenceOrderedSeed: enteringBioEmu2 ? 42 : current.referenceOrderedSeed,
            };
        });
        setSourceKind(backend === 'protenix_v2_ensemble' || backend === 'opendde_v2_ensemble' || backend === 'bioemu2_ensemble' ? 'complex_snapshot' : backend === 'confornets' ? 'protein_sequence' : 'structure_upload');
    };
    const addBioEmu2Contact = () => {
        const defaultChainA = availableChainIds[0] || 'A';
        const defaultChainB = availableChainIds[1] || defaultChainA;
        setForm((current) => ({
            ...current,
            bioemu2Contacts: [
                ...current.bioemu2Contacts,
                { id: crypto.randomUUID(), chain_a: defaultChainA, residue_a: '1', chain_b: defaultChainB, residue_b: '2', max_distance_angstrom: '8', min_distance_angstrom: '' },
            ],
        }));
    };
    const updateBioEmu2Contact = (id: string, field: keyof Omit<BioEmu2ContactDraft, 'id'>, value: string) =>
        setForm((current) => ({ ...current, bioemu2Contacts: current.bioemu2Contacts.map((row) => row.id === id ? { ...row, [field]: value } : row) }));
    const removeBioEmu2Contact = (id: string) =>
        setForm((current) => ({ ...current, bioemu2Contacts: current.bioemu2Contacts.filter((row) => row.id !== id) }));

    const planningWarning = expectedCount > 100 || estimatedStorageGiB > 10;
    const sourcePreviewUrl = localPreviewUrl || (
        selectedSource && ['structure_upload', 'structure_artifact'].includes(selectedSource.source_kind)
            ? cmSourceContentUrl(selectedSource.source_id) : null
    );
    const selectedSourceId = selectedSource?.source_id || '';
    const backendLabel = backendDisplayLabel(form.backend);
    const selectedInputContext = formatSelectedInputContext(selectedInputIdentity);
    const hasSelectedInputContext = hasSelectedInputContextValue(selectedInputIdentity);

    return {
        form, setForm, update, error, setError, ...sourceBrowser,
        frustratometerConfigurationReady, frustratometerInspectionSourceId, frustratometerSourceInspection,
        updateFrustratometerSettings, selectedSource, selectedSourceId, availableChainIds, inspectedChains,
        candidatePoolCount, expectedCount, estimatedStorageGiB, validationErrors, effectivePayload,
        scientificSummary, expectedOutputsSummary, submit, taskChanged, backendChanged,
        addBioEmu2Contact, updateBioEmu2Contact, removeBioEmu2Contact, planningWarning,
        bioemu2ContactErrors: parsedBioEmu2Contacts.errors, bioemu2ContactRowErrors: parsedBioEmu2Contacts.rowErrors,
        placement, sourcePreviewUrl, backendLabel, selectedInputContext, hasSelectedInputContext,
    };
}
