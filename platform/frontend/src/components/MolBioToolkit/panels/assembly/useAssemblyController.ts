import { useEffect, useMemo, useRef, useState } from 'react';
import { useQuery, useQueryClient } from '@tanstack/react-query';
import { DUPLEX_EDIT_REASON } from '../../../../lib/retainedDigestFragment';
import { useInputOwnership } from '../useInputOwnership';
import { loadChooserFragment, type FragmentChooser } from '../../FragmentChooser';
import { inlineFragmentFeatures } from '../../utils/assemblyFeatures';
import {
    endOperations,
    fetchGoldenGateAssemblyOptions,
    planDnaWeaverGibsonAssembly,
    saveDnaWeaverGibsonAssembly,
    saveGibsonAssembly,
    saveGoldenGateAssembly,
    saveLigationAssembly,
    simulateGibsonAssembly,
    simulateGoldenGateAssembly,
    simulateLigationAssembly,
    type AssemblyFragmentInput,
    type AssemblyOperationResponse,
    type DnaWeaverPlanRequest,
    type DnaWeaverPlanResponse,
    type EndOperationName,
    type EndOperationRequest,
    type SavedGibsonDesignRequest,
} from '../../../../lib/api';
import { buildGoldenGateAssemblyRequest } from '../../../../lib/goldenGateAuthority';
import type { WorkflowRequest } from '../../../../lib/goldenGateWorkflowTypes';
import {
    asWorkupRecord,
    buildLoadedProductSequenceData,
    defaultEnds,
    downloadDnaWeaverVendorOrder,
    fragmentFromSequence,
    goldenGateOptionsKey,
    nextFragmentId,
    observedEnzymes,
    savedWorkupsKey,
    selectionSequence,
    type AssemblyMode,
    type AssemblyPanelProps,
    type GibsonWorkflow,
} from './assemblyHelpers';

type ChooserItem = Parameters<Parameters<typeof FragmentChooser>[0]['onPick']>[0];

