import { useMemo, useState } from 'react';
import { useQuery } from '@tanstack/react-query';

import doradoLock from '../../../../../../config/ngs/dorado_v2.1.2.lock.json';
import ontCloneSchema from '../../../../../../schemas/ngs_molbio/ngs-ont-clone_validation-v1.schema.json';
import ontConsensusSchema from '../../../../../../schemas/ngs_molbio/ngs-ont-fastq_qc-v1.schema.json';
import { fetchOntBasecallDevices } from '../../../lib/api';
import { parseModifiedBases, serializeModifiedBases } from '../../../lib/doradoModifiedBases';
import { newJobExecutionPolicy, normalizeResultPolicy, type ExecutionPolicy } from '../../../lib/executionPolicy';
import { useGlobalExperimentContext } from '../../../components/experiments/GlobalExperimentContext';
import { isEpi2meWorkflowKey } from '../../../lib/nanoporeWorkflow';
import {
    buildEpi2meWave23Payload,
    initialEpi2meWave23Params,
    type Epi2meWave23ParamsState,
} from './epi2meWave23Helpers';
import { type WorkflowKey } from '../../../components/ngs/NanoporeWorkflowChooser';
import { useLiveGpuCatalog } from '../../../components/useLiveGpuCatalog';
import {
    buildEpi2meWave1Payload,
    coerceIntegerInput,
    computeReviewGpuLabel,
    computeReviewModeLabel,
    computeReviewWorkflowLabel,
    isIntegerInRange,
    normalizeBrowserPath,
    normalizeFastqMinimapPreset,
    parentBrowserPath,
    resolveInitialWorkflow,
    initialEpi2meWave1Params,
    resolveWorkflowId,
    type Epi2meWave1ParamsState,
} from './helpers';
import { computeSubmissionBlockers } from './submissionPayload';
import {
    FASTQ_DEFAULT_IGV_REPORT_FLANKING_BP,
    FASTQ_DEFAULT_IGV_REPORT_MAX_SITES,
    FASTQ_DEFAULT_IGV_TRACK_WINDOW_BP,
    FASTQ_DEFAULT_MIN_READ_LENGTH_BP,
    FASTQ_MAX_EXPECTED_PLASMID_SIZE_BP,
    FASTQ_MAX_IGV_REPORT_FLANKING_BP,
    FASTQ_MAX_IGV_REPORT_MAX_SITES,
    FASTQ_MAX_IGV_TRACK_WINDOW_BP,
    FASTQ_MAX_MIN_READ_LENGTH_BP,
    type AssemblyTool,
    type BarcodeKit,
    type CloneFileField,
    type DoradoMode,
    type DoradoModel,
    type DoradoMolecule,
    type FlyeReadQuality,
    type InputSource,
    type MinimapPreset,
    type PathField,
    type PathPickerState,
} from './types';
import { useNanoporeReferenceState } from './useNanoporeReferenceState';
import { useNanoporeSubmission } from './useNanoporeSubmission';

