import { useMemo, useState } from 'react';
import { uploadFile, validateOntReference, type OntBarcodeSampleType } from '../../lib/api';
import OntRunSetupAdaptiveAlignmentSection from './OntRunSetupAdaptiveAlignmentSection';
import OntRunSetupAdvancedSections from './OntRunSetupAdvancedSections';
import OntRunSetupBasecallingSection from './OntRunSetupBasecallingSection';
import OntRunSetupDestinationSection from './OntRunSetupDestinationSection';
import OntRunSetupKitBarcodingSection from './OntRunSetupKitBarcodingSection';
import OntRunSetupOutputSection from './OntRunSetupOutputSection';
import {
    ONT_SETUP_BOUNDS,
    SUBDIR_REGEX,
    buildCriteriaFromForm,
    countNonEmpty,
    emptyRunUntilForm,
    errorDetail,
    filterKitsByCategory,
    getBarcodeSampleError,
    getVisibleExpansionKits,
    parseBarcodeCsvText,
    parseBarcodeSamples,
    type AdaptiveMode,
    type KitCategory,
    type MolbioRefSelection,
    type OntRunSetupWizardProps,
    type RefValidationState,
    type RunUntilFormDraft,
    type TriStateMode,
    type UploadedRefBundle,
} from './ontRunSetupHelpers';
import { buildOntRunIntentPayload } from './ontRunSetupPayload';

export type { OntProjectOption, OntRunSetupWizardProps, OntSampleOption } from './ontRunSetupHelpers';

const INITIAL_VALIDATION: RefValidationState = { loading: false, result: null, error: null };

type OntRunSetupWizardComponentProps = OntRunSetupWizardProps & {
    destinationNote?: string | null;
    initialLinkExpanded?: boolean;
    onCreateExperiment?: (name: string) => Promise<void>;
    creatingExperiment?: boolean;
    createExperimentError?: string | null;
};

