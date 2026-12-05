import { useCallback, useEffect, useMemo, useRef, useState, type Dispatch, type SetStateAction } from 'react';
import { useMutation, useQueryClient } from '@tanstack/react-query';
import { useNavigate } from 'react-router-dom';
import { predictionSequences } from '../../lib/predictionSequences';
import type { ContinuationRecipe } from '../../lib/deNovoContinuation';
import {
    identifyProtenixComponent,
    orderedProtenixComponents,
    protenixEndpointErrors,
    protenixEntityKey,
    remapProtenixEndpoints,
    transportProtenixComponent,
    updateProtenixComponent,
    type ProtenixBond,
    type ProtenixComponent,
    type ProtenixConstraint,
} from '../../components/protenixChemistry';
import {
    esmfold2ComponentSettings,
    type Esmfold2Bond,
    type Esmfold2ComponentSettings,
    type Esmfold2Distogram,
} from '../../components/Esmfold2ChemistryControls';
import { completeCurrentLaunchContext, fetchUserSequence, submitJob } from '../../lib/api';
import { isGenericChainPlaceholder, MAX_CHAIN_LABEL_LENGTH } from '../../lib/api/proteinChainLabels';
import { buildMolecularDynamicsPredictionReturnRoute, parseMolecularDynamicsHandoffUserSequence } from '../../components/gen2StartingStructureState.js';
import type { LigandEntry } from '../../components/LigandSelector';
import { componentIdFromIndex } from '../../components/ligandSelectorData';
import type { VariantSequence } from '../../utils/mutationUtils';
import {
    getPredictorFamiliesForSelection,
    getStructurePredictorOptions,
    resolveStructurePredictorSelection,
    resolveStructureSubmitTarget,
    type StructurePredictionMode,
} from '../../components/structurePredictionUiState.js';
import type { ModelDocumentationTopic } from '../../components/ModelDocumentationLinks';
import {
    openddeChemistryErrors,
    openddeSettingsErrors,
    remapOpenDDEEndpoints,
    prepareImportedOpenDDERoster,
    serializeOpenDDEDistanceConstraint,
    serializeOpenDDETfgConstraint,
    type OpenDDESettings,
} from '../../components/openddeChemistry';
import type { Chain } from '../../utils/pdbUtils';
import {
    extractInitialMutagenesisVariants,
    hydrateMdPredictionComposition,
    isProteinComponent,
    resolveInitialPrimaryProteinComponent,
    sanitizeSequenceInput,
    toInitialRosterComponent,
    variantsToFastaText,
} from './helpers';
import { buildStructureSubmission, buildTemplateDraftParams, type StructureTemplateParamsInput } from './submissionBuilder';
import type { ChainDisplayNameItem, ContinuationChainItem, StructurePredictionTemplateProps } from './types';
import { useBoltzApiAndMsaCache } from './useBoltzApiAndMsaCache';
import { useStructurePredictionModelState } from './useStructurePredictionModelState';
import { useTargetImportModal } from './useTargetImportModal';