export function useAssemblyController({
    transferredFragments,
    sequenceData,
    selection,
    selectedSequenceId,
    onLoadProduct,
}: Omit<AssemblyPanelProps, 'onLoadSavedWorkup'>) {
    const [mode, setMode] = useState<AssemblyMode>('ligation');
    const [rawGoldenGate, setRawGoldenGate] = useState(false);
    const [targetBuilder, setTargetBuilder] = useState(true);
    const goldenGateOperationId = sequenceData.operation === 'golden_gate_design' && typeof sequenceData.operationParams?.operation_id === 'string' ? sequenceData.operationParams.operation_id : undefined;
    useEffect(() => { if (goldenGateOperationId) { setMode('golden_gate'); setTargetBuilder(false); setRawGoldenGate(true); } }, [goldenGateOperationId]);
    const [fragments, setFragments] = useState<AssemblyFragmentInput[]>([]);
    const savedFragmentLoadsRef = useRef(Promise.resolve());
    useEffect(() => { if (transferredFragments) { setFragments(structuredClone(transferredFragments)); setMode('ligation'); setRawGoldenGate(false); } }, [transferredFragments]);
    const [gibsonWorkflow, setGibsonWorkflow] = useState<GibsonWorkflow>('plan');
    const [gibsonPreparations, setGibsonPreparations] = useState<Record<string, 'pcr' | 'ready_linear'>>({});
    const [saveName, setSaveName] = useState('');
    const [ligationCircular, setLigationCircular] = useState<boolean | null>(null);
    const [saveDescription, setSaveDescription] = useState('');
    const queryClient = useQueryClient();
    const optionsQuery = useQuery({
        queryKey: goldenGateOptionsKey,
        queryFn: async ({ signal }) => (await fetchGoldenGateAssemblyOptions(signal)).data,
        enabled: mode === 'golden_gate',
        staleTime: 300_000,
        refetchOnWindowFocus: false,
        refetchOnReconnect: false,
    });
    const goldenGateOptions = optionsQuery.data ?? null;
    useEffect(() => {
        const resources = ['molbio-restriction-catalog', 'molbio-restriction-product-release'];
        const optionsUpdatedAt = queryClient.getQueryState(goldenGateOptionsKey)?.dataUpdatedAt ?? 0;
        if (resources.some(key => (queryClient.getQueryState([key])?.dataUpdatedAt ?? 0) > optionsUpdatedAt)) {
            void queryClient.invalidateQueries({ queryKey: goldenGateOptionsKey });
        }
        return queryClient.getQueryCache().subscribe((event) => {
            if (event.type === 'updated' && resources.includes(String(event.query.queryKey[0]))
                && (event.action.type === 'success' || event.action.type === 'invalidate')) {
                void queryClient.invalidateQueries({ queryKey: goldenGateOptionsKey });
            }
        });
    }, [queryClient]);
    useEffect(() => {
        if (mode !== 'golden_gate') void queryClient.cancelQueries({ queryKey: goldenGateOptionsKey });
    }, [mode, queryClient]);
    const [goldenGateEnzyme, setGoldenGateEnzyme] = useState('');
    const [gibsonMinOverlap, setGibsonMinOverlap] = useState(20);
    const [gibsonPreferredOverlap, setGibsonPreferredOverlap] = useState(28);
    const [gibsonMaxOverlap, setGibsonMaxOverlap] = useState(80);
    const [pasteName, setPasteName] = useState('');
    const [pasteSequence, setPasteSequence] = useState('');
    const [resultState, setResultState] = useState<{ token: object; value: AssemblyOperationResponse } | null>(null);
    const [loading, setLoading] = useState<'simulate' | 'save' | null>(null);
    const [planning, setPlanning] = useState(false);
    const [planState, setPlanState] = useState<{ token: object; value: DnaWeaverPlanResponse } | null>(null);
    const [plannerMinFragmentLength, setPlannerMinFragmentLength] = useState(500);
    const [plannerMaxFragmentLength, setPlannerMaxFragmentLength] = useState(1500);
    const [plannerOverlapLength, setPlannerOverlapLength] = useState(30);
    const [plannerVendorName, setPlannerVendorName] = useState('Configured commercial DNA vendor');
    const [plannerPricePerBp, setPlannerPricePerBp] = useState(0.08);
    const [plannerLeadTimeDays, setPlannerLeadTimeDays] = useState(10);
    const [error, setError] = useState<string | null>(null);

    const plannerScopeRef = useRef('');
    const planOwner = useInputOwnership([selectedSequenceId, sequenceData.sequence, sequenceData.circular, mode, gibsonWorkflow, plannerMinFragmentLength, plannerMaxFragmentLength, plannerOverlapLength, plannerVendorName, plannerPricePerBp, plannerLeadTimeDays]);
    const dnaWeaverPlan = planState?.token === planOwner.token ? planState.value : null;
    const setDnaWeaverPlan = (value: DnaWeaverPlanResponse | null) => setPlanState(value ? { token: planOwner.token, value } : null);
    const owner = useInputOwnership([selectedSequenceId, sequenceData.sequence, sequenceData.circular, mode, gibsonWorkflow, fragments, goldenGateEnzyme, goldenGateOptions, gibsonMinOverlap, gibsonPreferredOverlap, gibsonMaxOverlap, ligationCircular]);
    const result = resultState?.token === owner.token ? resultState.value : (mode === 'gibson' && gibsonWorkflow === 'plan' && dnaWeaverPlan && fragments === dnaWeaverPlan.ordered_fragments ? { product: dnaWeaverPlan.selected_product, saved_sequence: dnaWeaverPlan.saved_sequence || undefined, message: dnaWeaverPlan.message } : null);
    const setResult = (value: AssemblyOperationResponse | null) => setResultState(value ? { token: owner.token, value } : null);
    useEffect(() => { setLoading(null); setPlanning(false); setError(null); }, [owner.token]);

    useEffect(() => {
        setPlanState(null);
        setResultState(null);
        setLigationCircular(null);
    }, [selectedSequenceId, sequenceData.sequence, sequenceData.circular]);

    const [restoredGibson, setRestoredGibson] = useState<{ token: object; request: SavedGibsonDesignRequest } | null>(null);
    const restoreGibsonDesign = (restored: SavedGibsonDesignRequest) => {
        setMode('gibson'); setGibsonWorkflow('design'); setRawGoldenGate(false);
        setFragments(restored.fragments.map((item) => {
            const { preparation, ...fragment } = item;
            void preparation;
            return fragment;
        }));
        setGibsonPreparations(Object.fromEntries(restored.fragments.map((fragment) => [fragment.id, fragment.preparation === 'ready_linear' ? 'ready_linear' : 'pcr'])));
        setRestoredGibson({ token: {}, request: restored });
    };
    const [suggestedGoldenGate, setSuggestedGoldenGate] = useState<{ request: WorkflowRequest } | null>(null);
    useEffect(() => {
        const params = sequenceData.operationParams;
        if (params?.mode === 'gibson') {
            const design = asWorkupRecord(params.design_request) ?? asWorkupRecord(params.assembly_request);
            if (design && Array.isArray(design.fragments) && design.fragments.length > 0) {
                restoreGibsonDesign(design as unknown as SavedGibsonDesignRequest);
                return;
            }
        }
        const saved = asWorkupRecord(params?.assembly_request);
        if (saved && Array.isArray(saved.fragments) && (params?.mode === 'ligation' || params?.mode === 'golden_gate')) {
            setMode(params.mode);
            setFragments(saved.fragments as AssemblyFragmentInput[]);
            if (typeof saved.enzyme_id === 'string') setGoldenGateEnzyme(saved.enzyme_id);
        }
    }, [selectedSequenceId, sequenceData.operationParams]);

    const refreshSavedWorkups = () => queryClient.invalidateQueries({ queryKey: savedWorkupsKey });
    const activeSelection = useMemo(() => selectionSequence(sequenceData, selection), [sequenceData, selection]);

    useEffect(() => {
        if (mode === 'golden_gate' && goldenGateOptions) {
            setGoldenGateEnzyme(current => current || goldenGateOptions.enzymes[0]?.enzyme_id || '');
        }
    }, [mode, goldenGateOptions]);

    const previewRef = useRef<AbortController | null>(null);
    const planRef = useRef<AbortController | null>(null);
    const mountedRef = useRef(true);
    useEffect(() => {
        mountedRef.current = true;
        return () => { mountedRef.current = false; };
    }, []);
    useEffect(() => () => previewRef.current?.abort(), [owner.token]);
    useEffect(() => () => planRef.current?.abort(), [planOwner.token]);

    const addWholeConstruct = () => {
        setDnaWeaverPlan(null);
        setFragments((current) => [
            ...current,
            fragmentFromSequence({
                id: selectedSequenceId,
                sourceName: sequenceData.name,
                name: current.length === 0 ? `${sequenceData.name} backbone` : `${sequenceData.name} fragment ${current.length + 1}`,
                sequence: sequenceData.sequence,
                digestFragment: sequenceData.digestFragment,
                role: current.length === 0 ? 'vector' : 'insert',
                features: inlineFragmentFeatures(sequenceData.features, sequenceData.sequence.length),
            }, mode),
        ]);
    };

    const addSavedFragment = (input: AssemblyFragmentInput) => {
        setDnaWeaverPlan(null);
        const ends = input.left_end || input.right_end ? {} : defaultEnds(mode);
        setFragments((current) => [...current, {
            ...input, ...ends,
            id: current.some((fragment) => fragment.id === input.id) || !input.id ? nextFragmentId() : input.id,
            role: input.role || (current.length === 0 ? 'vector' : 'insert'),
        }]);
    };

    const pickSavedFragment = (item: ChooserItem) => {
        savedFragmentLoadsRef.current = savedFragmentLoadsRef.current.then(async () => {
            if (!mountedRef.current) return;
            try {
                const loaded = await loadChooserFragment(item);
                if (!mountedRef.current) return;
                addSavedFragment(loaded);
            } catch (loadError) {
                if (!mountedRef.current) return;
                setError(loadError instanceof Error ? loadError.message : 'Unable to load saved fragment');
            }
        });
    };

    const addSelectionFragment = () => {
        if (sequenceData.digestFragment) { setError(DUPLEX_EDIT_REASON); return; }
        setDnaWeaverPlan(null);
        if (!activeSelection) return;
        setFragments((current) => [
            ...current,
            fragmentFromSequence({
                id: selectedSequenceId,
                sourceName: sequenceData.name,
                name: `${sequenceData.name} ${activeSelection.start + 1}-${activeSelection.end}${activeSelection.wrapsOrigin ? ' wrap' : ''}`,
                sequence: activeSelection.sequence,
                role: current.length === 0 ? 'vector' : 'insert',
                sourceStart: activeSelection.start,
                sourceEnd: activeSelection.end,
                wrapsOrigin: activeSelection.wrapsOrigin,
                features: inlineFragmentFeatures(sequenceData.features, sequenceData.sequence.length, { start: activeSelection.start, end: activeSelection.end, wrapsOrigin: activeSelection.wrapsOrigin }),
            }, mode),
        ]);
    };

    const addPastedFragment = () => {
        setDnaWeaverPlan(null);
        const sequence = pasteSequence.toUpperCase().replace(/[^A-Z]/g, '');
        if (!sequence) return;
        setFragments((current) => [
            ...current,
            fragmentFromSequence({
                name: pasteName.trim() || `Fragment ${current.length + 1}`,
                sequence,
                role: current.length === 0 ? 'vector' : 'insert',
            }, mode),
        ]);
        setPasteName('');
        setPasteSequence('');
    };

    const updateFragment = (fragmentId: string, patch: Partial<AssemblyFragmentInput>) => {
        setFragments((current) => current.map((fragment) => (
            fragment.id === fragmentId ? { ...fragment, ...patch } : fragment
        )));
        setDnaWeaverPlan(null);
    };

    const removeFragment = (fragmentId: string) => {
        setFragments((current) => current.filter((fragment) => fragment.id !== fragmentId));
        setDnaWeaverPlan(null);
        setGibsonPreparations((current) => {
            const next = { ...current };
            delete next[fragmentId];
            return next;
        });
    };

    const moveFragment = (index: number, direction: -1 | 1) => {
        setFragments((current) => {
            const target = index + direction;
            if (target < 0 || target >= current.length) return current;
            const next = [...current];
            [next[index], next[target]] = [next[target], next[index]];
            return next;
        });
        setResult(null);
        setDnaWeaverPlan(null);
    };

    const handleApplyEndOperation = async (
        fragment: AssemblyFragmentInput,
        operation: EndOperationName,
        end: 'left' | 'right' | 'both' = 'both',
    ): Promise<string[]> => {
        const revisionId = [
            fragment.metadata?.revision_id,
            (fragment.metadata?.saved_digest_child as { revision_id?: unknown } | undefined)?.revision_id,
        ].find((value): value is string => typeof value === 'string');
        const source: EndOperationRequest['source'] = revisionId
            ? { kind: 'molecular_revision', revision_id: revisionId }
            : {
                kind: 'inline',
                name: fragment.name,
                sequence: fragment.sequence,
                left_end: fragment.left_end ?? null,
                right_end: fragment.right_end ?? null,
                features: fragment.features ?? null,
            };
        const response = (await endOperations('apply', {
            source,
            operation,
            end,
            new_name: `${fragment.name} ${operation.replace(/_/g, ' ')}`,
        })).data;
        if (!mountedRef.current) return response.notes;
        setFragments((current) => current.map((item) => (
            item.id === fragment.id
                ? {
                    ...item,
                    sequence: response.sequence,
                    left_end: response.left_end,
                    right_end: response.right_end,
                    features: response.features,
                    ...(response.document_id ? {
                        source_sequence_id: response.document_id,
                        source_revision: 1,
                        source_name: item.name,
                        source_start: 0,
                        source_end: response.sequence.length,
                    } : {}),
                    metadata: {
                        ...(item.metadata ?? {}),
                        ...(response.revision_id ? { revision_id: response.revision_id } : {}),
                        retained_ends: true,
                    },
                }
                : item
        )));
        setDnaWeaverPlan(null);
        setResult(null);
        return response.notes;
    };

    const resetForMode = (nextMode: AssemblyMode) => {
        setDnaWeaverPlan(null);
        setMode(nextMode);
        setResult(null);
        setError(null);
        setFragments((current) => current.map((fragment) => ({
            ...fragment,
            ...(fragment.metadata?.digest_fragment || fragment.metadata?.retained_ends ? {} : defaultEnds(nextMode)),
        })));
    };

    const dnaWeaverRequest = (): DnaWeaverPlanRequest => ({
        target_sequence: sequenceData.sequence.replace(/\s/g, '').toUpperCase(),
        target_sequence_id: selectedSequenceId || undefined,
        circular: sequenceData.circular,
        min_fragment_length: plannerMinFragmentLength,
        max_fragment_length: plannerMaxFragmentLength,
        overlap_length: plannerOverlapLength,
        vendor_name: plannerVendorName.trim() || 'Configured commercial DNA vendor',
        price_per_bp: plannerPricePerBp,
        lead_time_days: plannerLeadTimeDays,
    });
    const plannerScope = JSON.stringify(dnaWeaverRequest());
    plannerScopeRef.current = plannerScope;

    useEffect(() => {
        setPlanState(null);
        setResultState(null);
        setPlanning(false);
    }, [plannerScope]);

    const planDnaWeaverVendorFragments = async () => {
        const request = dnaWeaverRequest();
        if (!request.target_sequence) {
            setError('The current construct needs a DNA sequence before DNA Weaver can plan vendor fragments.');
            return;
        }
        setPlanning(true);
        setError(null);
        setDnaWeaverPlan(null);
        const scope = plannerScope;
        planRef.current?.abort();
        const controller = new AbortController();
        planRef.current = controller;
        try {
            const response = await planDnaWeaverGibsonAssembly(request, controller.signal);
            if (controller.signal.aborted || plannerScopeRef.current !== scope || !owner.isCurrent() || !planOwner.isCurrent()) return;
            const ordered = response.data.ordered_fragments;
            setDnaWeaverPlan(response.data);
            setFragments(ordered);
            setGibsonPreparations(Object.fromEntries(ordered.map((fragment) => [fragment.id, 'ready_linear'])));
            setGibsonMinOverlap(plannerOverlapLength);
            setGibsonPreferredOverlap(plannerOverlapLength);
            setGibsonMaxOverlap(plannerOverlapLength);
            setSaveName((current) => current || `${sequenceData.name} DNA Weaver Gibson purchase plan`);
            setResult({ product: response.data.selected_product, message: response.data.message });
        } catch (planError: UntypedApiValue) {
            if (!controller.signal.aborted && plannerScopeRef.current === scope && owner.isCurrent() && planOwner.isCurrent()) {
                setError(planError?.response?.data?.detail || planError?.message || 'DNA Weaver planning failed');
            }
        } finally {
            if (!controller.signal.aborted && plannerScopeRef.current === scope && owner.isCurrent() && planOwner.isCurrent()) setPlanning(false);
        }
    };

    const execute = async (action: 'simulate' | 'save') => {
        if (mode === 'gibson' && gibsonWorkflow === 'plan' && action === 'simulate') {
            await planDnaWeaverVendorFragments();
            return;
        }
        if (fragments.length === 0) { setError('Add at least one fragment to the basket.'); return; }
        if (mode === 'gibson' && gibsonWorkflow === 'plan' && !dnaWeaverPlan) { setError('Plan vendor fragments before saving.'); return; }
        previewRef.current?.abort();
        const controller = action === 'simulate' ? new AbortController() : null;
        previewRef.current = controller;
        setLoading(action);
        setError(null);
        try {
            if (mode === 'gibson' && gibsonWorkflow === 'plan' && dnaWeaverPlan) {
                const scope = plannerScope;
                const response = await saveDnaWeaverGibsonAssembly({
                    ...dnaWeaverRequest(),
                    selected_plan_checksum: dnaWeaverPlan.plan_checksum,
                    computation_id: dnaWeaverPlan.computation_id,
                    new_name: saveName || undefined,
                    save_description: saveDescription || undefined,
                });
                void refreshSavedWorkups();
                if (plannerScopeRef.current !== scope || !owner.isCurrent() || !planOwner.isCurrent()) return;
                setDnaWeaverPlan(response.data);
                setResult({ product: response.data.selected_product, saved_sequence: response.data.saved_sequence || undefined, message: response.data.message });
                return;
            }
            let response;
            if (mode === 'ligation') {
                const payload = { fragments, circular: ligationCircular ?? sequenceData.circular, new_name: saveName || undefined, save_description: saveDescription || undefined, observe_enzymes: observedEnzymes(fragments) };
                response = action === 'save' ? await saveLigationAssembly(payload) : await simulateLigationAssembly(payload, controller?.signal);
            } else if (mode === 'gibson') {
                const payload = { fragments, circular: sequenceData.circular, minimum_overlap: gibsonMinOverlap, preferred_overlap: gibsonPreferredOverlap, maximum_overlap: gibsonMaxOverlap, new_name: saveName || undefined, save_description: saveDescription || undefined };
                response = action === 'save' ? await saveGibsonAssembly(payload) : await simulateGibsonAssembly(payload, controller?.signal);
            } else {
                const payload = buildGoldenGateAssemblyRequest({ fragments, circular: sequenceData.circular, selectedEnzymeId: goldenGateEnzyme, options: goldenGateOptions, newName: saveName, saveDescription });
                response = action === 'save' ? await saveGoldenGateAssembly(payload) : await simulateGoldenGateAssembly(payload, controller?.signal);
            }
            if (action === 'save') void refreshSavedWorkups();
            if (owner.isCurrent() && !controller?.signal.aborted) setResult(response.data);
        } catch (runError: UntypedApiValue) {
            if (owner.isCurrent() && !controller?.signal.aborted) setError(runError?.response?.data?.detail || runError?.message || 'Assembly failed');
        } finally {
            if (owner.isCurrent() && !controller?.signal.aborted) setLoading(null);
        }
    };

    const loadResult = () => {
        if (!result) return;
        onLoadProduct(buildLoadedProductSequenceData(result, mode, saveName, saveDescription, sequenceData.name), result.saved_sequence?.id || null);
    };

    const downloadVendorOrder = (format: 'fasta' | 'csv') => {
        if (dnaWeaverPlan) downloadDnaWeaverVendorOrder(dnaWeaverPlan, saveName || sequenceData.name, format);
    };

    return {
        mode, setMode, rawGoldenGate, setRawGoldenGate, targetBuilder, setTargetBuilder, goldenGateOperationId,
        fragments, setFragments, gibsonWorkflow, setGibsonWorkflow, gibsonPreparations, setGibsonPreparations,
        saveName, setSaveName, ligationCircular, setLigationCircular, saveDescription, setSaveDescription,
        goldenGateOptions, goldenGateEnzyme, setGoldenGateEnzyme,
        gibsonMinOverlap, setGibsonMinOverlap, gibsonPreferredOverlap, setGibsonPreferredOverlap, gibsonMaxOverlap, setGibsonMaxOverlap,
        pasteName, setPasteName, pasteSequence, setPasteSequence,
        result, setResult, loading, planning, dnaWeaverPlan, setDnaWeaverPlan,
        plannerMinFragmentLength, setPlannerMinFragmentLength, plannerMaxFragmentLength, setPlannerMaxFragmentLength,
        plannerOverlapLength, setPlannerOverlapLength, plannerVendorName, setPlannerVendorName,
        plannerPricePerBp, setPlannerPricePerBp, plannerLeadTimeDays, setPlannerLeadTimeDays,
        error, setError, restoredGibson, restoreGibsonDesign, suggestedGoldenGate, setSuggestedGoldenGate,
        refreshSavedWorkups, activeSelection,
        addWholeConstruct, pickSavedFragment, addSelectionFragment, addPastedFragment,
        updateFragment, removeFragment, moveFragment, handleApplyEndOperation, resetForMode,
        planDnaWeaverVendorFragments, execute, loadResult, downloadVendorOrder,
    };
}