export default function OntRunSetupWizard(props: OntRunSetupWizardComponentProps) {
    const {
        projects, selectedProject, choices, destination, destinationsLoading, destinationsError,
        onRetryDestinations, onChooseDestination, destinationNote, initialLinkExpanded,
        onCreateExperiment, creatingExperiment, createExperimentError, exactDomainExperimentId,
        samples, samplesLoadedCount, samplesTotalCount, samplesLoading, samplesHasNextPage,
        samplesFetchingNextPage, samplesErrorMessage, onFetchMoreSamples, selectedSample, onSelectSample,
        selectedDevice, hostInfo, effectiveProtocolOptions, selectedOption, instrumentEvidenceError,
        selectedKit, onSelectKit, selectedExpansionKits, onChangeExpansionKits, selectedProtocolId,
        onSelectProtocolId, basecallingEnabled, onChangeBasecallingEnabled, runHours, onChangeRunHours,
        startPending, onSubmitRun, activeRuns, stopPending, onStopRun, message,
    } = props;

    const [kitCategory, setKitCategory] = useState<KitCategory>('all');
    const [customSampleId, setCustomSampleId] = useState('');
    const [poolOutput, setPoolOutput] = useState(false);

    const [barcodeSampleText, setBarcodeSampleText] = useState('');
    const [barcodeSampleTypes, setBarcodeSampleTypes] = useState<Record<string, OntBarcodeSampleType>>({});
    const [csvImportNote, setCsvImportNote] = useState('');
    const [trimBarcodes, setTrimBarcodes] = useState(false);
    const [barcodesBothEnds, setBarcodesBothEnds] = useState(false);
    const [ignoreUnspecifiedBarcodes, setIgnoreUnspecifiedBarcodes] = useState(false);

    const [basecallQuality, setBasecallQuality] = useState('');
    const [basecallModelVersion, setBasecallModelVersion] = useState('');
    const [basecallDuplex, setBasecallDuplex] = useState(false);
    const [basecallModifications, setBasecallModifications] = useState<string[]>([]);
    const [basecallMinQscore, setBasecallMinQscore] = useState('');
    const [basecallMinDuplexQscore, setBasecallMinDuplexQscore] = useState('');
    const [basecallMinReadLength, setBasecallMinReadLength] = useState('');
    const [basecallMinBases, setBasecallMinBases] = useState('');
    const [basecallMaxBases, setBasecallMaxBases] = useState('');
    const [estimatePolyA, setEstimatePolyA] = useState(false);

    const [alignReference, setAlignReference] = useState<File | null>(null);
    const [alignMolbioRef, setAlignMolbioRef] = useState<MolbioRefSelection | null>(null);
    const [alignBed, setAlignBed] = useState<File | null>(null);
    const [alignUploaded, setAlignUploaded] = useState<UploadedRefBundle | null>(null);
    const [alignValidation, setAlignValidation] = useState<RefValidationState>(INITIAL_VALIDATION);
    const [filterUnaligned, setFilterUnaligned] = useState(false);

    const [adaptiveMode, setAdaptiveMode] = useState<AdaptiveMode>('');
    const [adaptiveReference, setAdaptiveReference] = useState<File | null>(null);
    const [adaptiveMolbioRef, setAdaptiveMolbioRef] = useState<MolbioRefSelection | null>(null);
    const [adaptiveBed, setAdaptiveBed] = useState<File | null>(null);
    const [adaptiveUploaded, setAdaptiveUploaded] = useState<UploadedRefBundle | null>(null);
    const [adaptiveValidation, setAdaptiveValidation] = useState<RefValidationState>(INITIAL_VALIDATION);
    const [autoHandoffEnabled, setAutoHandoffEnabled] = useState(false);
    const [autoHandoffMode, setAutoHandoffMode] = useState<'plasmid_qc' | 'barcode_basecall'>('plasmid_qc');
    const [adaptiveFirstChannel, setAdaptiveFirstChannel] = useState('');
    const [adaptiveLastChannel, setAdaptiveLastChannel] = useState('');
    const [skipRejectedReads, setSkipRejectedReads] = useState(false);
    const [balanceBarcodesText, setBalanceBarcodesText] = useState('');
    const [balanceAfterSeconds, setBalanceAfterSeconds] = useState('');
    const [balanceMinPercent, setBalanceMinPercent] = useState('');

    const [runUntilTab, setRunUntilTab] = useState<'stop' | 'pause'>('stop');
    const [stopCriteriaForm, setStopCriteriaForm] = useState<RunUntilFormDraft>(emptyRunUntilForm);
    const [pauseCriteriaForm, setPauseCriteriaForm] = useState<RunUntilFormDraft>(emptyRunUntilForm);

    const [activeChannelSelection, setActiveChannelSelection] = useState(true);
    const [muxScanPeriod, setMuxScanPeriod] = useState('');
    const [poreReserveMode, setPoreReserveMode] = useState<TriStateMode>('default');
    const [groupChangePeriod, setGroupChangePeriod] = useState('');
    const [startBiasVoltage, setStartBiasVoltage] = useState('');
    const [simulationBulkFile, setSimulationBulkFile] = useState<File | null>(null);

    const [outputPod5, setOutputPod5] = useState(true);
    const [outputFastq, setOutputFastq] = useState(true);
    const [outputFastqCompress, setOutputFastqCompress] = useState(true);
    const [outputBam, setOutputBam] = useState(false);
    const [outputBamPrimaryOnly, setOutputBamPrimaryOnly] = useState(false);
    const [splitFilesByBarcode, setSplitFilesByBarcode] = useState(true);
    const [splitPod5ByBarcode, setSplitPod5ByBarcode] = useState(false);
    const [pod5ReadsPerFile, setPod5ReadsPerFile] = useState('');
    const [pod5BasesPerBatch, setPod5BasesPerBatch] = useState('');
    const [pod5BatchDuration, setPod5BatchDuration] = useState('');
    const [fastqReadsPerFile, setFastqReadsPerFile] = useState('');
    const [fastqBasesPerBatch, setFastqBasesPerBatch] = useState('');
    const [fastqBatchDuration, setFastqBatchDuration] = useState('');
    const [bamReadsPerFile, setBamReadsPerFile] = useState('');
    const [bamBasesPerBatch, setBamBasesPerBatch] = useState('');
    const [bamBatchDuration, setBamBatchDuration] = useState('');
    const [generateBulkFile, setGenerateBulkFile] = useState(false);
    const [bulkFileContent, setBulkFileContent] = useState<string[]>([]);
    const [outputSubdirectory, setOutputSubdirectory] = useState('');

    const kitCatalog = useMemo(() => effectiveProtocolOptions?.kit_catalog ?? [], [effectiveProtocolOptions?.kit_catalog]);
    const expansionCatalog = useMemo(() => effectiveProtocolOptions?.expansion_kit_catalog ?? [], [effectiveProtocolOptions?.expansion_kit_catalog]);
    const availableProtocols = effectiveProtocolOptions?.available_protocols ?? [];
    const availableKits = useMemo(() => effectiveProtocolOptions?.available_kits ?? [], [effectiveProtocolOptions?.available_kits]);
    const outputSubdirectories = effectiveProtocolOptions?.output_subdirectories ?? [];

    const filteredKits = useMemo(
        () => filterKitsByCategory(kitCatalog, availableKits, kitCategory, selectedKit),
        [kitCatalog, availableKits, kitCategory, selectedKit],
    );
    const selectedKitMeta = kitCatalog.find((entry) => entry.id === selectedKit);
    const visibleExpansionKits = useMemo(
        () => getVisibleExpansionKits(expansionCatalog, selectedKitMeta),
        [expansionCatalog, selectedKitMeta],
    );
    const expansionHasBarcoding = selectedExpansionKits.some((ekId) =>
        expansionCatalog.some((ek) => ek.id === ekId && ek.is_barcoding),
    );
    const barcodingKit = Boolean(
        selectedOption?.barcoding_supported
        || (selectedOption?.barcoding_kits_for_selection?.length ?? 0) > 0
        || selectedKitMeta?.is_barcoding
        || expansionHasBarcoding
        || /^SQK-(RBK|NBD)114-(24|96)$/.test(selectedKit),
    );

    const barcodeSamples = useMemo(
        () => parseBarcodeSamples(barcodingKit, barcodeSampleText, barcodeSampleTypes),
        [barcodingKit, barcodeSampleText, barcodeSampleTypes],
    );
    const barcodeSampleError = getBarcodeSampleError(barcodeSamples);

    const handleCsvSampleSheet = async (file: File | null) => {
        if (!file) return;
        try {
            const parsed = parseBarcodeCsvText(await file.text(), barcodeSampleTypes, file.name);
            if (parsed.text !== undefined && parsed.nextTypes) {
                setBarcodeSampleText(parsed.text);
                setBarcodeSampleTypes(parsed.nextTypes);
            }
            setCsvImportNote(parsed.note);
        } catch {
            setCsvImportNote('Could not read the uploaded CSV file.');
        }
    };

    const basecallingChoices = selectedOption?.basecalling_enabled ? selectedOption.basecalling_choices ?? [] : [];
    const activeBasecalling = basecallingChoices.find((choice) => choice.quality === basecallQuality)
        ?? basecallingChoices.find((choice) => choice.default)
        ?? basecallingChoices[0];
    const activeModifications = basecallModifications.filter((id) =>
        activeBasecalling?.modified_bases.some((item) => item.id === id),
    );
    const minQscoreError = basecallMinQscore !== '' && !(Number(basecallMinQscore) >= ONT_SETUP_BOUNDS.minQscoreMin && Number(basecallMinQscore) <= ONT_SETUP_BOUNDS.minQscoreMax)
        ? `Minimum read Q-score must be from ${ONT_SETUP_BOUNDS.minQscoreMin} to ${ONT_SETUP_BOUNDS.minQscoreMax}.` : '';
    const minDuplexQscoreError = basecallDuplex && basecallMinDuplexQscore !== '' && !(Number(basecallMinDuplexQscore) >= ONT_SETUP_BOUNDS.minDuplexQscoreMin && Number(basecallMinDuplexQscore) <= ONT_SETUP_BOUNDS.minDuplexQscoreMax)
        ? `Minimum duplex Q-score must be from ${ONT_SETUP_BOUNDS.minDuplexQscoreMin} to ${ONT_SETUP_BOUNDS.minDuplexQscoreMax}.` : '';
    const subdirError = outputSubdirectory.trim() !== '' && !SUBDIR_REGEX.test(outputSubdirectory.trim())
        ? 'Output subdirectory may only use letters, numbers, ".", "_", or "-" (max 120 chars).' : '';

    const toggleBasecallModification = (id: string) => setBasecallModifications(() => {
        if (activeModifications.includes(id)) return activeModifications.filter((item) => item !== id);
        const base = activeBasecalling?.modified_bases.find((item) => item.id === id)?.canonical_base ?? id;
        return [
            ...activeModifications.filter(
                (item) => (activeBasecalling?.modified_bases.find((other) => other.id === item)?.canonical_base ?? item) !== base,
            ),
            id,
        ];
    });

    const activeAdaptiveMode = activeBasecalling && (adaptiveMode !== 'barcode_balance' || barcodingKit) ? adaptiveMode : '';
    const adaptiveNeedsReference = activeAdaptiveMode === 'enrich' || activeAdaptiveMode === 'deplete';
    const adaptiveError = adaptiveNeedsReference && !adaptiveReference && !adaptiveMolbioRef ? 'Adaptive sampling needs a reference FASTA or MolBio sequence.' : '';
    const adaptiveSummary = activeAdaptiveMode
        ? ` Adaptive sampling: ${activeAdaptiveMode === 'barcode_balance' ? 'balance barcodes' : activeAdaptiveMode}.` : '';
    const basecallingSummary = activeBasecalling
        ? ` Basecalling ${activeBasecalling.quality.toUpperCase()}${activeModifications.length ? `, calling ${activeModifications.join(', ')}` : ''}, minimum Q${basecallMinQscore !== '' ? basecallMinQscore : activeBasecalling.default_min_qscore ?? '?'}.`
        : !basecallingEnabled ? ' Live basecalling: off.' : '';

    const handleValidateFiles = async (
        kind: 'alignment' | 'adaptive',
        refFile: File | null,
        molbioRef: MolbioRefSelection | null,
        bedFile: File | null,
    ) => {
        if (!refFile && !molbioRef) return;
        const setState = kind === 'alignment' ? setAlignValidation : setAdaptiveValidation;
        const setUploaded = kind === 'alignment' ? setAlignUploaded : setAdaptiveUploaded;
        setState({ loading: true, result: null, error: null });
        try {
            const directory = `inputs/ont-${kind === 'alignment' ? 'alignment' : 'adaptive-sampling'}/${crypto.randomUUID()}`;
            const bedPath = bedFile ? (await uploadFile(directory, bedFile)).data.path : undefined;
            if (molbioRef) {
                const res = (await validateOntReference({
                    reference_molbio_sequence_id: molbioRef.id,
                    ...(molbioRef.revision_id ? { reference_molbio_revision_id: molbioRef.revision_id } : {}),
                    ...(bedPath ? { bed_path: bedPath } : {}),
                })).data;
                setState({ loading: false, result: res, error: null });
            } else if (refFile) {
                const refPath = (await uploadFile(directory, refFile)).data.path;
                setUploaded({ refFile, refPath, bedFile, bedPath });
                const res = (await validateOntReference({ reference_path: refPath, ...(bedPath ? { bed_path: bedPath } : {}) })).data;
                setState({ loading: false, result: res, error: null });
            }
        } catch (err) {
            setState({ loading: false, result: null, error: errorDetail(err, 'Reference validation failed.') });
        }
    };

    const runUntilOverrideCount = useMemo(
        () => Object.keys(buildCriteriaFromForm(stopCriteriaForm) ?? {}).length + Object.keys(buildCriteriaFromForm(pauseCriteriaForm) ?? {}).length,
        [stopCriteriaForm, pauseCriteriaForm],
    );
    const sequencingOverrideCount = countNonEmpty([
        !activeChannelSelection, muxScanPeriod, poreReserveMode !== 'default',
        !activeChannelSelection && Boolean(groupChangePeriod.trim()), startBiasVoltage, Boolean(simulationBulkFile),
    ]);
    const outputOverrideCount = countNonEmpty([
        !outputPod5, !outputFastq, outputFastq && !outputFastqCompress, outputBam, outputBam && outputBamPrimaryOnly,
        !splitFilesByBarcode, splitPod5ByBarcode, pod5ReadsPerFile, pod5BasesPerBatch, pod5BatchDuration,
        fastqReadsPerFile, fastqBasesPerBatch, fastqBatchDuration, bamReadsPerFile, bamBasesPerBatch,
        bamBatchDuration, generateBulkFile, outputSubdirectory,
    ]);

    const buildRunIntentPayload = async () => {
        const payload = await buildOntRunIntentPayload({
            exactDomainExperimentId: exactDomainExperimentId ?? '__standalone__',
            domainIntentBlocker: null,
            selectedDevice, selectedOption, selectedSample, customSampleId,
        poolOutput, barcodingKit, expansionHasBarcoding, barcodeSamples, barcodeSampleError, trimBarcodes,
        barcodesBothEnds, ignoreUnspecifiedBarcodes, basecallingEnabled, activeBasecalling, activeModifications,
        basecallMinQscore, minQscoreError, basecallModelVersion, basecallDuplex, basecallMinDuplexQscore,
        minDuplexQscoreError, basecallMinReadLength, basecallMinBases, basecallMaxBases,
        estimatePolyA, activeAdaptiveMode, adaptiveNeedsReference, adaptiveReference, adaptiveMolbioRef,
        adaptiveBed, adaptiveUploaded, adaptiveError, adaptiveFirstChannel, adaptiveLastChannel, skipRejectedReads,
        balanceBarcodesText, balanceAfterSeconds, balanceMinPercent, alignReference, alignMolbioRef, alignBed, alignUploaded,
        filterUnaligned, sequencingOverrideCount, activeChannelSelection, muxScanPeriod, poreReserveMode,
        groupChangePeriod, startBiasVoltage, simulationBulkFile, stopCriteriaForm, pauseCriteriaForm,
        outputOverrideCount, outputPod5, outputFastq, outputFastqCompress, outputBam, outputBamPrimaryOnly,
        splitFilesByBarcode, splitPod5ByBarcode, pod5ReadsPerFile, pod5BasesPerBatch, pod5BatchDuration,
        fastqReadsPerFile, fastqBasesPerBatch, fastqBatchDuration, bamReadsPerFile, bamBasesPerBatch,
        bamBatchDuration, generateBulkFile, bulkFileContent, outputSubdirectory, subdirError,
        autoHandoffEnabled, autoHandoffMode,
        });
        if (!exactDomainExperimentId) {
            const { experiment_group: omittedGroup, ...standalonePayload } = payload;
            void omittedGroup;
            return standalonePayload;
        }
        return payload;
    };

    const blockers = effectiveProtocolOptions?.blockers ?? [];
    const canStart = Boolean(
        !instrumentEvidenceError && selectedDevice?.available_for_run
        && selectedOption && effectiveProtocolOptions?.can_start && !startPending,
    );
    const toggleExpansionKit = (kitId: string) => onChangeExpansionKits(
        selectedExpansionKits.includes(kitId)
            ? selectedExpansionKits.filter((id) => id !== kitId)
            : [...selectedExpansionKits, kitId],
    );
    const toggleBulkContent = (item: string) => setBulkFileContent((prev) =>
        prev.includes(item) ? prev.filter((x) => x !== item) : [...prev, item],
    );
    const showLiveBasecallToggle = Boolean(
        hostInfo?.live_basecalling_supported !== false
        && ((selectedOption && (effectiveProtocolOptions?.basecalling_enabled !== undefined || basecallingChoices.length > 0))
            || (!basecallingEnabled && Boolean(selectedKit))),
    );

    return (
        <div className="space-y-3 rounded-xl border border-[var(--border-primary)] bg-[var(--bg-primary)] p-4">
            <div>
                <h3 className="text-sm font-semibold uppercase tracking-wide text-[var(--text-secondary)]">
                    New sequencing run
                </h3>
                <p className="text-xs text-[var(--text-secondary)]">
                    BNS picks the matching MinKNOW protocol for the kit and flow cell. Basecalling accuracy, modified bases and the read-quality cutoff appear once a kit is chosen.
                </p>
            </div>

            <OntRunSetupDestinationSection
                projects={projects} selectedProject={selectedProject} choices={choices} destination={destination}
                destinationsLoading={destinationsLoading} destinationsError={destinationsError}
                onRetryDestinations={onRetryDestinations} onChooseDestination={onChooseDestination}
                destinationNote={destinationNote} initialLinkExpanded={initialLinkExpanded}
                onCreateExperiment={onCreateExperiment} creatingExperiment={creatingExperiment}
                createExperimentError={createExperimentError} exactDomainExperimentId={exactDomainExperimentId}
                samples={samples} samplesLoadedCount={samplesLoadedCount} samplesTotalCount={samplesTotalCount}
                samplesLoading={samplesLoading} samplesHasNextPage={samplesHasNextPage}
                samplesFetchingNextPage={samplesFetchingNextPage} samplesErrorMessage={samplesErrorMessage}
                onFetchMoreSamples={onFetchMoreSamples} selectedSample={selectedSample} onSelectSample={onSelectSample}
                customSampleId={customSampleId} onChangeCustomSampleId={setCustomSampleId}
                poolOutput={poolOutput} onChangePoolOutput={setPoolOutput}
            />

            <OntRunSetupKitBarcodingSection
                kitCategory={kitCategory} onChangeKitCategory={setKitCategory} kitCatalog={kitCatalog}
                availableKits={availableKits} filteredKits={filteredKits}
                flowCellPresent={effectiveProtocolOptions?.flow_cell_present}
                selectedKit={selectedKit} onSelectKit={onSelectKit} selectedProtocolId={selectedProtocolId}
                onSelectProtocolId={onSelectProtocolId} visibleExpansionKits={visibleExpansionKits}
                selectedExpansionKits={selectedExpansionKits} onToggleExpansionKit={toggleExpansionKit}
                availableProtocols={availableProtocols} barcodingKit={barcodingKit} csvImportNote={csvImportNote}
                onCsvSampleSheet={handleCsvSampleSheet} barcodeSampleText={barcodeSampleText}
                onChangeBarcodeSampleText={setBarcodeSampleText} barcodeSampleError={barcodeSampleError}
                barcodeSamples={barcodeSamples} barcodeSampleTypes={barcodeSampleTypes}
                onChangeBarcodeSampleType={(barcode, sampleType) => setBarcodeSampleTypes((prev) => ({ ...prev, [barcode]: sampleType }))}
                trimBarcodes={trimBarcodes} onChangeTrimBarcodes={setTrimBarcodes}
                barcodesBothEnds={barcodesBothEnds} onChangeBarcodesBothEnds={setBarcodesBothEnds}
                ignoreUnspecifiedBarcodes={ignoreUnspecifiedBarcodes}
                onChangeIgnoreUnspecifiedBarcodes={setIgnoreUnspecifiedBarcodes}
            />

            <label className="block text-xs font-semibold text-[var(--text-secondary)]">Run length (hours)
                <input
                    aria-label="Run length in hours"
                    type="number" min={0.5} max={168} step={0.5} value={runHours}
                    onChange={(event) => onChangeRunHours(Math.min(168, Math.max(0.5, Number(event.target.value) || 24)))}
                    className="mt-1 w-full rounded-lg border border-[var(--border-primary)] bg-[var(--bg-secondary)] px-3 py-2 text-sm text-[var(--text-primary)]"
                />
            </label>

            <OntRunSetupBasecallingSection
                showLiveBasecallToggle={showLiveBasecallToggle} basecallingEnabled={basecallingEnabled}
                onChangeBasecallingEnabled={onChangeBasecallingEnabled} basecallingChoices={basecallingChoices}
                activeBasecalling={activeBasecalling} activeModifications={activeModifications}
                onSelectQuality={(quality) => { setBasecallQuality(quality); setBasecallModelVersion(''); setBasecallMinQscore(''); }}
                basecallModelVersion={basecallModelVersion} onChangeModelVersion={setBasecallModelVersion}
                basecallDuplex={basecallDuplex} onChangeDuplex={setBasecallDuplex}
                onToggleModification={toggleBasecallModification} basecallMinQscore={basecallMinQscore}
                onChangeMinQscore={setBasecallMinQscore} minQscoreError={minQscoreError}
                basecallMinDuplexQscore={basecallMinDuplexQscore} onChangeMinDuplexQscore={setBasecallMinDuplexQscore}
                minDuplexQscoreError={minDuplexQscoreError} basecallMinReadLength={basecallMinReadLength}
                onChangeMinReadLength={setBasecallMinReadLength} basecallMinBases={basecallMinBases}
                onChangeMinBases={setBasecallMinBases} basecallMaxBases={basecallMaxBases}
                onChangeMaxBases={setBasecallMaxBases} estimatePolyA={estimatePolyA}
                onChangeEstimatePolyA={setEstimatePolyA}
            />

            <OntRunSetupAdaptiveAlignmentSection
                hasActiveBasecalling={Boolean(activeBasecalling)} basecallingEnabled={basecallingEnabled}
                barcodingKit={barcodingKit} channelCount={selectedOption?.channel_count}
                activeAdaptiveMode={activeAdaptiveMode} adaptiveNeedsReference={adaptiveNeedsReference}
                adaptiveReference={adaptiveReference} adaptiveMolbioRef={adaptiveMolbioRef}
                adaptiveBed={adaptiveBed} adaptiveValidation={adaptiveValidation}
                adaptiveFirstChannel={adaptiveFirstChannel} adaptiveLastChannel={adaptiveLastChannel}
                skipRejectedReads={skipRejectedReads} adaptiveError={adaptiveError}
                balanceBarcodesText={balanceBarcodesText} balanceAfterSeconds={balanceAfterSeconds}
                balanceMinPercent={balanceMinPercent} onChangeAdaptiveMode={setAdaptiveMode}
                onChangeAdaptiveReference={(file) => { setAdaptiveReference(file); if (file) setAdaptiveMolbioRef(null); setAdaptiveUploaded(null); setAdaptiveValidation(INITIAL_VALIDATION); }}
                onChangeAdaptiveMolbioRef={(seq) => { setAdaptiveMolbioRef(seq); if (seq) setAdaptiveReference(null); setAdaptiveUploaded(null); setAdaptiveValidation(INITIAL_VALIDATION); }}
                onChangeAdaptiveBed={(file) => { setAdaptiveBed(file); setAdaptiveUploaded(null); setAdaptiveValidation(INITIAL_VALIDATION); }}
                onValidateAdaptive={() => void handleValidateFiles('adaptive', adaptiveReference, adaptiveMolbioRef, adaptiveBed)}
                onChangeAdaptiveFirstChannel={setAdaptiveFirstChannel} onChangeAdaptiveLastChannel={setAdaptiveLastChannel}
                onChangeSkipRejectedReads={setSkipRejectedReads} onChangeBalanceBarcodesText={setBalanceBarcodesText}
                onChangeBalanceAfterSeconds={setBalanceAfterSeconds} onChangeBalanceMinPercent={setBalanceMinPercent}
                alignReference={alignReference} alignMolbioRef={alignMolbioRef}
                alignValidation={alignValidation} filterUnaligned={filterUnaligned}
                onChangeAlignReference={(file) => { setAlignReference(file); if (file) setAlignMolbioRef(null); setAlignUploaded(null); setAlignValidation(INITIAL_VALIDATION); }}
                onChangeAlignMolbioRef={(seq) => { setAlignMolbioRef(seq); if (seq) setAlignReference(null); setAlignUploaded(null); setAlignValidation(INITIAL_VALIDATION); }}
                onChangeAlignBed={(file) => { setAlignBed(file); setAlignUploaded(null); setAlignValidation(INITIAL_VALIDATION); }}
                onValidateAlignment={() => void handleValidateFiles('alignment', alignReference, alignMolbioRef, alignBed)}
                onChangeFilterUnaligned={setFilterUnaligned}
            />

            <OntRunSetupAdvancedSections
                runUntilTab={runUntilTab} onChangeRunUntilTab={setRunUntilTab}
                stopCriteriaForm={stopCriteriaForm} onChangeStopCriteriaForm={setStopCriteriaForm}
                pauseCriteriaForm={pauseCriteriaForm} onChangePauseCriteriaForm={setPauseCriteriaForm}
                runUntilOverrideCount={runUntilOverrideCount} sequencingOverrideCount={sequencingOverrideCount}
                activeChannelSelection={activeChannelSelection} onChangeActiveChannelSelection={setActiveChannelSelection}
                muxScanPeriod={muxScanPeriod} onChangeMuxScanPeriod={setMuxScanPeriod}
                poreReserveMode={poreReserveMode} onChangePoreReserveMode={setPoreReserveMode}
                groupChangePeriod={groupChangePeriod} onChangeGroupChangePeriod={setGroupChangePeriod}
                startBiasVoltage={startBiasVoltage} onChangeStartBiasVoltage={setStartBiasVoltage}
                isSimulatedDevice={selectedDevice?.is_simulated} onChangeSimulationBulkFile={setSimulationBulkFile}
            />

            <OntRunSetupOutputSection
                outputOverrideCount={outputOverrideCount} outputPod5={outputPod5} onChangeOutputPod5={setOutputPod5}
                outputFastq={outputFastq} onChangeOutputFastq={setOutputFastq}
                outputFastqCompress={outputFastqCompress} onChangeOutputFastqCompress={setOutputFastqCompress}
                outputBam={outputBam} onChangeOutputBam={setOutputBam}
                outputBamPrimaryOnly={outputBamPrimaryOnly} onChangeOutputBamPrimaryOnly={setOutputBamPrimaryOnly}
                splitFilesByBarcode={splitFilesByBarcode} onChangeSplitFilesByBarcode={setSplitFilesByBarcode}
                splitPod5ByBarcode={splitPod5ByBarcode} onChangeSplitPod5ByBarcode={setSplitPod5ByBarcode}
                pod5ReadsPerFile={pod5ReadsPerFile} onChangePod5ReadsPerFile={setPod5ReadsPerFile}
                pod5BasesPerBatch={pod5BasesPerBatch} onChangePod5BasesPerBatch={setPod5BasesPerBatch}
                pod5BatchDuration={pod5BatchDuration} onChangePod5BatchDuration={setPod5BatchDuration}
                fastqReadsPerFile={fastqReadsPerFile} onChangeFastqReadsPerFile={setFastqReadsPerFile}
                fastqBasesPerBatch={fastqBasesPerBatch} onChangeFastqBasesPerBatch={setFastqBasesPerBatch}
                fastqBatchDuration={fastqBatchDuration} onChangeFastqBatchDuration={setFastqBatchDuration}
                bamReadsPerFile={bamReadsPerFile} onChangeBamReadsPerFile={setBamReadsPerFile}
                bamBasesPerBatch={bamBasesPerBatch} onChangeBamBasesPerBatch={setBamBasesPerBatch}
                bamBatchDuration={bamBatchDuration} onChangeBamBatchDuration={setBamBatchDuration}
                generateBulkFile={generateBulkFile} onChangeGenerateBulkFile={setGenerateBulkFile}
                bulkFileContent={bulkFileContent} onToggleBulkContent={toggleBulkContent}
                outputSubdirectories={outputSubdirectories} outputSubdirectory={outputSubdirectory}
                onChangeOutputSubdirectory={setOutputSubdirectory} subdirError={subdirError}
            />

            <div className="space-y-2 rounded-lg border border-[var(--border-primary)] bg-[var(--bg-secondary)] p-3 text-xs text-[var(--text-secondary)]">
                <label className="flex items-center gap-2 font-semibold text-[var(--text-primary)]">
                    <input
                        type="checkbox"
                        aria-label="Auto-prepare post-run analysis handoff"
                        checked={autoHandoffEnabled}
                        onChange={(e) => setAutoHandoffEnabled(e.target.checked)}
                    />
                    Auto-prepare post-run analysis handoff when sequencing completes
                </label>
                {autoHandoffEnabled ? (
                    <label className="block">Handoff target
                        <select
                            aria-label="Auto-handoff mode"
                            value={autoHandoffMode}
                            onChange={(e) => setAutoHandoffMode(e.target.value as 'plasmid_qc' | 'barcode_basecall')}
                            className="mt-1 w-full rounded border border-[var(--border-primary)] bg-[var(--bg-primary)] px-2 py-1 text-xs text-[var(--text-primary)]"
                        >
                            <option value="plasmid_qc">Plasmid Validation QC (passing FASTQ)</option>
                            <option value="barcode_basecall">Barcode Basecall &amp; Demux (POD5)</option>
                        </select>
                    </label>
                ) : null}
            </div>

            <div className="rounded-lg border border-[var(--border-primary)] bg-[var(--bg-secondary)] p-3 text-xs text-[var(--text-secondary)]">
                {selectedOption
                    ? `${selectedOption.protocol_label} · basecalling ${selectedOption.basecalling_enabled ? 'on' : 'off'}`
                    : selectedKit
                        ? 'MinKNOW has no sequencing protocol for this kit and flow cell.'
                        : 'Choose a kit to prepare the run.'}
                {blockers.length ? <div className="mt-2 text-[var(--warning)]">Not ready: {blockers.join(', ')}</div> : null}
            </div>

            <button
                type="button"
                disabled={!canStart}
                onClick={() => {
                    if (window.confirm(`Start sequencing on ${selectedDevice?.position} with ${selectedKit} for ${runHours} h?${basecallingSummary}${adaptiveSummary} This uses the flow cell.`)) {
                        onSubmitRun(buildRunIntentPayload);
                    }
                }}
                className="rounded-lg bg-[var(--accent-primary)] px-4 py-2 text-sm font-semibold text-[var(--text-on-accent)] disabled:cursor-not-allowed disabled:opacity-50"
            >
                {startPending ? 'Starting…' : 'Start sequencing'}
            </button>

            {activeRuns.map((run) => (
                <button
                    key={run.run_id}
                    type="button"
                    disabled={stopPending || run.status === 'stopping'}
                    onClick={() => {
                        if (window.confirm(`Stop run ${run.run_id}? Data collected so far is kept.`)) {
                            onStopRun(run.run_id);
                        }
                    }}
                    className="w-full rounded-lg border border-[color-mix(in_srgb,var(--error)_50%,transparent)] px-4 py-2 text-sm font-semibold text-[var(--error)] hover:bg-[color-mix(in_srgb,var(--error)_10%,transparent)] disabled:cursor-not-allowed disabled:opacity-50"
                >
                    {run.status === 'stopping' ? `Stopping ${run.run_id}…` : `Stop run ${run.run_id} (${run.status})`}
                </button>
            ))}

            {message ? <p className="text-xs text-[var(--text-secondary)]">{message}</p> : null}
        </div>
    );
}