export function useNanoporeTemplateState(initialValues?: Record<string, unknown>) {
    const experimentContext = useGlobalExperimentContext();
    const {
        workspaceId,
        globalExperimentId,
        stateRevisionId,
        selectedDomainExperiment,
        availability,
        contextHref,
    } = experimentContext;
    const exactDomainExperimentId = selectedDomainExperiment?.domain_experiment_id ?? null;
    const exactStateRevisionId = stateRevisionId;
    const { gpuOptions } = useLiveGpuCatalog();

    const [jobName, setJobName] = useState(initialValues?.jobName as string || '');
    const [inputSource, setInputSource] = useState<InputSource>(initialValues?.inputSource as InputSource || 'pod5');
    const [selectedWorkflow, setSelectedWorkflow] = useState<WorkflowKey>(() => resolveInitialWorkflow(initialValues));
    const [workflowNoticeDismissed, setWorkflowNoticeDismissed] = useState(false);
    const [pod5Dir, setPod5Dir] = useState(initialValues?.pod5Dir as string || '');
    const [pod5Uploading, setPod5Uploading] = useState(false);
    const [rawSignalOrigin, setRawSignalOrigin] = useState(false);
    const [bamPath, setBamPath] = useState(initialValues?.bamPath as string || '');
    const [bamForceRealign, setBamForceRealign] = useState<boolean>(
        (initialValues?.bamForceRealign as boolean | undefined)
        ?? (initialValues?.bam_force_realign as boolean | undefined)
        ?? false,
    );
    const [fastqPath, setFastqPath] = useState(initialValues?.fastqPath as string || '');

    const [doradoModel, setDoradoModel] = useState<DoradoModel>(initialValues?.doradoModel as DoradoModel || 'sup');
    const [doradoMolecule, setDoradoMolecule] = useState<DoradoMolecule>(initialValues?.doradoMolecule as DoradoMolecule || (selectedWorkflow === 'rna' ? 'rna' : 'dna'));
    const [doradoMode, setDoradoMode] = useState<DoradoMode>(initialValues?.doradoMode as DoradoMode || 'simplex');
    const [wfCloneBasecallerModel, setWfCloneBasecallerModel] = useState<string | undefined>(
        initialValues?.wfCloneBasecallerModel as string | undefined,
    );
    const cloneModelSchema = ontCloneSchema.properties.wf_clone_basecaller_model;
    const pinnedBasecallerModel = doradoLock.models[doradoMolecule][doradoModel].id;
    const recommendedCloneModel = inputSource === 'pod5' && cloneModelSchema.enum.includes(pinnedBasecallerModel)
        ? pinnedBasecallerModel
        : cloneModelSchema.default;
    const declaredCloneModel = wfCloneBasecallerModel ?? recommendedCloneModel;
    const [duplexPairs, setDuplexPairs] = useState(initialValues?.duplexPairs as string || '');
    const [barcodeKit, setBarcodeKit] = useState<BarcodeKit>((initialValues?.barcodeKit as BarcodeKit | undefined) ?? '');
    const [barcodeBothEnds, setBarcodeBothEnds] = useState(initialValues?.barcodeBothEnds === true);
    const nativeBarcodeKit = barcodeKit.startsWith('SQK-NBD');
    const [sampleSheet, setSampleSheet] = useState(initialValues?.sampleSheet as string || '');
    const [sampleSheetBlocker, setSampleSheetBlocker] = useState('');
    const [selectedModifications, setSelectedModifications] = useState<string[]>(() => parseModifiedBases(initialValues?.modifiedBases as string | undefined));
    const modifiedBases = serializeModifiedBases(selectedModifications);
    const setModifiedBases = (value: string) => setSelectedModifications(parseModifiedBases(value));

    const [minQscore, setMinQscore] = useState<number>((initialValues?.minQscore as number | undefined) ?? 10);
    const [bamMinMapq, setBamMinMapq] = useState<number>(() => {
        const raw = Number((initialValues?.bamMinMapq as number | undefined) ?? (initialValues?.bam_min_mapq as number | undefined) ?? 0);
        if (!Number.isFinite(raw)) return 0;
        return Math.min(60, Math.max(0, Math.round(raw)));
    });
    const [trimAdapters, setTrimAdapters] = useState(doradoMolecule === 'rna' || doradoMode === 'duplex' ? true : initialValues?.trimAdapters !== false);

    const [runModkit, setRunModkit] = useState<boolean>((initialValues?.runModkit as boolean | undefined) ?? false);
    const [runFastqQc, setRunFastqQc] = useState<boolean>(
        (initialValues?.runFastqQc as boolean | undefined)
        ?? (initialValues?.runMultimerQc as boolean | undefined)
        ?? (selectedWorkflow !== 'dna'),
    );
    const savedExpectedSize = initialValues && Object.prototype.hasOwnProperty.call(initialValues, 'expectedPlasmidSize')
        ? initialValues.expectedPlasmidSize
        : initialValues?.expected_plasmid_size;
    const [autoExpectedPlasmidSize, setAutoExpectedPlasmidSize] = useState(savedExpectedSize == null);
    const [expectedPlasmidSize, setExpectedPlasmidSize] = useState<string>(() => savedExpectedSize == null ? '' : String(savedExpectedSize));
    const [minFastqReadLength, setMinFastqReadLength] = useState<number>(() => coerceIntegerInput(
        initialValues?.minFastqReadLength ?? initialValues?.min_fastq_read_length,
        FASTQ_DEFAULT_MIN_READ_LENGTH_BP, 0, FASTQ_MAX_MIN_READ_LENGTH_BP,
    ));
    const [samtoolsConsensusConfig, setSamtoolsConsensusConfig] = useState<string | null>(
        initialValues?.samtools_consensus_config as string | null ?? ontConsensusSchema.properties.samtools_consensus_config.default,
    );
    const [fastqMinimap2Preset, setFastqMinimap2Preset] = useState<MinimapPreset>(() => normalizeFastqMinimapPreset(
        initialValues?.fastqMinimap2Preset ?? initialValues?.fastq_minimap2_preset,
    ));
    const [fastqMinimap2AllowSecondary, setFastqMinimap2AllowSecondary] = useState<boolean>(
        (initialValues?.fastqMinimap2AllowSecondary as boolean | undefined)
        ?? (initialValues?.fastq_minimap2_allow_secondary as boolean | undefined)
        ?? true,
    );
    const [igvTrackWindowBp, setIgvTrackWindowBp] = useState<number>(() => coerceIntegerInput(
        initialValues?.igvTrackWindowBp ?? initialValues?.igv_track_window_bp,
        FASTQ_DEFAULT_IGV_TRACK_WINDOW_BP, 1, FASTQ_MAX_IGV_TRACK_WINDOW_BP,
    ));
    const [igvReportMaxSites, setIgvReportMaxSites] = useState<number>(() => coerceIntegerInput(
        initialValues?.igvReportMaxSites ?? initialValues?.igv_report_max_sites,
        FASTQ_DEFAULT_IGV_REPORT_MAX_SITES, 1, FASTQ_MAX_IGV_REPORT_MAX_SITES,
    ));
    const [igvReportFlankingBp, setIgvReportFlankingBp] = useState<number>(() => coerceIntegerInput(
        initialValues?.igvReportFlankingBp ?? initialValues?.igv_report_flanking_bp,
        FASTQ_DEFAULT_IGV_REPORT_FLANKING_BP, 0, FASTQ_MAX_IGV_REPORT_FLANKING_BP,
    ));
    const [runAssembly, setRunAssembly] = useState(initialValues?.runAssembly as boolean || false);
    const [assemblyTool, setAssemblyTool] = useState<AssemblyTool>(initialValues?.assemblyTool as AssemblyTool || 'flye');
    const [assemblyApproxSize, setAssemblyApproxSize] = useState<number>(initialValues?.assemblyApproxSize as number || 7000);
    const [assemblyCoverage, setAssemblyCoverage] = useState<number>(initialValues?.assemblyCoverage as number || 60);
    const [assemblyTrimLength, setAssemblyTrimLength] = useState<number>(initialValues?.assemblyTrimLength as number || 0);
    const [assemblyMinQuality, setAssemblyMinQuality] = useState<number>(initialValues?.assemblyMinQuality as number ?? 9);
    const [cloneFiles, setCloneFiles] = useState<Record<CloneFileField, string>>(() => ({
        wfClonePrimers: String(initialValues?.wfClonePrimers ?? ''),
        wfCloneInsertReference: String(initialValues?.wfCloneInsertReference ?? ''),
        wfCloneHostReference: String(initialValues?.wfCloneHostReference ?? ''),
        wfCloneRegionsBedfile: String(initialValues?.wfCloneRegionsBedfile ?? ''),
    }));
    const [wfCloneSample, setWfCloneSample] = useState(initialValues?.wfCloneSample as string || '');
    const [wfCloneLargeConstruct, setWfCloneLargeConstruct] = useState(initialValues?.wfCloneLargeConstruct === true);
    const [wfCloneFlyeQuality, setWfCloneFlyeQuality] = useState<FlyeReadQuality>(initialValues?.wfCloneFlyeQuality as FlyeReadQuality || 'nano-hq');
    const [wfCloneNonUniformCoverage, setWfCloneNonUniformCoverage] = useState(initialValues?.wfCloneNonUniformCoverage === true);
    const [wfCloneCanuFast, setWfCloneCanuFast] = useState(initialValues?.wfCloneCanuFast === true);
    const [wfCloneCutsiteMismatch, setWfCloneCutsiteMismatch] = useState<number>(coerceIntegerInput(initialValues?.wfCloneCutsiteMismatch, 1, 0, 10));
    const [wfClonePrimerMismatch, setWfClonePrimerMismatch] = useState<number>(coerceIntegerInput(initialValues?.wfClonePrimerMismatch, 2, 0, 10));
    const [wfCloneExpectedCoverage, setWfCloneExpectedCoverage] = useState<number>(Number(initialValues?.wfCloneExpectedCoverage ?? 95));
    const [wfCloneExpectedIdentity, setWfCloneExpectedIdentity] = useState<number>(Number(initialValues?.wfCloneExpectedIdentity ?? 99));
    const [enableRotatingReferenceFrames, setEnableRotatingReferenceFrames] = useState(initialValues?.enableRotatingReferenceFrames !== false);
    const [rotationScanStepBp, setRotationScanStepBp] = useState(() => coerceIntegerInput(initialValues?.rotationScanStepBp, 1, 1, 10_000));
    const [singleRefSplitMinMapq, setSingleRefSplitMinMapq] = useState(() => coerceIntegerInput(initialValues?.singleRefSplitMinMapq, 20, 0, 60));
    const [singleRefSplitMinSegmentBp, setSingleRefSplitMinSegmentBp] = useState(() => coerceIntegerInput(initialValues?.singleRefSplitMinSegmentBp, 250, 1, 1_000_000));
    const [singleRefSplitMaxQueryGapBp, setSingleRefSplitMaxQueryGapBp] = useState(() => coerceIntegerInput(initialValues?.singleRefSplitMaxQueryGapBp, 500, 0, 1_000_000));
    const [executionTargetId, setExecutionTargetId] = useState<string | null>(() =>
        typeof initialValues?.execution_target_id === 'string' ? initialValues.execution_target_id : null);
    const [initialReturnPolicy, setReturnPolicy] = useState(() => initialValues?.execution_policy
        ? { remote_result_policy: normalizeResultPolicy((initialValues.execution_policy as ExecutionPolicy).remote_result_policy) }
        : newJobExecutionPolicy());
    const [pinnedGpus, setPinnedGpus] = useState<number[]>(() => {
        const raw = (initialValues?.pinnedGpus ?? initialValues?.pinned_gpus ?? initialValues?.pinned_gpu) as unknown;
        if (Array.isArray(raw)) {
            return raw.map((value) => Number(value)).filter((value) => Number.isInteger(value) && value >= 0).sort((a, b) => a - b);
        }
        const single = Number(raw);
        return Number.isInteger(single) && single >= 0 ? [single] : [];
    });

    const [showAdvanced, setShowAdvanced] = useState(false);
    const [batchSizeDraft, setBatchSizeDraft] = useState(String(initialValues?.batchSize ?? ''));
    const batchSize = batchSizeDraft.trim() === '' ? null : Number(batchSizeDraft);
    const validBatchSize = batchSize === null || (Number.isInteger(batchSize) && batchSize >= 0);
    const [emitSummary, setEmitSummary] = useState(initialValues?.emitSummary !== false);
    const [emitMoves, setEmitMoves] = useState(initialValues?.emitMoves !== false);
    const [allowMultiplePod5Runs, setAllowMultiplePod5Runs] = useState(initialValues?.allowMultiplePod5Runs === true);
    const [estimatePolyA, setEstimatePolyA] = useState(initialValues?.estimatePolyA === true);
    const [polyAContext, setPolyAContext] = useState<'molecule_end' | 'plasmid'>(initialValues?.polyAContext === 'plasmid' ? 'plasmid' : 'molecule_end');
    const [polyAFrontFlank, setPolyAFrontFlank] = useState(String(initialValues?.polyAFrontFlank ?? ''));
    const [polyARearFlank, setPolyARearFlank] = useState(String(initialValues?.polyARearFlank ?? ''));
    const basecallDevicesQuery = useQuery({ queryKey: ['ont-basecall-devices', executionTargetId], queryFn: () => fetchOntBasecallDevices(executionTargetId), staleTime: 300_000 });
    const [doradoDevice, setDoradoDevice] = useState<string>(String(initialValues?.doradoDevice ?? ''));
    const effectiveDoradoDevice = doradoDevice || basecallDevicesQuery.data?.default || (executionTargetId ? 'cuda:0' : '');
    const doradoDeviceOptions = [...(basecallDevicesQuery.data?.options ?? [
        { value: 'cpu', label: 'CPU' },
        { value: 'cuda:0', label: 'CUDA (scheduler-assigned GPU)' },
    ])];
    if (effectiveDoradoDevice && !doradoDeviceOptions.some((option) => option.value === effectiveDoradoDevice)) {
        doradoDeviceOptions.push({ value: effectiveDoradoDevice, label: `${effectiveDoradoDevice} (selected)` });
    }
    const [modkitFilterThreshold, setModkitFilterThreshold] = useState<number | null>(
        (initialValues?.modkitFilterThreshold as number | null | undefined) ?? null,
    );
    const [epi2meWave1Params, setEpi2meWave1Params] = useState<Epi2meWave1ParamsState>(() => initialEpi2meWave1Params(initialValues));
    const updateEpi2meWave1Param = <K extends keyof Epi2meWave1ParamsState>(key: K, value: Epi2meWave1ParamsState[K]) => {
        setEpi2meWave1Params((current) => ({ ...current, [key]: value }));
    };
    const epi2meWave1Payload = useMemo(
        () => buildEpi2meWave1Payload(selectedWorkflow, epi2meWave1Params),
        [selectedWorkflow, epi2meWave1Params],
    );
    const [epi2meWave23Params, setEpi2meWave23Params] = useState<Epi2meWave23ParamsState>(() => initialEpi2meWave23Params(initialValues));
    const updateEpi2meWave23Param = <K extends keyof Epi2meWave23ParamsState>(key: K, value: Epi2meWave23ParamsState[K]) => {
        setEpi2meWave23Params((current) => ({ ...current, [key]: value }));
    };
    const epi2meWave23Payload = useMemo(
        () => buildEpi2meWave23Payload(selectedWorkflow, epi2meWave23Params),
        [selectedWorkflow, epi2meWave23Params],
    );
    const [error, setError] = useState<string | null>(null);
    const [pathPicker, setPathPicker] = useState<{ state: PathPickerState; initialPath: string } | null>(null);

    const refs = useNanoporeReferenceState({
        initialValues,
        exactDomainExperimentId,
        exactStateRevisionId,
        canMutateDomain: availability.canMutateDomain,
        availabilityReason: availability.reason,
        selectedWorkflow,
        inputSource,
        runModkit,
        runFastqQc,
    });

    const usesExpectedPlasmidSize = ['dna', 'clone', 'plasmidQc', 'constructScreening', 'fastqQc'].includes(selectedWorkflow);
    const hasValidExpectedPlasmidSize = autoExpectedPlasmidSize || isIntegerInRange(Number(expectedPlasmidSize), 1, FASTQ_MAX_EXPECTED_PLASMID_SIZE_BP);
    const hasValidFastqNumericControls = useMemo(() => (
        hasValidExpectedPlasmidSize
        && isIntegerInRange(minFastqReadLength, 0, FASTQ_MAX_MIN_READ_LENGTH_BP)
        && isIntegerInRange(igvTrackWindowBp, 1, FASTQ_MAX_IGV_TRACK_WINDOW_BP)
        && isIntegerInRange(igvReportMaxSites, 1, FASTQ_MAX_IGV_REPORT_MAX_SITES)
        && isIntegerInRange(igvReportFlankingBp, 0, FASTQ_MAX_IGV_REPORT_FLANKING_BP)
    ), [hasValidExpectedPlasmidSize, igvReportFlankingBp, igvReportMaxSites, igvTrackWindowBp, minFastqReadLength]);

    const canRunModkit = ['modified', 'plasmidQc', 'dna', 'rna', 'clone', 'constructScreening'].includes(selectedWorkflow);
    const polyAEnabled = estimatePolyA && inputSource === 'pod5' && doradoMode === 'simplex';
    const polyAInPlasmid = polyAEnabled && doradoMolecule === 'dna' && polyAContext === 'plasmid';
    const fastqQcSettingAvailable = selectedWorkflow === 'dna' || selectedWorkflow === 'plasmidQc'
        || selectedWorkflow === 'fastqQc'
        || ((selectedWorkflow === 'clone' || selectedWorkflow === 'constructScreening') && inputSource === 'fastq' && !refs.assembleOnly);
    const cloneValidationControlsActive = selectedWorkflow === 'clone'
        || (selectedWorkflow === 'constructScreening' && runAssembly);
    const reviewInputReady = inputSource === 'pod5'
        ? Boolean(pod5Dir.trim())
        : inputSource === 'bam'
            ? Boolean(bamPath.trim())
            : Boolean(fastqPath.trim()) && hasValidFastqNumericControls;
    const reviewReferenceReady = !refs.requiresReference
        || (refs.usesMolBioReceiptLane ? Boolean(refs.selectedMolbioSequenceId && refs.selectedMolbioRevisionId) : Boolean(refs.selectedManagedReference && refs.selectedReferenceIsExactStateMember));

    const submissionBlockers = computeSubmissionBlockers({
        selectedWorkflow, jobName, effectiveDoradoDevice, executionTargetId, inputSource, pinnedGpus,
        pod5Dir, pod5Uploading, barcodeKit, sampleSheetBlocker, doradoMolecule, doradoMode, doradoModel,
        polyAInPlasmid, polyAFrontFlank, polyARearFlank, duplexPairs, selectedModifications,
        canRunModkit, runModkit, modifiedBases, bamPath, fastqPath,
        molbioRevisionPairError: refs.molbioRevisionPairError,
        managedReferenceBlocker: refs.managedReferenceBlocker,
        usesExpectedPlasmidSize, runFastqQc, hasValidExpectedPlasmidSize, hasValidFastqNumericControls, validBatchSize,
    });
    const canSubmit = submissionBlockers.length === 0;
    const reviewBlocker = submissionBlockers[0] ?? null;
    const workflowId = resolveWorkflowId(selectedWorkflow);
    const comparisonPanelSelectable = Boolean(refs.selectedMolbioSequenceId) && ['plasmidQc', 'constructScreening', 'fastqQc'].includes(selectedWorkflow);

    const submission = useNanoporeSubmission({
        workflowId,
        buildRequestInput: {
            jobName, executionTargetId, initialReturnPolicy, effectiveDoradoDevice, inputSource, pinnedGpus,
            minQscore, runModkit, canRunModkit, selectedWorkflow, runFastqQc,
            assembleOnly: refs.assembleOnly, runAssembly, pod5Dir, doradoModel, doradoMode, doradoMolecule,
            modifiedBases, duplexPairs, barcodeKit, nativeBarcodeKit, barcodeBothEnds, sampleSheet,
            trimAdapters, emitSummary, emitMoves, allowMultiplePod5Runs, polyAEnabled, polyAInPlasmid,
            polyAFrontFlank, polyARearFlank, batchSize, bamPath, bamForceRealign, bamMinMapq,
            usesExpectedPlasmidSize, autoExpectedPlasmidSize, expectedPlasmidSize, fastqPath,
            minFastqReadLength, fastqMinimap2Preset, fastqMinimap2AllowSecondary, igvTrackWindowBp,
            igvReportMaxSites, igvReportFlankingBp, cloneFiles, declaredCloneModel, assemblyTool,
            assemblyApproxSize, assemblyCoverage, assemblyTrimLength, assemblyMinQuality,
            wfCloneLargeConstruct, wfCloneFlyeQuality, wfCloneNonUniformCoverage, wfCloneCanuFast,
            wfCloneCutsiteMismatch, wfClonePrimerMismatch, wfCloneExpectedCoverage, wfCloneExpectedIdentity,
            wfCloneSample, samtoolsConsensusConfig, enableRotatingReferenceFrames, rotationScanStepBp,
            singleRefSplitMinMapq, singleRefSplitMinSegmentBp, singleRefSplitMaxQueryGapBp,
            modkitFilterThreshold, exactDomainExperimentId, exactStateRevisionId,
            selectedManagedReferenceId: refs.selectedManagedReference?.revision.id ?? null,
        },
        selectedMolbioSequenceId: refs.selectedMolbioSequenceId,
        selectedMolbioRevisionId: refs.selectedMolbioRevisionId,
        approvedComparisonPanelId: refs.approvedComparisonPanelId,
        comparisonPanelSelectable,
        molbioRevisionPairError: refs.molbioRevisionPairError,
        requiresReference: refs.requiresReference,
        selectedManagedReferenceRevisionId: refs.selectedManagedReferenceRevisionId,
        managedReferenceBlocker: refs.managedReferenceBlocker,
        exactDomainExperimentId,
        exactStateRevisionId,
        hasSelectedManagedReference: Boolean(refs.selectedManagedReference),
        submissionBlockers,
        contextHref,
        setError,
    });

    const getPathFieldValue = (field: PathField): string => {
        if (field === 'pod5Dir') return pod5Dir;
        if (field === 'bamPath') return bamPath;
        if (field === 'fastqPath') return fastqPath;
        return cloneFiles[field];
    };
    const setPathFieldValue = (field: PathField, value: string) => {
        if (field === 'pod5Dir') { setPod5Dir(value); return; }
        if (field === 'bamPath') { setBamPath(value); return; }
        if (field === 'fastqPath') { setFastqPath(value); return; }
        setCloneFiles((current) => ({ ...current, [field]: value }));
    };
    const openPathPicker = (next: PathPickerState) => {
        const currentValue = getPathFieldValue(next.field);
        const initialPath = currentValue
            ? (next.mode === 'directory' ? normalizeBrowserPath(currentValue) : parentBrowserPath(currentValue))
            : '/';
        setPathPicker({ state: next, initialPath });
    };
    const closePathPicker = () => setPathPicker(null);
    const selectPathFromBrowser = (path: string) => {
        if (!pathPicker) return;
        setPathFieldValue(pathPicker.state.field, normalizeBrowserPath(path));
        closePathPicker();
    };

    const selectWorkflow = (workflow: WorkflowKey) => {
        setError(null);
        setSelectedWorkflow(workflow);
        if (workflow === 'clone') {
            setInputSource('fastq'); setDoradoMolecule('dna'); setDoradoMode('simplex');
            setRunAssembly(true); setRunFastqQc(false); setRunModkit(false);
            setBarcodeKit(''); setSampleSheet(''); setShowAdvanced(true);
            return;
        }
        if (workflow === 'plasmidQc' || workflow === 'constructScreening') {
            setInputSource('fastq'); setDoradoMolecule('dna'); setDoradoMode('simplex');
            setRunAssembly(false); setRunFastqQc(true); setRunModkit(false); setBarcodeKit('');
            return;
        }
        if (workflow === 'fastqQc') {
            setInputSource('fastq'); setRunAssembly(false); setRunFastqQc(true); setRunModkit(false); setBarcodeKit('');
            return;
        }
        if (workflow === 'pooledAssignment') {
            setInputSource('fastq'); setRunAssembly(false); setRunFastqQc(false); setRunModkit(false); setBarcodeKit('');
            return;
        }
        if (isEpi2meWorkflowKey(workflow)) {
            setInputSource('fastq'); setDoradoMolecule(workflow === 'transcriptomes' ? 'rna' : 'dna'); setDoradoMode('simplex');
            setRunAssembly(false); setRunFastqQc(false); setRunModkit(false); setBarcodeKit('');
            return;
        }
        setInputSource('pod5'); setRunAssembly(false); setRunFastqQc(false);
        if (workflow === 'rna') {
            setTrimAdapters(true); setDoradoMolecule('rna'); setDoradoMode('simplex');
            setModifiedBases('none'); setBarcodeKit(''); setRunModkit(false);
            return;
        }
        setDoradoMolecule('dna'); setDoradoMode('simplex');
        if (workflow === 'modified') {
            setModifiedBases('5mC_5hmC 6mA'); setBarcodeKit(''); setRunModkit(true);
            return;
        }
        setModifiedBases('none'); setBarcodeKit(''); setRunModkit(false);
    };

    const rawSignalOption = { key: 'blow5' as const, label: 'BLOW5/SLOW5 raw signal' };
    const inputOptions: Array<{ key: InputSource | 'blow5'; label: string }> = selectedWorkflow === 'dna' || selectedWorkflow === 'clone' || selectedWorkflow === 'plasmidQc' || selectedWorkflow === 'constructScreening' || isEpi2meWorkflowKey(selectedWorkflow)
        ? [{ key: 'pod5' as const, label: 'POD5 raw reads' }, rawSignalOption, { key: 'bam' as const, label: 'Existing BAM' }, { key: 'fastq' as const, label: 'FASTQ reads' }]
        : selectedWorkflow === 'modified'
            ? [{ key: 'pod5' as const, label: 'POD5 raw reads' }, rawSignalOption, { key: 'bam' as const, label: 'Existing BAM with MM/ML tags' }]
            : selectedWorkflow === 'pooledAssignment' || selectedWorkflow === 'fastqQc'
                ? [{ key: 'fastq' as const, label: 'FASTQ reads' }]
                : [{ key: 'pod5' as const, label: 'POD5 raw reads' }, rawSignalOption];
    const selectedInputKey: InputSource | 'blow5' = inputSource === 'pod5' && rawSignalOrigin ? 'blow5' : inputSource;

    return {
        experimentContext, workspaceId, globalExperimentId, exactDomainExperimentId, exactStateRevisionId,
        availability, gpuOptions, jobName, setJobName, inputSource, setInputSource,
        selectedWorkflow, workflowNoticeDismissed, setWorkflowNoticeDismissed, selectWorkflow,
        pod5Dir, setPod5Dir, pod5Uploading, setPod5Uploading, rawSignalOrigin, setRawSignalOrigin,
        bamPath, setBamPath, bamForceRealign, setBamForceRealign, fastqPath, setFastqPath,
        doradoModel, setDoradoModel, doradoMolecule, doradoMode, setDoradoMode,
        wfCloneBasecallerModel, setWfCloneBasecallerModel, pinnedBasecallerModel, declaredCloneModel,
        duplexPairs, setDuplexPairs, barcodeKit, setBarcodeKit, barcodeBothEnds, setBarcodeBothEnds,
        nativeBarcodeKit, sampleSheet, setSampleSheet, setSampleSheetBlocker,
        selectedModifications, setSelectedModifications, modifiedBases,
        minQscore, setMinQscore, bamMinMapq, setBamMinMapq, trimAdapters, setTrimAdapters,
        runModkit, setRunModkit, runFastqQc, setRunFastqQc,
        autoExpectedPlasmidSize, setAutoExpectedPlasmidSize, expectedPlasmidSize, setExpectedPlasmidSize,
        minFastqReadLength, setMinFastqReadLength, samtoolsConsensusConfig, setSamtoolsConsensusConfig,
        fastqMinimap2Preset, setFastqMinimap2Preset, fastqMinimap2AllowSecondary, setFastqMinimap2AllowSecondary,
        igvTrackWindowBp, setIgvTrackWindowBp, igvReportMaxSites, setIgvReportMaxSites,
        igvReportFlankingBp, setIgvReportFlankingBp, runAssembly, setRunAssembly,
        assemblyTool, setAssemblyTool, assemblyApproxSize, setAssemblyApproxSize,
        assemblyCoverage, setAssemblyCoverage, assemblyTrimLength, setAssemblyTrimLength,
        assemblyMinQuality, setAssemblyMinQuality, cloneFiles, wfCloneSample, setWfCloneSample,
        wfCloneLargeConstruct, setWfCloneLargeConstruct, wfCloneFlyeQuality, setWfCloneFlyeQuality,
        wfCloneNonUniformCoverage, setWfCloneNonUniformCoverage, wfCloneCanuFast, setWfCloneCanuFast,
        wfCloneCutsiteMismatch, setWfCloneCutsiteMismatch, wfClonePrimerMismatch, setWfClonePrimerMismatch,
        wfCloneExpectedCoverage, setWfCloneExpectedCoverage, wfCloneExpectedIdentity, setWfCloneExpectedIdentity,
        enableRotatingReferenceFrames, setEnableRotatingReferenceFrames,
        rotationScanStepBp, setRotationScanStepBp, singleRefSplitMinMapq, setSingleRefSplitMinMapq,
        singleRefSplitMinSegmentBp, setSingleRefSplitMinSegmentBp,
        singleRefSplitMaxQueryGapBp, setSingleRefSplitMaxQueryGapBp,
        executionTargetId, setExecutionTargetId, initialReturnPolicy, setReturnPolicy,
        pinnedGpus, setPinnedGpus, showAdvanced, setShowAdvanced, batchSizeDraft, setBatchSizeDraft,
        validBatchSize, emitSummary, setEmitSummary, emitMoves, setEmitMoves,
        allowMultiplePod5Runs, setAllowMultiplePod5Runs, estimatePolyA, setEstimatePolyA,
        polyAContext, setPolyAContext, polyAFrontFlank, setPolyAFrontFlank, polyARearFlank, setPolyARearFlank,
        basecallDevicesQuery, setDoradoDevice, effectiveDoradoDevice, doradoDeviceOptions,
        modkitFilterThreshold, setModkitFilterThreshold, error, pathPicker,
        setPathFieldValue, openPathPicker, closePathPicker, selectPathFromBrowser,
        usesExpectedPlasmidSize, canRunModkit, fastqQcSettingAvailable, cloneValidationControlsActive,
        reviewInputReady, reviewReferenceReady, canSubmit, reviewBlocker, comparisonPanelSelectable,
        reviewWorkflowLabel: computeReviewWorkflowLabel(selectedWorkflow),
        reviewModeLabel: computeReviewModeLabel(inputSource, doradoMolecule, doradoMode),
        reviewModelLabel: inputSource === 'pod5' ? doradoModel.toUpperCase() : 'N/A',
        reviewGpuLabel: computeReviewGpuLabel(inputSource, effectiveDoradoDevice, executionTargetId, pinnedGpus),
        reviewReferenceLabel: refs.requiresReference ? (reviewReferenceReady ? 'REFERENCE READY' : 'REFERENCE REQUIRED') : 'REFERENCE OPTIONAL',
        epi2meWave1Params, updateEpi2meWave1Param, epi2meWave1Payload,
        epi2meWave23Params, updateEpi2meWave23Param, epi2meWave23Payload,
        inputOptions, selectedInputKey,
        refs,
        submission,
    };
}