export function useStructurePredictionController({
    initialValues: savedInitialValues,
    onDraftChange,
    sourceSequenceId = null,
    mdDraftId = null,
    returnTemplate = null,
}: StructurePredictionTemplateProps) {
    const initialValues = useMemo(() => hydrateMdPredictionComposition(savedInitialValues), [savedInitialValues]);
    const navigate = useNavigate();
    const queryClient = useQueryClient();
    const modelState = useStructurePredictionModelState(initialValues);
    const {
        launchConfig, predictor, setPredictor, gpuOptions, executionTargetId, telemetryRefusal,
        jobName, runFrustratometer, frustratometerSettings, pinnedGpus, lockGpus, allowRetries, isPlacementStale,
        boltzUseMsa, boltzRecyclingSteps, boltzSamplingSteps, boltzNumSamples, boltzUsePotentials, boltzMethod,
        boltzMaxParallelSamples, boltzTargetGeometryMode, setBoltzTargetGeometryMode, boltzSeed, boltzConstraints, boltzProperties,
        protenixModelWeights, protenixSeeds, protenixNSample, protenixNStep, protenixNCycle, savedProtenixUseTemplate,
        protenixUseMsa, protenixTargetGeometryMode, setProtenixTargetGeometryMode, numParallelJobs,
        bcpCpTopology, bcpRequestedSizeCp, bcpOutputFormat, bcpWriteFullPae, bcpSeed, esmfold2Settings,
        initialIsOpendde, openddeSettings, setOpenddeSettings, openddeDistanceConstraint, setOpenddeDistanceConstraint,
        openddeTfgConstraint, setOpenddeTfgConstraint,
        msaPreset, msaForceRefresh, setMsaForceRefresh, msaCacheOnly, msaAllowEmptyFallback, msaProvider, setMsaProvider, msaBackend, setMsaBackend,
        colabfoldMsa, neurosnapMsa, colabfoldApiHost, colabfoldApiMinInterval, colabfoldApiPollInterval,
        colabfoldEndpointConfigurable, boltzCpGpuSettings,
    } = modelState;

    const initialPrimaryProteinComponent = resolveInitialPrimaryProteinComponent(initialValues);
    const initialMutagenesisVariants = useMemo<VariantSequence[]>(() => extractInitialMutagenesisVariants(initialValues?.mutagenesis_variants), [initialValues?.mutagenesis_variants]);
    const initialPrimarySequence = initialPrimaryProteinComponent?.sequence || initialValues?.sequence || initialValues?.msa_reference_sequence || initialMutagenesisVariants[0]?.sequence || '';
    const initialPrimaryName = initialPrimaryProteinComponent?.name || initialValues?.sequence_name || 'predicted';
    const initialPrimaryChain = String(initialPrimaryProteinComponent?.id || initialValues?.primary_chain_id || initialValues?.target_chains || 'A')
        .split(',').map((token: string) => token.trim()).find(Boolean) || 'A';

    const continuationCandidateSource = initialValues?._continuation_source ?? initialValues?.source_structure;
    const [continuationSource, setContinuationSource] = useState(initialValues?.source_structure);
    const [continuationChain, setContinuationChain] = useState(initialValues?._continuation_chain ?? '');
    const continuationRecipe = initialValues?._continuation_recipe as ContinuationRecipe | undefined;
    const continuationChains = initialValues?._continuation_chains as ContinuationChainItem[] | undefined;
    const [primaryInput, setSequence] = useState<string>(initialPrimarySequence);
    const primaryRecord = useMemo(() => predictionSequences(primaryInput, 'primary'), [primaryInput]);
    const sequence = primaryRecord.entries[0]?.sequence ?? '';
    const [sequenceName, setSequenceName] = useState(primaryRecord.entries[0]?.name || initialPrimaryName);
    const [sequenceHandoffError, setSequenceHandoffError] = useState('');
    const [sequenceHandoffLoading, setSequenceHandoffLoading] = useState(Boolean(sourceSequenceId));
    useEffect(() => {
        if (!sourceSequenceId) return;
        let cancelled = false;
        setSequenceHandoffLoading(true);
        setSequenceHandoffError('');
        void fetchUserSequence(sourceSequenceId).then(({ data }) => {
            if (cancelled) return;
            const sequenceRecord = parseMolecularDynamicsHandoffUserSequence(data, sourceSequenceId);
            setSequence(sequenceRecord.sequence);
            setSequenceName(sequenceRecord.name);
        }).catch((error: unknown) => {
            if (!cancelled) setSequenceHandoffError(error instanceof Error ? error.message : 'The selected saved sequence is unavailable.');
        }).finally(() => {
            if (!cancelled) setSequenceHandoffLoading(false);
        });
        return () => { cancelled = true; };
    }, [sourceSequenceId]);
    const [primaryChainId, setPrimaryChainId] = useState<string>(initialPrimaryChain);

    const initialEsmChemistry = !initialValues?.esmfold2_component_settings && getPredictorFamiliesForSelection('complex', initialValues?.pred_method ?? predictor).includes('esmfold2');
    const [esmComponents, setEsmComponents] = useState<Record<string, Esmfold2ComponentSettings>>(() => Object.fromEntries((initialValues?.complex_components ?? []).map((c: ProtenixComponent, i: number) => [`saved:${i}`, structuredClone(initialValues?.esmfold2_component_settings?.[c.id] ?? (initialEsmChemistry ? esmfold2ComponentSettings(c) : {}))])));
    const [esmBonds, setEsmBonds] = useState<Esmfold2Bond[] | undefined>(() => structuredClone(initialValues?.esmf_covalent_bonds));
    const [esmDistograms, setEsmDistograms] = useState<Esmfold2Distogram[] | undefined>(() => structuredClone(initialValues?.esmf_distogram_conditioning));
    const [primaryChemistry, setPrimaryChemistry] = useState<ProtenixComponent>(() => identifyProtenixComponent(toInitialRosterComponent(structuredClone(initialPrimaryProteinComponent ?? { id: initialPrimaryChain, type: 'protein', sequence: initialPrimarySequence }), initialEsmChemistry), `saved:${(initialValues?.complex_components ?? []).indexOf(initialPrimaryProteinComponent)}`));
    useEffect(() => {
        setPrimaryChemistry((previous) => previous.sequence === sequence.trim() ? previous : updateProtenixComponent(previous, { sequence: sequence.trim() }));
    }, [sequence]);
    const [protenixBonds, setProtenixBonds] = useState<ProtenixBond[] | undefined>(() => structuredClone(initialValues?.covalent_bonds));
    const [protenixConstraint, setProtenixConstraint] = useState<ProtenixConstraint | undefined>(() => structuredClone(initialIsOpendde ? initialValues?.protenix_constraint : initialValues?.constraint));
    const [originalComponentIds, setOriginalComponentIds] = useState<string[]>(() => (initialValues?.complex_components ?? []).map((_: ProtenixComponent, index: number) => `saved:${index}`));
    const [nativeLigands, setNativeLigands] = useState<LigandEntry[]>(() => {
        const components = initialValues?.complex_components;
        if (!components || !Array.isArray(components) || components.length <= 1) return [];
        return components.flatMap((component: ProtenixComponent, index: number) => component === initialPrimaryProteinComponent ? [] : [identifyProtenixComponent({ ...toInitialRosterComponent(structuredClone(component), initialEsmChemistry), name: component.name ?? '' }, `saved:${index}`)]);
    });
    const ligands = nativeLigands;
    const nextEntityKey = useRef(0);
    const setLigands: Dispatch<SetStateAction<LigandEntry[]>> = useCallback((action) => {
        setNativeLigands((previous) => {
            const next = typeof action === 'function' ? action(previous) : action;
            const used = new Set([primaryChainId, ...next.filter((c) => protenixEntityKey(c) !== c.id).map((c) => c.id)]);
            return next.map((component) => {
                if (protenixEntityKey(component) !== component.id) return component;
                let id = component.id;
                if (!id || used.has(id)) {
                    let index = 0;
                    do { id = componentIdFromIndex(index++); } while (used.has(id));
                }
                used.add(id);
                return identifyProtenixComponent({ ...component, id }, `added:${++nextEntityKey.current}`);
            });
        });
    }, [primaryChainId]);
    const [sequenceAnnotationOrigins, setSequenceAnnotationOrigins] = useState<Record<string, string>>(() => Object.fromEntries(
        [primaryChemistry, ...nativeLigands].filter((c) => c.sequence).map((c) => [protenixEntityKey(c), initialValues?.sequence_annotation_origins?.[c.id] ?? c.sequence!]),
    ));
    const [endpointRoster, setEndpointRoster] = useState<string[]>(originalComponentIds);
    const [sequenceBatchInput, setSequenceBatchInput] = useState(() => (
        initialValues?.sequence_batch_input || (initialMutagenesisVariants.length > 0 ? variantsToFastaText(initialMutagenesisVariants) : '')
    ));
    const [sequenceBatchPrefix, setSequenceBatchPrefix] = useState(initialValues?.sequence_batch_prefix || initialValues?.sequence_name || initialValues?.name || 'variant');
    const [sequenceBatchComponentId, setSequenceBatchComponentId] = useState(initialValues?.sequence_batch_component_id || '');

    const [chainLabelOverrides, setChainLabelOverrides] = useState<Record<string, string>>(() => {
        const next: Record<string, string> = {};
        const raw = initialValues?.chain_labels;
        if (raw && typeof raw === 'object' && !Array.isArray(raw)) {
            for (const [cid, label] of Object.entries(raw as Record<string, unknown>)) {
                const key = cid.trim();
                if (key && typeof label === 'string' && label.trim()) {
                    next[key] = label.trim().slice(0, MAX_CHAIN_LABEL_LENGTH);
                }
            }
        }
        return next;
    });

    const handleImportedChainNames = useCallback((labels: Record<string, string>) => {
        setChainLabelOverrides((prev) => {
            const next = { ...prev };
            for (const [cid, label] of Object.entries(labels)) {
                const key = cid.trim();
                const clean = label.trim().slice(0, MAX_CHAIN_LABEL_LENGTH);
                if (key && clean) next[key] = clean;
            }
            return next;
        });
    }, []);

    const setChainDisplayLabel = useCallback((chainId: string, value: string) => {
        const key = chainId.trim();
        if (!key) return;
        setChainLabelOverrides((prev) => ({
            ...prev,
            [key]: value.slice(0, MAX_CHAIN_LABEL_LENGTH),
        }));
    }, []);

    const targetModal = useTargetImportModal({
        initialValues, sequence, sequenceName, primaryChainId,
        setSequence, setSequenceName, setPrimaryChainId, setLigands,
        setContinuationSource, setContinuationChain,
        boltzTargetGeometryMode, protenixTargetGeometryMode,
        setBoltzTargetGeometryMode, setProtenixTargetGeometryMode,
        onImportedChainNames: handleImportedChainNames,
    });

    const [launchError, setLaunchError] = useState<string | null>(null);

    const navigateAfterSubmission = async (jobResponse: unknown) => {
        const launchContextActive = Boolean(new URLSearchParams(window.location.search).get('launch_context_id'));
        if (!launchContextActive && returnTemplate === 'molecular_dynamics' && mdDraftId) {
            const route = new URL(buildMolecularDynamicsPredictionReturnRoute(mdDraftId, jobResponse), window.location.origin);
            const search = new URLSearchParams(window.location.search);
            for (const key of ['operation_project_id', 'operation_setup_context_id', 'md_operation_id']) {
                const value = search.get(key);
                if (value) route.searchParams.set(key, value);
            }
            navigate(route.pathname + route.search);
            return;
        }
        navigate(await completeCurrentLaunchContext(jobResponse as UntypedApiValue) ?? '/');
    };

    const submitMutation = useMutation({
        mutationFn: async (data: UntypedApiValue) => submitJob(data),
        onError: (error: UntypedApiValue) => {
            const detail = error?.response?.data?.detail;
            setLaunchError(typeof detail === 'string' ? detail : detail?.message || error?.message || 'The launch request was refused by the API.');
        },
        onSuccess: async (response) => {
            queryClient.invalidateQueries({ queryKey: ['jobs'] });
            await navigateAfterSubmission(response.data);
        },
    });

    const { entries: batchEntriesPreview, error: batchError } = useMemo(() => predictionSequences(sequenceBatchInput, 'batch', sequenceBatchPrefix), [sequenceBatchInput, sequenceBatchPrefix]);
    const hasBatchEntries = batchEntriesPreview.length > 0;
    const hasSingleChainChemistry = Boolean(
        (primaryChemistry.count && primaryChemistry.count > 1) || primaryChemistry.copy_ids?.length || primaryChemistry.modifications?.length
        || (primaryChemistry as ProtenixComponent & { cyclic?: boolean }).cyclic || boltzConstraints?.length || boltzProperties?.length
        || primaryChemistry.msa !== undefined || primaryChemistry.pairedMsa !== undefined || primaryChemistry.unpairedMsa !== undefined
        || primaryChemistry.pairedMsaPath || primaryChemistry.unpairedMsaPath || primaryChemistry.templatesPath
        || protenixBonds?.length || protenixConstraint
        || Boolean(serializeOpenDDEDistanceConstraint(openddeDistanceConstraint))
        || Boolean(serializeOpenDDETfgConstraint(openddeTfgConstraint))
        || esmBonds?.length || esmDistograms?.length
        || Object.values(esmComponents).some((v) => v && (v.modifications?.length || v.msa !== undefined || v.msa_path)),
    );
    const complexMode = ligands.length > 0 || Boolean(initialPrimaryProteinComponent) || hasSingleChainChemistry;

    const buildComplexComponents = useCallback((editorIdentity = false) => {
        const primary = updateProtenixComponent(primaryChemistry, { id: primaryChainId, sequence: sequence.trim(), name: sequenceName });
        const additional: ProtenixComponent[] = [...ligands];
        return {
            components: orderedProtenixComponents(originalComponentIds, primary, additional).map((component) => editorIdentity ? component : transportProtenixComponent(component)),
            resolvedPrimaryId: primary.id,
            binderIds: additional.filter(isProteinComponent).map((component) => component.id),
        };
    }, [originalComponentIds, primaryChemistry, ligands, primaryChainId, sequence, sequenceName]);

    const proteinBatchTargets = [
        { id: primaryChainId || 'A', name: `${sequenceName || 'Primary'} (${primaryChainId || 'A'})`, role: 'Primary' },
        ...ligands.filter((ligand) => ligand.type === 'protein' || ligand.type === 'peptide').map((ligand) => ({ id: ligand.id, name: `${ligand.name || ligand.id} (${ligand.id})`, role: 'Additional' })),
    ];
    const resolvedSequenceBatchComponentId = sequenceBatchComponentId || proteinBatchTargets[0]?.id || '';
    const replacementError = hasBatchEntries && complexMode && proteinBatchTargets.filter((target) => target.id === resolvedSequenceBatchComponentId).length !== 1
        ? 'Select an existing, unambiguous protein component to replace.' : undefined;
    const sequenceError = primaryRecord.error || batchError || replacementError;
    const predictionMode: StructurePredictionMode = complexMode ? 'complex' : 'predict';
    const resolvedPredictorSelection = resolveStructurePredictorSelection(predictionMode, predictor);
    const predictorFamilies = getPredictorFamiliesForSelection(predictionMode, predictor);
    const predictorOptions = getStructurePredictorOptions(predictionMode);
    const selectedPredictorId = resolvedPredictorSelection.canonicalSelection;
    const isBoltzApi = selectedPredictorId === 'boltz_api';
    const isBoltzCpLaunch = selectedPredictorId === 'fold_cp';
    const submitTarget = resolveStructureSubmitTarget({ launchConfig, predictionMode, predictorSelection: predictor });
    const usesBoltz = predictorFamilies.includes('boltz');
    const usesFoldCp = predictorFamilies.includes('fold_cp');
    const usesProtenix = predictorFamilies.includes('protenix');
    const usesOpendde = predictorFamilies.includes('opendde');
    const usesEsmFold2 = predictorFamilies.includes('esmfold2');
    const chemistryComponents = useMemo(() => buildComplexComponents(true).components as ProtenixComponent[], [buildComplexComponents]);
    const chemistryRoster = chemistryComponents.map(protenixEntityKey);
    useEffect(() => {
        setEsmComponents((previous) => {
            let changed = false;
            const next = { ...previous };
            for (const component of chemistryComponents) {
                const key = protenixEntityKey(component);
                const value = previous[key];
                if (value?.source_sequence !== undefined && value.source_sequence !== component.sequence && (value.msa_path !== undefined || (value.msa !== undefined && value.msa !== null))) {
                    next[key] = { ...value };
                    delete next[key].msa_path;
                    if (next[key].msa !== null) delete next[key].msa;
                    changed = true;
                }
            }
            return changed ? next : previous;
        });
    }, [chemistryComponents]);
    if (JSON.stringify(chemistryRoster) !== JSON.stringify(endpointRoster)) {
        const remapped = remapProtenixEndpoints(endpointRoster, chemistryRoster, protenixBonds, protenixConstraint);
        const openddeRemapped = remapOpenDDEEndpoints(endpointRoster, chemistryRoster, undefined, openddeDistanceConstraint, openddeTfgConstraint);
        setEndpointRoster(chemistryRoster);
        setProtenixBonds(remapped.bonds);
        setProtenixConstraint(remapped.constraint);
        setOpenddeDistanceConstraint(openddeRemapped.distanceConstraint);
        setOpenddeTfgConstraint(openddeRemapped.tfgConstraint);
    }
    const changeChemistryComponent = (id: string, patch: Partial<ProtenixComponent>) => {
        if (patch.id !== undefined && chemistryComponents.find((c) => protenixEntityKey(c) === id)?.id === sequenceBatchComponentId) setSequenceBatchComponentId(patch.id);
        if (id === protenixEntityKey(primaryChemistry)) {
            setPrimaryChemistry(updateProtenixComponent(updateProtenixComponent(primaryChemistry, { sequence: sequence.trim() }), patch));
            if (patch.id !== undefined) setPrimaryChainId(patch.id);
            if (patch.name !== undefined) setSequenceName(patch.name);
            if (patch.sequence !== undefined) setSequence(patch.sequence);
        } else setLigands((previous) => previous.map((component) => protenixEntityKey(component) === id ? { ...updateProtenixComponent(component, patch), name: patch.name ?? component.name } : component));
    };
    const chemistryErrors = [
        ...(usesProtenix ? protenixEndpointErrors(chemistryComponents.map((c) => c.id), protenixBonds, protenixConstraint) : []),
        ...(usesOpendde ? [
            ...openddeSettingsErrors(openddeSettings),
            ...openddeChemistryErrors(chemistryComponents.map((c) => c.id), protenixBonds, openddeDistanceConstraint, openddeTfgConstraint),
        ] : []),
    ];
    const handleOpenddeSettingsChange = (next: OpenDDESettings) => {
        setOpenddeSettings(next);
        if (next.opendde_msa_backend !== openddeSettings.opendde_msa_backend && next.opendde_msa_backend !== 'none') {
            setMsaProvider(next.opendde_msa_backend);
            setMsaBackend(next.opendde_msa_backend);
        }
    };
    const msaNeeded = (usesBoltz && !isBoltzApi && boltzUseMsa) || (usesFoldCp && boltzUseMsa) || (usesProtenix && protenixUseMsa) || (usesOpendde && openddeSettings.opendde_use_msa && openddeSettings.opendde_msa_backend !== 'none') || (usesEsmFold2 && esmfold2Settings.use_msa);

    useEffect(() => {
        if (['both', 'all'].includes(String(predictor)) || predictor === resolvedPredictorSelection.canonicalSelection || !resolvedPredictorSelection.valid) return;
        setPredictor(resolvedPredictorSelection.canonicalSelection);
    }, [predictionMode, predictor, resolvedPredictorSelection.canonicalSelection, resolvedPredictorSelection.valid, setPredictor]);

    const boltzCpPlacementError = isBoltzCpLaunch ? (
        telemetryRefusal || (executionTargetId && (!gpuOptions.length || boltzCpGpuSettings.gpuIds.split(',').some((id) => !gpuOptions.some((gpu) => gpu.index === Number(id))))
            ? 'Selected worker GPU telemetry does not contain the selected GPUs. Refresh GPU telemetry or select compatible GPUs.'
            : boltzCpGpuSettings.error)
    ) : undefined;

    const chainDisplayItems = useMemo<ChainDisplayNameItem[]>(() => {
        const items: ChainDisplayNameItem[] = [];
        const seen = new Set<string>();
        const primaryId = (primaryChainId || 'A').trim() || 'A';
        seen.add(primaryId);
        const autoPrimary = !isGenericChainPlaceholder(primaryId, sequenceName) ? sequenceName.trim() : '';
        items.push({
            chainId: primaryId,
            role: 'Primary',
            type: 'protein',
            value: chainLabelOverrides[primaryId] !== undefined ? chainLabelOverrides[primaryId] : autoPrimary,
            placeholder: autoPrimary || `Display name for chain ${primaryId}`,
        });
        for (const ligand of ligands) {
            const ids = Array.isArray(ligand.copy_ids) && ligand.copy_ids.length > 0
                ? ligand.copy_ids
                : [ligand.id];
            const rawLigandName = (ligand.name || '').trim();
            const autoLigandName = rawLigandName
                && !isGenericChainPlaceholder(ligand.id, rawLigandName)
                && !/^Protein Chain \(\d+aa\)$/i.test(rawLigandName)
                ? rawLigandName
                : '';
            for (const rawId of ids) {
                const cid = String(rawId || '').trim();
                if (!cid || seen.has(cid)) continue;
                seen.add(cid);
                items.push({
                    chainId: cid,
                    role: ligand.type === 'protein' || ligand.type === 'peptide' ? 'Partner' : ligand.type.toUpperCase(),
                    type: ligand.type,
                    value: chainLabelOverrides[cid] !== undefined ? chainLabelOverrides[cid] : autoLigandName,
                    placeholder: autoLigandName || `Display name for chain ${cid}`,
                });
            }
        }
        return items;
    }, [primaryChainId, sequenceName, ligands, chainLabelOverrides]);

    const resolvedChainLabels = useMemo<Record<string, string>>(() => {
        const result: Record<string, string> = {};
        for (const item of chainDisplayItems) {
            const trimmed = item.value.trim().slice(0, MAX_CHAIN_LABEL_LENGTH);
            if (trimmed) result[item.chainId] = trimmed;
        }
        return result;
    }, [chainDisplayItems]);

    const templateParamsInput: StructureTemplateParamsInput = {
        initialValues, jobName, primaryInput, primarySequenceError: primaryRecord.error, sequence, sequenceName, primaryChainId, executionTargetId,
        continuationSource, continuationCandidateSource, continuationRecipe, continuationChains, continuationChain,
        resolvedPredictorSelection, launchConfig, numParallelJobs, pinnedGpus, lockGpus, allowRetries, runFrustratometer, frustratometerSettings,
        isBoltzCpLaunch, usesFoldCp, usesOpendde, esmfold2Settings, openddeSettings, openddeDistanceConstraint, openddeTfgConstraint, chemistryComponents, esmComponents, esmBonds, esmDistograms, sequenceAnnotationOrigins,
        bcpRequestedSizeCp, bcpOutputFormat, bcpWriteFullPae, bcpSeed, bcpCpTopology, boltzCpGpuIds: boltzCpGpuSettings.gpuIds, boltzCpSizeCp: boltzCpGpuSettings.sizeCp,
        boltzSeed, boltzConstraints, boltzProperties, boltzUseMsa, boltzRecyclingSteps, boltzSamplingSteps, boltzNumSamples, boltzUsePotentials,
        boltzMaxParallelSamples, boltzTargetGeometryMode, boltzMethod, protenixBonds, protenixConstraint, protenixModelWeights, protenixSeeds,
        protenixNSample, protenixNStep, protenixNCycle, protenixUseMsa, savedProtenixUseTemplate, msaBackend, protenixTargetGeometryMode,
        msaProvider, msaPreset, neurosnapMsa, colabfoldMsa, msaCacheOnly, msaAllowEmptyFallback, colabfoldEndpointConfigurable,
        colabfoldApiHost, colabfoldApiMinInterval, colabfoldApiPollInterval,
        targetSource: targetModal.targetSource, targetSourcePath: targetModal.targetSourcePath, targetSourceChainId: targetModal.targetSourceChainId,
        selectedTargetModel: targetModal.selectedTargetModel, targetSourceSequence: targetModal.targetSourceSequence,
        complexMode, buildComplexComponents, sequenceBatchInput, sequenceBatchPrefix, batchEntriesPreview, batchError, resolvedSequenceBatchComponentId,
        chainLabels: resolvedChainLabels,
    };
    const currentTemplateParams = buildTemplateDraftParams(templateParamsInput);
    const submissionInput = {
        ...templateParamsInput, currentTemplateParams, submitTarget, usesBoltz, usesProtenix, usesEsmFold2, isBoltzApi,
        msaNeeded, msaForceRefresh, fixedTargetAvailable: targetModal.fixedTargetAvailable,
        sequenceHandoffLoading, sequenceHandoffError, sequenceError, boltzCpPlacementError,
    };
    const workflowRequest = (() => {
        if (isBoltzApi) return null;
        try { return buildStructureSubmission(submissionInput, targetModal.targetSourcePath || targetModal.targetSource?.path || null).jobRequest; }
        catch { return null; }
    })();
    const projectDraftJson = JSON.stringify({ editor_state: currentTemplateParams, ...(workflowRequest ? { native_job_request: workflowRequest } : {}) });
    useEffect(() => {
        onDraftChange?.(JSON.parse(projectDraftJson) as Record<string, UntypedApiValue>);
    }, [onDraftChange, projectDraftJson]);

    const {
        boltzApiStatus, boltzApiEstimate, boltzApiEstimateApproved, setBoltzApiEstimateApproved,
        boltzApiEstimateError, boltzApiEstimating, boltzApiSubmitMutation, handleBoltzApiSubmit,
        msaCacheLoading, msaCacheError, msaCacheReady, msaCacheSummary,
    } = useBoltzApiAndMsaCache({
        isBoltzApi, msaNeeded, workflowRequest, jobName, sequence, primaryChainId, ligands, sequenceBatchInput,
        boltzNumSamples, boltzUseMsa, predictionMode, navigateAfterSubmission, setLaunchError,
    });

    const activeBatchTargetChainId = resolvedSequenceBatchComponentId || primaryChainId || 'A';
    const activeBatchTargetSequence = useMemo(() => {
        if (!complexMode || activeBatchTargetChainId === (primaryChainId || 'A')) return sequence;
        const partner = ligands.find((l) => l.id === activeBatchTargetChainId);
        return partner?.sequence || sequence;
    }, [complexMode, activeBatchTargetChainId, primaryChainId, ligands, sequence]);
    const activeBatchTargetChain = useMemo<Chain | null>(() => {
        if (!targetModal.activeTargetChain) return null;
        if (activeBatchTargetChainId === targetModal.activeTargetChain.id && targetModal.activeTargetChain.sequence === sanitizeSequenceInput(activeBatchTargetSequence)) {
            return targetModal.activeTargetChain;
        }
        const chains = targetModal.activeTargetModel?.chains ?? targetModal.targetStructure?.chains ?? [];
        return chains.find((c) => c.id === activeBatchTargetChainId && c.sequence === sanitizeSequenceInput(activeBatchTargetSequence)) ?? null;
    }, [targetModal.activeTargetChain, activeBatchTargetChainId, activeBatchTargetSequence, targetModal.activeTargetModel, targetModal.targetStructure]);

    const handleApplyVariantsToBatch = useCallback((variants: VariantSequence[], mode: 'replace' | 'append') => {
        const fasta = variantsToFastaText(variants);
        if (!fasta) return;
        setSequenceBatchInput((prev: string) => (mode === 'replace' || !prev.trim() ? fasta : `${prev.trimEnd()}\n${fasta}`));
    }, []);

    const handleSelectContinuationChain = (key: string) => {
        setContinuationChain(key);
        const chain = continuationChains?.find((item) => `${item.model_number}:${item.id}` === key);
        setSequence(chain?.sequence ?? '');
        if (chain) {
            setPrimaryChainId(chain.id);
            if (chain.component) setPrimaryChemistry(identifyProtenixComponent(structuredClone(chain.component), protenixEntityKey(primaryChemistry)));
            setContinuationSource(continuationCandidateSource ? { ...continuationCandidateSource, model_number: chain.model_number } : undefined);
        } else setContinuationSource(undefined);
    };
    const handleAdoptContinuationRecipe = (chosenId: string) => {
        if (!continuationRecipe) return;
        const chosen = continuationRecipe.complex_components.find((c) => c.id === chosenId);
        const entry = continuationRecipe.entries.find((e) => e.id === chosen?.id);
        if (!chosen || !entry) return;
        const selectedIds = continuationRecipe.entries.filter((e) => e.model_number === entry.model_number).map((e) => e.id);
        const all = continuationRecipe.complex_components;
        const components = all.flatMap((c, i) => selectedIds.includes(c.id) ? [identifyProtenixComponent(structuredClone(c), `recipe:${i}`)] : []);
        const selectedBonds = continuationRecipe.covalent_bonds.filter((bond) =>
            selectedIds.includes(all[(bond.left_entity ?? bond.entity1 ?? 0) - 1]?.id)
            && selectedIds.includes(all[(bond.right_entity ?? bond.entity2 ?? 0) - 1]?.id),
        );
        const bonds = remapProtenixEndpoints(all.map((c) => c.id), components.map((c) => c.id), selectedBonds).bonds;
        const keys = components.map(protenixEntityKey);
        setOriginalComponentIds(keys); setEndpointRoster(keys);
        setPrimaryChemistry(components.find((c) => c.id === chosen.id)!);
        setNativeLigands(components.filter((c) => c.id !== chosen.id).map((c) => ({ ...c, name: c.name ?? '' })));
        setSequence(chosen.sequence ?? ''); setPrimaryChainId(chosen.id);
        setProtenixBonds(bonds); setProtenixConstraint(undefined); setOpenddeDistanceConstraint(undefined); setOpenddeTfgConstraint(undefined);
        setSequenceAnnotationOrigins(Object.fromEntries(components.filter((c) => c.sequence).map((c) => [protenixEntityKey(c), c.sequence!])));
        setContinuationChain(`${entry.model_number}:${chosen.id}`);
        setContinuationSource(continuationCandidateSource ? { ...continuationCandidateSource, model_number: entry.model_number } : undefined);
    };
    const handleClearContinuation = () => { setContinuationSource(undefined); setContinuationChain(''); setSequence(''); };
    const handleImportOpenDDEStructure = useCallback((result: import('../../lib/api').StructureToOpenDDEJsonResponse) => {
        const roster = prepareImportedOpenDDERoster(result.complex_components, result.covalent_bonds);
        if (!roster) return;
        setOriginalComponentIds(roster.keys); setEndpointRoster(roster.keys);
        setPrimaryChemistry(roster.primary); setNativeLigands(roster.others);
        setSequence(roster.primary.sequence ?? ''); setPrimaryChainId(roster.primary.id);
        if (!sequenceName.trim() && result.name) setSequenceName(result.name);
        setProtenixBonds(roster.bonds); setProtenixConstraint(undefined);
        setOpenddeDistanceConstraint(undefined); setOpenddeTfgConstraint(undefined);
        setSequenceAnnotationOrigins(roster.annotationOrigins);
    }, [sequenceName, setOpenddeDistanceConstraint, setOpenddeTfgConstraint, setSequence, setSequenceName]);

    const handleSubmit = async () => {
        if (chemistryErrors.length) { setLaunchError(chemistryErrors.join('\n')); return; }
        const placementChanged = isPlacementStale();
        let submission;
        try {
            if (msaNeeded && msaCacheOnly && !hasBatchEntries && !msaCacheReady) {
                throw new Error(msaCacheError || 'Use Cache Only requires a verified native request cache replay.');
            }
            submission = buildStructureSubmission(submissionInput, null, false, true, placementChanged);
            if (submission.targetConditioningRequested && complexMode) {
                const source = await targetModal.resolveTargetStructurePath();
                if (!source) { setLaunchError('Failed to stage the fixed target structure for anchored prediction.'); return; }
                submission = buildStructureSubmission(submissionInput, source, true, true, placementChanged);
            }
        } catch (error: UntypedApiValue) {
            setLaunchError(error?.message || 'Failed to stage the fixed target structure.');
            return;
        }
        if (isBoltzApi) {
            await handleBoltzApiSubmit(submission, batchEntriesPreview.length > 0);
            return;
        }
        setLaunchError(null);
        submitMutation.mutate(submission.jobRequest);
        if (msaForceRefresh) setMsaForceRefresh(false);
    };

    const structureDocumentationTopics = useMemo<ModelDocumentationTopic[]>(() => {
        if (isBoltzCpLaunch) return ['fold_cp', 'boltz2'];
        const topics: ModelDocumentationTopic[] = [];
        if (usesBoltz) topics.push('boltz2');
        if (usesProtenix) topics.push('protenix');
        if (usesOpendde) topics.push('opendde');
        if (usesEsmFold2) topics.push('esmfold2');
        return topics.length > 0 ? topics : ['boltz2'];
    }, [isBoltzCpLaunch, usesBoltz, usesProtenix, usesOpendde, usesEsmFold2]);

    return {
        ...modelState,
        initialValues, initialMutagenesisVariants, continuationChain, continuationRecipe, continuationChains,
        handleSelectContinuationChain, handleAdoptContinuationRecipe, handleClearContinuation,
        primaryInput, sequence, sequenceName, setSequenceName, sequenceHandoffError, sequenceHandoffLoading, primaryChainId,
        esmComponents, setEsmComponents, esmBonds, setEsmBonds, esmDistograms, setEsmDistograms,
        primaryChemistry, setPrimaryChemistry, protenixBonds, setProtenixBonds, protenixConstraint, setProtenixConstraint,
        ligands, setLigands, sequenceAnnotationOrigins, setSequenceAnnotationOrigins,
        sequenceBatchInput, setSequenceBatchInput, sequenceBatchPrefix, setSequenceBatchPrefix, setSequenceBatchComponentId,
        boltzApiStatus, boltzApiEstimate, boltzApiEstimateApproved, setBoltzApiEstimateApproved, boltzApiEstimateError, boltzApiEstimating,
        launchError, submitMutation, boltzApiSubmitMutation, batchEntriesPreview, hasBatchEntries, complexMode,
        proteinBatchTargets, resolvedSequenceBatchComponentId, replacementError, sequenceError, predictionMode,
        resolvedPredictorSelection, predictorOptions, selectedPredictorId, isBoltzApi, isBoltzCpLaunch, submitTarget,
        usesBoltz, usesFoldCp, usesProtenix, usesOpendde, usesEsmFold2, handleOpenddeSettingsChange, handleImportOpenDDEStructure, chemistryComponents, changeChemistryComponent, chemistryErrors,
        boltzCpPlacementError, currentTemplateParams, workflowRequest,
        msaCacheLoading, msaCacheError, msaCacheReady, msaCacheSummary,
        activeBatchTargetChainId, activeBatchTargetSequence, activeBatchTargetChain, handleApplyVariantsToBatch,
        chainDisplayItems, setChainDisplayLabel, resolvedChainLabels,
        handleSubmit, structureDocumentationTopics, targetModal,
    };
}
