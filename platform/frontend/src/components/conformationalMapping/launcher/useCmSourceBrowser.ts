import { useEffect, useMemo, useState, type Dispatch, type KeyboardEvent as ReactKeyboardEvent, type SetStateAction } from 'react';
import { useMutation, useQueries, useQuery, useQueryClient } from '@tanstack/react-query';
import {
    cmApiError,
    getCmSource,
    listCmReusableRuns,
    listCmSourcePage,
    registerCmRcsbSelection,
    registerCmRunArtifact,
    registerCmSource,
    searchCmRcsb,
    type CmRcsbEntry,
    type CmRcsbSearchResponse,
    type CmRcsbSelection,
    type CmReusableRun,
    type CmSource,
    type CmSourceKind,
} from '../conformationalMappingApi';
import { sourceIdentityContext } from './helpers';
import {
    SOURCE_KINDS,
    SOURCE_TABS,
    type ConformationalMappingLauncherProps,
    type LauncherState,
    type SourceTab,
} from './types';

interface UseCmSourceBrowserInput {
    form: LauncherState;
    setForm: Dispatch<SetStateAction<LauncherState>>;
    update: <K extends keyof LauncherState>(key: K, value: LauncherState[K]) => void;
    setError: (error: string | null) => void;
    services?: ConformationalMappingLauncherProps['services'];
}

