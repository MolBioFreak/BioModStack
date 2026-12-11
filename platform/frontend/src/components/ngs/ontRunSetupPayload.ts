import {
    uploadFile,
    type OntBarcodeSampleInput,
    type OntLiveDevice,
    type OntProtocolOption,
    type OntRunIntentPayload,
} from '../../lib/api';
import {
    buildCriteriaFromForm,
    type AdaptiveMode,
    type MolbioRefSelection,
    type OntSampleOption,
    type RunUntilFormDraft,
    type TriStateMode,
    type UploadedRefBundle,
} from './ontRunSetupHelpers';

export interface OntRunIntentBuilderInput {
    exactDomainExperimentId: string | null;
    domainIntentBlocker: string | null;
    selectedDevice?: OntLiveDevice;
    selectedOption?: OntProtocolOption;
    selectedSample: OntSampleOption | null;
    customSampleId: string;
    poolOutput: boolean;
    barcodingKit: boolean;
    expansionHasBarcoding: boolean;
    barcodeSamples: OntBarcodeSampleInput[];
    barcodeSampleError: string;
    trimBarcodes: boolean;
    barcodesBothEnds: boolean;
    ignoreUnspecifiedBarcodes: boolean;
    basecallingEnabled: boolean;
    activeBasecalling?: NonNullable<OntProtocolOption['basecalling_choices']>[number];
    activeModifications: string[];
    basecallMinQscore: string;
    minQscoreError: string;
    basecallModelVersion: string;
    basecallDuplex: boolean;
    basecallMinDuplexQscore: string;
    minDuplexQscoreError: string;
    basecallMinReadLength: string;
    basecallMinBases: string;
    basecallMaxBases: string;
    estimatePolyA: boolean;
    activeAdaptiveMode: AdaptiveMode;
    adaptiveNeedsReference: boolean;
    adaptiveReference: File | null;
    adaptiveMolbioRef?: MolbioRefSelection | null;
    adaptiveBed: File | null;
    adaptiveUploaded: UploadedRefBundle | null;
    adaptiveError: string;
    adaptiveFirstChannel: string;
    adaptiveLastChannel: string;
    skipRejectedReads: boolean;
    balanceBarcodesText: string;
    balanceAfterSeconds: string;
    balanceMinPercent: string;
    alignReference: File | null;
    alignMolbioRef?: MolbioRefSelection | null;
    alignBed: File | null;
    alignUploaded: UploadedRefBundle | null;
    filterUnaligned: boolean;
    sequencingOverrideCount: number;
    activeChannelSelection: boolean;
    muxScanPeriod: string;
    poreReserveMode: TriStateMode;
    groupChangePeriod: string;
    startBiasVoltage: string;
    simulationBulkFile: File | null;
    stopCriteriaForm: RunUntilFormDraft;
    pauseCriteriaForm: RunUntilFormDraft;
    outputOverrideCount: number;
    outputPod5: boolean;
    outputFastq: boolean;
    outputFastqCompress: boolean;
    outputBam: boolean;
    outputBamPrimaryOnly: boolean;
    splitFilesByBarcode: boolean;
    splitPod5ByBarcode: boolean;
    pod5ReadsPerFile: string;
    pod5BasesPerBatch: string;
    pod5BatchDuration: string;
    fastqReadsPerFile: string;
    fastqBasesPerBatch: string;
    fastqBatchDuration: string;
    bamReadsPerFile: string;
    bamBasesPerBatch: string;
    bamBatchDuration: string;
    generateBulkFile: boolean;
    bulkFileContent: string[];
    outputSubdirectory: string;
    subdirError: string;
    autoHandoffEnabled?: boolean;
    autoHandoffMode?: 'plasmid_qc' | 'barcode_basecall';
}

export async function buildOntRunIntentPayload(input: OntRunIntentBuilderInput): Promise<OntRunIntentPayload> {
    if (!input.exactDomainExperimentId || input.domainIntentBlocker) {
        throw new Error(input.domainIntentBlocker ?? 'Choose an Experiment to start sequencing.');
    }
    if (!input.selectedDevice?.position || !input.selectedOption) {
        throw new Error('No server-issued protocol option is available');
    }
    if (input.barcodeSampleError) throw new Error(input.barcodeSampleError);
    if (input.minQscoreError) throw new Error(input.minQscoreError);
    if (input.minDuplexQscoreError) throw new Error(input.minDuplexQscoreError);
    if (input.adaptiveError) throw new Error(input.adaptiveError);
    if (input.subdirError) throw new Error(input.subdirError);

    let adaptiveSampling: OntRunIntentPayload['adaptive_sampling'];
    if (input.activeAdaptiveMode) {
        adaptiveSampling = { mode: input.activeAdaptiveMode };
        if (input.adaptiveNeedsReference) {
            if (input.adaptiveMolbioRef) {
                adaptiveSampling.reference_molbio_sequence_id = input.adaptiveMolbioRef.id;
                if (input.adaptiveMolbioRef.revision_id) {
                    adaptiveSampling.reference_molbio_revision_id = input.adaptiveMolbioRef.revision_id;
                }
                if (input.adaptiveBed) {
                    const directory = `inputs/ont-adaptive-sampling/${crypto.randomUUID()}`;
                    adaptiveSampling.bed_path = (await uploadFile(directory, input.adaptiveBed)).data.path;
                }
            } else if (input.adaptiveReference) {
                if (
                    input.adaptiveUploaded
                    && input.adaptiveUploaded.refFile === input.adaptiveReference
                    && input.adaptiveUploaded.bedFile === input.adaptiveBed
                ) {
                    adaptiveSampling.reference_path = input.adaptiveUploaded.refPath;
                    if (input.adaptiveUploaded.bedPath) adaptiveSampling.bed_path = input.adaptiveUploaded.bedPath;
                } else {
                    const directory = `inputs/ont-adaptive-sampling/${crypto.randomUUID()}`;
                    adaptiveSampling.reference_path = (await uploadFile(directory, input.adaptiveReference)).data.path;
                    if (input.adaptiveBed) adaptiveSampling.bed_path = (await uploadFile(directory, input.adaptiveBed)).data.path;
                }
            }
        }
        if (input.adaptiveFirstChannel.trim() !== '') adaptiveSampling.first_channel = Number(input.adaptiveFirstChannel);
        if (input.adaptiveLastChannel.trim() !== '') adaptiveSampling.last_channel = Number(input.adaptiveLastChannel);
        if (input.skipRejectedReads) adaptiveSampling.skip_rejected_reads = true;
        if (input.activeAdaptiveMode === 'barcode_balance') {
            const bcList = input.balanceBarcodesText.split(/[,\s]+/).map((s) => s.trim()).filter(Boolean);
            if (bcList.length) adaptiveSampling.barcode_balance_barcodes = bcList;
            if (input.balanceAfterSeconds.trim() !== '') adaptiveSampling.barcode_balance_after_seconds = Math.round(Number(input.balanceAfterSeconds));
            if (input.balanceMinPercent.trim() !== '') adaptiveSampling.barcode_balance_min_percent = Math.round(Number(input.balanceMinPercent));
        }
    }

    let alignment: OntRunIntentPayload['alignment'];
    if (input.basecallingEnabled && (input.alignReference || input.alignMolbioRef)) {
        if (input.alignMolbioRef) {
            let bedPath: string | undefined;
            if (input.alignBed) {
                const directory = `inputs/ont-alignment/${crypto.randomUUID()}`;
                bedPath = (await uploadFile(directory, input.alignBed)).data.path;
            }
            alignment = {
                reference_molbio_sequence_id: input.alignMolbioRef.id,
                ...(input.alignMolbioRef.revision_id ? { reference_molbio_revision_id: input.alignMolbioRef.revision_id } : {}),
                ...(bedPath ? { bed_path: bedPath } : {}),
                ...(input.filterUnaligned ? { filter_unaligned: true } : {}),
            };
        } else if (input.alignReference) {
            let refPath: string;
            let bedPath: string | undefined;
            if (input.alignUploaded && input.alignUploaded.refFile === input.alignReference && input.alignUploaded.bedFile === input.alignBed) {
                refPath = input.alignUploaded.refPath;
                bedPath = input.alignUploaded.bedPath;
            } else {
                const directory = `inputs/ont-alignment/${crypto.randomUUID()}`;
                refPath = (await uploadFile(directory, input.alignReference)).data.path;
                if (input.alignBed) bedPath = (await uploadFile(directory, input.alignBed)).data.path;
            }
            alignment = {
                reference_path: refPath,
                ...(bedPath ? { bed_path: bedPath } : {}),
                ...(input.filterUnaligned ? { filter_unaligned: true } : {}),
            };
        }
    }

    let basecalling: OntRunIntentPayload['basecalling'];
    if (!input.basecallingEnabled) {
        basecalling = { enabled: false };
    } else if (input.activeBasecalling) {
        basecalling = {
            quality: input.activeBasecalling.quality,
            modified_bases: input.activeModifications,
            ...(input.basecallMinQscore !== '' ? { min_qscore: Number(input.basecallMinQscore) } : {}),
            ...(input.basecallModelVersion ? { model_version: input.basecallModelVersion } : {}),
            ...(input.basecallDuplex ? { duplex: true } : {}),
            ...(input.basecallDuplex && input.basecallMinDuplexQscore !== '' ? { min_duplex_qscore: Number(input.basecallMinDuplexQscore) } : {}),
            ...(input.basecallMinReadLength ? { min_read_length: Number(input.basecallMinReadLength) } : {}),
            ...(input.basecallMinBases.trim() !== '' ? { min_bases: Math.round(Number(input.basecallMinBases)) } : {}),
            ...(input.basecallMaxBases.trim() !== '' ? { max_bases: Math.round(Number(input.basecallMaxBases)) } : {}),
            ...(input.estimatePolyA ? { estimate_poly_a: true } : {}),
        };
    }

    let barcoding: OntRunIntentPayload['barcoding'];
    if (input.barcodingKit && (input.trimBarcodes || input.barcodesBothEnds || input.ignoreUnspecifiedBarcodes || input.expansionHasBarcoding)) {
        const kits = input.selectedOption.barcoding_kits_for_selection?.length
            ? input.selectedOption.barcoding_kits_for_selection
            : undefined;
        barcoding = {
            enabled: true,
            ...(kits ? { kits } : {}),
            ...(input.trimBarcodes ? { trim_barcodes: true } : {}),
            ...(input.barcodesBothEnds ? { barcodes_both_ends: true } : {}),
            ...(input.ignoreUnspecifiedBarcodes ? { ignore_unspecified_barcodes: true } : {}),
        };
    }

    let sequencing: OntRunIntentPayload['sequencing'];
    if (input.sequencingOverrideCount > 0) {
        let simulationPath: string | undefined;
        if (input.simulationBulkFile) {
            const directory = `inputs/ont-simulation/${crypto.randomUUID()}`;
            simulationPath = (await uploadFile(directory, input.simulationBulkFile)).data.path;
        }
        sequencing = {
            ...(!input.activeChannelSelection ? { active_channel_selection: false } : {}),
            ...(input.muxScanPeriod.trim() !== '' ? { mux_scan_period: Number(input.muxScanPeriod) } : {}),
            ...(input.poreReserveMode !== 'default' ? { pore_reserve: input.poreReserveMode === 'on' } : {}),
            ...(!input.activeChannelSelection && input.groupChangePeriod.trim() !== '' ? { group_change_period: Number(input.groupChangePeriod) } : {}),
            ...(input.startBiasVoltage.trim() !== '' ? { start_bias_voltage: Math.round(Number(input.startBiasVoltage)) } : {}),
            ...(simulationPath ? { simulation_path: simulationPath } : {}),
        };
    }

    const stopCriteria = buildCriteriaFromForm(input.stopCriteriaForm);
    const pauseCriteria = buildCriteriaFromForm(input.pauseCriteriaForm);
    const runUntil: OntRunIntentPayload['run_until'] = (stopCriteria || pauseCriteria)
        ? {
            ...(stopCriteria ? { stop_criteria: stopCriteria } : {}),
            ...(pauseCriteria ? { pause_criteria: pauseCriteria } : {}),
        }
        : undefined;

    let output: OntRunIntentPayload['output'];
    if (input.outputOverrideCount > 0) {
        const posInt = (s: string) => (s.trim() !== '' && Number(s) > 0 ? Math.round(Number(s)) : undefined);
        if (posInt(input.pod5ReadsPerFile) && posInt(input.pod5BasesPerBatch)) {
            throw new Error('POD5 reads/file and bases/batch are mutually exclusive in MinKNOW.');
        }
        if (posInt(input.fastqReadsPerFile) && posInt(input.fastqBasesPerBatch)) {
            throw new Error('FASTQ reads/file and bases/batch are mutually exclusive in MinKNOW.');
        }
        if (posInt(input.bamReadsPerFile) && posInt(input.bamBasesPerBatch)) {
            throw new Error('BAM reads/file and bases/batch are mutually exclusive in MinKNOW.');
        }
        output = {
            ...(!input.outputPod5 ? { pod5: false } : {}),
            ...(!input.outputFastq ? { fastq: false } : {}),
            ...(input.outputFastq && !input.outputFastqCompress ? { fastq_compress: false } : {}),
            ...(input.outputBam ? { bam: true } : {}),
            ...(input.outputBam && input.outputBamPrimaryOnly ? { bam_only_primary_alignment: true } : {}),
            ...(!input.splitFilesByBarcode ? { split_files_by_barcode: false } : {}),
            ...(input.splitPod5ByBarcode ? { split_pod5_files_by_barcode: true } : {}),
            ...(posInt(input.pod5ReadsPerFile) ? { pod5_reads_per_file: posInt(input.pod5ReadsPerFile) } : {}),
            ...(posInt(input.pod5BasesPerBatch) ? { pod5_bases_per_batch: posInt(input.pod5BasesPerBatch) } : {}),
            ...(posInt(input.pod5BatchDuration) ? { pod5_batch_duration: posInt(input.pod5BatchDuration) } : {}),
            ...(posInt(input.fastqReadsPerFile) ? { fastq_reads_per_file: posInt(input.fastqReadsPerFile) } : {}),
            ...(posInt(input.fastqBasesPerBatch) ? { fastq_bases_per_batch: posInt(input.fastqBasesPerBatch) } : {}),
            ...(posInt(input.fastqBatchDuration) ? { fastq_batch_duration: posInt(input.fastqBatchDuration) } : {}),
            ...(posInt(input.bamReadsPerFile) ? { bam_reads_per_file: posInt(input.bamReadsPerFile) } : {}),
            ...(posInt(input.bamBasesPerBatch) ? { bam_bases_per_batch: posInt(input.bamBasesPerBatch) } : {}),
            ...(posInt(input.bamBatchDuration) ? { bam_batch_duration: posInt(input.bamBatchDuration) } : {}),
            ...(input.generateBulkFile ? { generate_bulk_file: true } : {}),
            ...(input.generateBulkFile && input.bulkFileContent.length ? { bulk_file_content: input.bulkFileContent } : {}),
            ...(input.outputSubdirectory.trim() ? { output_subdirectory: input.outputSubdirectory.trim() } : {}),
        };
    }

    const effectiveSampleId = input.selectedSample?.id ?? (input.customSampleId.trim() || undefined);

    return {
        option_id: input.selectedOption.option_id,
        option_receipt_id: input.selectedOption.option_receipt_id,
        sample_id: effectiveSampleId,
        experiment_group: input.exactDomainExperimentId,
        ...(input.poolOutput ? { pool_output: true } : {}),
        ...(input.barcodeSamples.length ? { barcode_samples: input.barcodeSamples } : {}),
        ...(basecalling ? { basecalling } : {}),
        ...(barcoding ? { barcoding } : {}),
        ...(alignment ? { alignment } : {}),
        ...(adaptiveSampling ? { adaptive_sampling: adaptiveSampling } : {}),
        ...(sequencing ? { sequencing } : {}),
        ...(runUntil ? { run_until: runUntil } : {}),
        ...(output ? { output } : {}),
        ...(input.autoHandoffEnabled ? {
            auto_handoff: {
                enabled: true,
                mode: input.autoHandoffMode ?? 'plasmid_qc',
                ...(input.autoHandoffMode !== 'barcode_basecall' && (input.alignMolbioRef ?? input.adaptiveMolbioRef) ? {
                    reference_molbio_sequence_id: (input.alignMolbioRef ?? input.adaptiveMolbioRef)!.id,
                } : {}),
            },
        } : {}),
    };
}