export function useCmSourceBrowser({ form, setForm, update, setError, services }: UseCmSourceBrowserInput) {
    const queryClient = useQueryClient();
    const [activeSourceTab, setActiveSourceTab] = useState<SourceTab>('upload');
    const [sourceKind, setSourceKind] = useState<CmSourceKind>('complex_snapshot');
    const [sourceFile, setSourceFile] = useState<File | null>(null);
    const [localPreviewUrl, setLocalPreviewUrl] = useState<string | null>(null);
    const [sourceTargetId, setSourceTargetId] = useState('');
    const [sourceState, setSourceState] = useState('reference');
    const [transferKind, setTransferKind] = useState<'confornet_state' | 'mse_state'>('confornet_state');
    const [sourceTestCases, setSourceTestCases] = useState('');
    const [snapshotEditor, setSnapshotEditor] = useState('');
    const [pastedSequence, setPastedSequence] = useState('');
    const [rcsbQuery, setRcsbQuery] = useState('');
    const [rcsbSearchResults, setRcsbSearchResults] = useState<CmRcsbSearchResponse | null>(null);
    const [selectedRcsbEntry, setSelectedRcsbEntry] = useState<CmRcsbEntry | null>(null);
    const [rcsbModelId, setRcsbModelId] = useState('');
    const [rcsbSampleId, setRcsbSampleId] = useState('');
    const [rcsbChainId, setRcsbChainId] = useState('');
    const [rcsbEntityId, setRcsbEntityId] = useState('');
    const [registeredSources, setRegisteredSources] = useState<CmSource[]>([]);
    const [inspectedSourceId, setInspectedSourceId] = useState('');
    const [sourceSearch, setSourceSearch] = useState('');
    const [sourceFilter, setSourceFilter] = useState<CmSourceKind | ''>('');
    const [sourceCursors, setSourceCursors] = useState<string[]>([]);
    const [sourceNotice, setSourceNotice] = useState<string | null>(null);

    const isBioEmu2Propagation = form.backend === 'bioemu2_ensemble' && form.bioemu2SamplingKind === 'propagation';
    const requiresComplexSnapshotOnly = form.backend === 'protenix_v2_ensemble'
        || form.backend === 'opendde_v2_ensemble'
        || (form.backend === 'bioemu2_ensemble' && form.bioemu2SamplingKind !== 'propagation');
    useEffect(() => { setSourceNotice(null); }, [form.backend, form.bioemu2SamplingKind, activeSourceTab]);

    useEffect(() => {
        if (form.backend !== 'external_import' || !sourceFile || sourceKind !== 'structure_upload') {
            setLocalPreviewUrl(null);
            return;
        }
        const url = URL.createObjectURL(sourceFile);
        setLocalPreviewUrl(url);
        return () => URL.revokeObjectURL(url);
    }, [form.backend, sourceFile, sourceKind]);

    const pageQuery = { search: sourceSearch, source_kind: sourceFilter || undefined, after: sourceCursors.at(-1) };
    const sources = useQuery({
        queryKey: ['cm-sources', pageQuery],
        queryFn: async () => services?.listSources
            ? { sources: await services.listSources(), next_cursor: null, managed_source: null }
            : (services?.listSourcePage || listCmSourcePage)(pageQuery),
    });
    const demandedIds = Array.from(new Set([
        inspectedSourceId, form.snapshotId, form.sequenceId, form.checkpointId, form.configId, form.transferId,
        ...form.importIds, ...form.referenceIds, ...form.bioemu2X0Ids, sources.data?.managed_source?.source_id || '',
    ].filter(Boolean)));
    const sourceDetails = useQueries({
        queries: demandedIds.map((id) => ({
            queryKey: ['cm-source-detail', id],
            queryFn: () => (services?.getSource || getCmSource)(id),
            enabled: !services?.listSources && !registeredSources.some((source) => source.source_id === id),
            retry: false,
        })),
    });
    const sourceRegistry: CmSource[] = Array.from(new Map([
        ...(sources.data?.sources || []),
        ...(sources.data?.managed_source ? [sources.data.managed_source] : []),
        ...sourceDetails.flatMap((detail) => detail.data ? [detail.data] : []),
        ...registeredSources,
    ].map((source) => [source.source_id, source])).values());
    const byKind = (kind: CmSourceKind) => sourceRegistry.filter((source) => source.source_kind === kind);
    const reusableRuns = useQuery({
        queryKey: ['cm-reusable-runs'],
        queryFn: services?.listReusableRuns || listCmReusableRuns,
        enabled: activeSourceTab === 'runs',
        retry: false,
    });
    const structureSources = useMemo(
        () => sourceRegistry.filter((source) => ['structure_upload', 'structure_artifact'].includes(source.source_kind) && source.format === 'mmcif'),
        [sourceRegistry],
    );
    useEffect(() => {
        const checkpoints = sources.data?.managed_source ? [sources.data.managed_source]
            : (sources.data?.sources || []).filter((source) => source.source_kind === 'confornets_checkpoint' && source.managed_checkpoint);
        if (checkpoints.length !== 1) return;
        setForm((current) => current.checkpointId ? current : { ...current, checkpointId: checkpoints[0].source_id });
    }, [sources.data, form.checkpointId, setForm]);
    const missingIdsKey = demandedIds.filter((_, index) => {
        const detailError = sourceDetails[index].error as { response?: { status?: number } } | null;
        return detailError?.response?.status === 404;
    }).join('\0');
    useEffect(() => {
        if (!missingIdsKey) return;
        const missing = new Set(missingIdsKey.split('\0'));
        setForm((current) => ({
            ...current,
            snapshotId: missing.has(current.snapshotId) ? '' : current.snapshotId,
            sequenceId: missing.has(current.sequenceId) ? '' : current.sequenceId,
            checkpointId: missing.has(current.checkpointId) ? '' : current.checkpointId,
            configId: missing.has(current.configId) ? '' : current.configId,
            transferId: missing.has(current.transferId) ? '' : current.transferId,
            importIds: current.importIds.filter((id) => !missing.has(id)),
            referenceIds: current.referenceIds.filter((id) => !missing.has(id)),
            bioemu2X0Ids: current.bioemu2X0Ids.filter((id) => !missing.has(id)),
        }));
    }, [missingIdsKey, setForm]);

    const exactSources = sourceRegistry.filter((source) => !source.summary);
    const inspectedSource = exactSources.find((source) => source.source_id === inspectedSourceId);

    const compatibleSources = useMemo(() => sourceRegistry.filter((source) => {
        if (isBioEmu2Propagation) {
            return source.source_kind === 'complex_snapshot'
                || (['structure_upload', 'structure_artifact'].includes(source.source_kind) && source.format === 'mmcif');
        }
        if (form.backend === 'protenix_v2_ensemble' || form.backend === 'opendde_v2_ensemble' || form.backend === 'bioemu2_ensemble') return source.source_kind === 'complex_snapshot';
        if (form.backend === 'confornets') return source.source_kind === 'protein_sequence';
        return ['structure_upload', 'structure_artifact'].includes(source.source_kind) && source.format === 'mmcif';
    }), [form.backend, isBioEmu2Propagation, sourceRegistry]);
    const tabSources = useMemo(() => compatibleSources.filter((source) => {
        if (activeSourceTab === 'runs') return source.source_kind === 'structure_artifact';
        if (activeSourceTab === 'rcsb') {
            if (source.summary) return Boolean(source.rcsb_source);
            const identity = sourceIdentityContext(source);
            return source.authority_receipt?.authority_kind === 'rcsb_download'
                && identity?.provider === 'RCSB'
                && typeof identity.accession === 'string';
        }
        if (activeSourceTab === 'cached') return source.summary || sourceIdentityContext(source) !== null;
        return false;
    }), [activeSourceTab, compatibleSources]);

    const appendBioEmu2X0IfNeeded = (source: CmSource) => {
        if (isBioEmu2Propagation && ['structure_upload', 'structure_artifact'].includes(source.source_kind) && source.format === 'mmcif') {
            setForm((current) => ({
                ...current,
                bioemu2X0Ids: current.bioemu2X0Ids.includes(source.source_id)
                    ? current.bioemu2X0Ids : [...current.bioemu2X0Ids, source.source_id].slice(0, 64),
            }));
        }
    };
    const isSourceSelected = (source: CmSource): boolean => {
        if (source.source_kind === 'complex_snapshot') return form.snapshotId === source.source_id;
        if (source.source_kind === 'protein_sequence') return form.sequenceId === source.source_id;
        if (isBioEmu2Propagation && ['structure_upload', 'structure_artifact'].includes(source.source_kind)) {
            return form.bioemu2X0Ids.includes(source.source_id);
        }
        if (form.backend === 'external_import') return form.importIds.includes(source.source_id);
        if (form.backend === 'confornets' && form.task === 'mse') return form.referenceIds.includes(source.source_id);
        return false;
    };
    const selectSource = (source: CmSource) => {
        setSourceFile(null);
        setSourceNotice(null);
        setForm((current) => {
            const isMmcifStructure = ['structure_upload', 'structure_artifact'].includes(source.source_kind) && source.format === 'mmcif';
            const shouldAddX0 = current.backend === 'bioemu2_ensemble' && current.bioemu2SamplingKind === 'propagation' && isMmcifStructure;
            return {
                ...current,
                snapshotId: source.source_kind === 'complex_snapshot' ? source.source_id : current.snapshotId,
                sequenceId: source.source_kind === 'protein_sequence' ? source.source_id : current.sequenceId,
                importIds: current.backend === 'external_import' && ['structure_upload', 'structure_artifact'].includes(source.source_kind)
                    ? [source.source_id]
                    : current.importIds,
                bioemu2X0Ids: shouldAddX0 && !current.bioemu2X0Ids.includes(source.source_id)
                    ? [...current.bioemu2X0Ids, source.source_id].slice(0, 64) : current.bioemu2X0Ids,
            };
        });
    };
    const register = useMutation({
        mutationFn: async ({ file, kind }: { file: File; kind: CmSourceKind }) => (services?.registerSource || registerCmSource)(kind, file, {
            name: file.name,
            ...(sourceTargetId.trim() ? { target_id: sourceTargetId.trim() } : {}),
            ...(kind === 'structure_upload' || kind === 'structure_artifact' ? { state: sourceState.trim() || 'reference' } : {}),
            ...(kind === 'confornets_state' ? { kind: transferKind, source_test_cases: sourceTestCases.trim() } : {}),
        }),
        onSuccess: async (source) => {
            setError(null); setSourceFile(null);
            setRegisteredSources((current) => [...current.filter((item) => item.source_id !== source.source_id), source]);
            if (source.source_kind === 'complex_snapshot') update('snapshotId', source.source_id);
            if (source.source_kind === 'protein_sequence') update('sequenceId', source.source_id);
            appendBioEmu2X0IfNeeded(source);
            await queryClient.invalidateQueries({ queryKey: ['cm-sources'] });
        },
        onError: (value) => setError(cmApiError(value, 'Source registration failed.')),
    });
    const registerRunArtifactMutation = useMutation({
        mutationFn: async ({ run, artifact }: { run: CmReusableRun; artifact: CmReusableRun['artifacts'][number] }) => {
            const runId = run.request_id || run.run_id;
            if (!runId) throw new Error('The reusable run has no request identity.');
            return (services?.registerRunArtifact || registerCmRunArtifact)(runId, artifact.artifact_id);
        },
        onSuccess: async (source) => {
            setError(null);
            setRegisteredSources((current) => [...current.filter((item) => item.source_id !== source.source_id), source]);
            if (form.backend === 'external_import') update('importIds', [source.source_id]);
            if (form.backend === 'confornets' && form.task === 'mse') update('referenceIds', [source.source_id]);
            appendBioEmu2X0IfNeeded(source);
            if (requiresComplexSnapshotOnly) {
                setSourceNotice(`Registered mmCIF ${source.source_id}, but this equilibrium/complex workflow requires a complete-complex snapshot JSON; the mmCIF was not selected as the complex snapshot.`);
            } else {
                setSourceNotice(null);
            }
            await queryClient.invalidateQueries({ queryKey: ['cm-sources'] });
        },
        onError: (value) => setError(cmApiError(value, 'Run artifact registration failed.')),
    });
    const searchRcsbMutation = useMutation({
        mutationFn: () => {
            const query = rcsbQuery.trim();
            if (query.length < 2) throw new Error('Enter at least two characters for an RCSB search.');
            return (services?.searchRcsb || searchCmRcsb)(query);
        },
        onSuccess: (response) => { setRcsbSearchResults(response); setSelectedRcsbEntry(null); setError(null); },
        onError: (value) => setError(cmApiError(value, 'RCSB search failed.')),
    });
    const registerRcsbSelectionMutation = useMutation({
        mutationFn: () => {
            if (!selectedRcsbEntry) throw new Error('Select an RCSB entry before registration.');
            const selection: CmRcsbSelection = {
                accession: selectedRcsbEntry.accession,
                ...(rcsbModelId ? { model_id: rcsbModelId } : {}),
                ...(rcsbSampleId ? { sample_id: rcsbSampleId } : {}),
                ...(rcsbChainId ? { chain_ids: [rcsbChainId] } : {}),
                ...(rcsbEntityId ? { entity_ids: [rcsbEntityId] } : {}),
            };
            return (services?.registerRcsb || registerCmRcsbSelection)(selection);
        },
        onSuccess: async (source) => {
            setError(null);
            setRegisteredSources((current) => [...current.filter((item) => item.source_id !== source.source_id), source]);
            if (form.backend === 'external_import') update('importIds', [source.source_id]);
            if (form.backend === 'confornets' && form.task === 'mse') update('referenceIds', [source.source_id]);
            appendBioEmu2X0IfNeeded(source);
            if (requiresComplexSnapshotOnly) {
                setSourceNotice(`Registered RCSB mmCIF ${source.source_id} in the inventory, but equilibrium/complex runs require a complete-complex snapshot JSON; this mmCIF was not selected as the complex snapshot.`);
            } else {
                setSourceNotice(null);
            }
            await queryClient.invalidateQueries({ queryKey: ['cm-sources'] });
        },
        onError: (value) => setError(cmApiError(value, 'RCSB mmCIF registration failed.')),
    });

    const selectRcsbEntry = (entry: CmRcsbEntry) => {
        setSelectedRcsbEntry(entry); setRcsbModelId(''); setRcsbSampleId(''); setRcsbChainId(''); setRcsbEntityId(''); setError(null);
    };
    const registerSnapshotEditor = () => {
        try {
            const parsed = JSON.parse(snapshotEditor);
            if (!parsed || typeof parsed !== 'object') throw new Error('Snapshot JSON must contain an object or ordered array.');
            register.mutate({ file: new File([snapshotEditor], 'complete-complex-snapshot.json', { type: 'application/json' }), kind: 'complex_snapshot' });
        } catch (value) { setError(value instanceof Error ? value.message : 'Snapshot JSON is invalid.'); }
    };
    const registerPastedSequence = () => {
        const canonicalSequence = pastedSequence.replace(/\s+/g, '').toUpperCase();
        if (!canonicalSequence || /[^ACDEFGHIKLMNPQRSTVWY]/.test(canonicalSequence)) {
            setError('Paste one-letter protein residues only (ACDEFGHIKLMNPQRSTVWY); FASTA headers are not part of the registered sequence bytes.');
            return;
        }
        register.mutate({ file: new File([canonicalSequence], 'protein-sequence.fasta', { type: 'text/plain' }), kind: 'protein_sequence' });
    };
    const uploadSourceKinds = useMemo(() => SOURCE_KINDS.filter((item) => {
        if (isBioEmu2Propagation) return item.value === 'complex_snapshot' || item.value === 'structure_upload';
        if (form.backend === 'protenix_v2_ensemble' || form.backend === 'opendde_v2_ensemble' || form.backend === 'bioemu2_ensemble') return item.value === 'complex_snapshot';
        if (form.backend === 'external_import') return item.value === 'structure_upload';
        return item.value === 'protein_sequence' || (form.task === 'mse' && item.value === 'structure_upload') || (form.task === 'transfer' && item.value === 'confornets_state');
    }), [form.backend, form.task, isBioEmu2Propagation]);
    const checkpointSources = byKind('confornets_checkpoint').filter((source) => source.managed_checkpoint === true);
    useEffect(() => {
        if (!uploadSourceKinds.some((item) => item.value === sourceKind)) setSourceKind(uploadSourceKinds[0].value);
    }, [sourceKind, uploadSourceKinds]);
    const sourceAccept = uploadSourceKinds.find((item) => item.value === sourceKind)?.accept;
    const selectSourceTab = (tab: SourceTab) => { setActiveSourceTab(tab); if (tab !== 'upload') setSourceFile(null); };
    const handleSourceTabKeyDown = (event: ReactKeyboardEvent<HTMLButtonElement>, index: number) => {
        if (!['ArrowLeft', 'ArrowRight', 'Home', 'End'].includes(event.key)) return;
        event.preventDefault();
        const nextIndex = event.key === 'Home' ? 0 : event.key === 'End' ? SOURCE_TABS.length - 1
            : (index + (event.key === 'ArrowRight' ? 1 : -1) + SOURCE_TABS.length) % SOURCE_TABS.length;
        const nextTab = SOURCE_TABS[nextIndex].value;
        selectSourceTab(nextTab);
        requestAnimationFrame(() => document.getElementById(`cm-source-tab-${nextTab}`)?.focus());
    };
    const selectedRcsbChain = selectedRcsbEntry?.chains.find((chain) => chain.chain_id === rcsbChainId);
    const rcsbSelectionReady = Boolean(
        selectedRcsbEntry
        && selectedRcsbEntry.models.some((model) => model.model_id === rcsbModelId)
        && selectedRcsbEntry.samples.some((sample) => sample.sample_id === rcsbSampleId)
        && selectedRcsbChain
        && selectedRcsbEntry.entities.some((entity) => entity.entity_id === rcsbEntityId)
        && selectedRcsbChain.entity_id === rcsbEntityId,
    );
    const rcsbSelectionSummary = selectedRcsbEntry
        ? `${selectedRcsbEntry.accession} · model ${rcsbModelId || 'unresolved'} · sample ${rcsbSampleId || 'unresolved'} · chain ${rcsbChainId || 'unresolved'} · entity ${rcsbEntityId || 'unresolved'}`
        : null;

    return {
        activeSourceTab, sourceKind, setSourceKind, sourceFile, setSourceFile, localPreviewUrl,
        sourceTargetId, setSourceTargetId, sourceState, setSourceState, transferKind, setTransferKind,
        sourceTestCases, setSourceTestCases, snapshotEditor, setSnapshotEditor, pastedSequence, setPastedSequence,
        rcsbQuery, setRcsbQuery, rcsbSearchResults, selectedRcsbEntry, rcsbModelId, setRcsbModelId,
        rcsbSampleId, setRcsbSampleId, rcsbChainId, setRcsbChainId, rcsbEntityId, setRcsbEntityId,
        inspectedSourceId, setInspectedSourceId, sourceSearch, setSourceSearch, sourceFilter, setSourceFilter,
        sourceCursors, setSourceCursors, sources, sourceRegistry, byKind, reusableRuns, structureSources,
        exactSources, inspectedSource, tabSources, selectSource, register, registerRunArtifactMutation,
        searchRcsbMutation, registerRcsbSelectionMutation, selectRcsbEntry, registerSnapshotEditor,
        registerPastedSequence, uploadSourceKinds, checkpointSources, sourceAccept, selectSourceTab,
        isBioEmu2Propagation, requiresComplexSnapshotOnly, sourceNotice, isSourceSelected,
        handleSourceTabKeyDown, rcsbSelectionReady, rcsbSelectionSummary,
    };
}
