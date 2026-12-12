import { prepareExecutionPlacement } from '../../../lib/api';
import { modifiedBasesBlocker } from '../../../lib/doradoModifiedBases';
import { type ExecutionPolicy } from '../../../lib/executionPolicy';
import { buildNanoporeOperatorStageParams } from '../../../lib/nanoporeLaunchPayload';
import { type WorkflowKey } from '../../../components/ngs/NanoporeWorkflowChooser';
import { polyAFlank } from './helpers';
import {
    type AssemblyTool,
    type BarcodeKit,
    type CloneFileField,
    type DoradoMode,
    type DoradoModel,
    type DoradoMolecule,
    type FlyeReadQuality,
    type InputSource,
    type MinimapPreset,
} from './types';

export interface NanoporeBlockerInput {
    selectedWorkflow: WorkflowKey;
    jobName: string;
    effectiveDoradoDevice: string;
    executionTargetId: string | null;
    inputSource: InputSource;
    pinnedGpus: number[];
    pod5Dir: string;
    pod5Uploading: boolean;
    barcodeKit: BarcodeKit;
    sampleSheetBlocker: string;
    doradoMolecule: DoradoMolecule;
    doradoMode: DoradoMode;
    doradoModel: DoradoModel;
    polyAInPlasmid: boolean;
    polyAFrontFlank: string;
    polyARearFlank: string;
    duplexPairs: string;
    selectedModifications: string[];
    canRunModkit: boolean;
    runModkit: boolean;
    modifiedBases: string;
    bamPath: string;
    fastqPath: string;
    molbioRevisionPairError: string | null;
    managedReferenceBlocker: string | null;
    usesExpectedPlasmidSize: boolean;
    runFastqQc: boolean;
    hasValidExpectedPlasmidSize: boolean;
    hasValidFastqNumericControls: boolean;
    validBatchSize: boolean;
}

export function computeSubmissionBlockers(input: NanoporeBlockerInput): string[] {
    const blockers: string[] = [];
    if (input.selectedWorkflow === 'pooledAssignment') blockers.push('Use the pooled assignment panel to submit this workflow.');
    if (!input.jobName.trim()) blockers.push('Enter a job name.');
    if (input.effectiveDoradoDevice !== 'cpu' && !input.executionTargetId && input.inputSource !== 'fastq' && input.pinnedGpus.length > 1) blockers.push('Select one GPU or Scheduler auto before submitting this NGS job.');
    if (input.inputSource === 'pod5' && !input.pod5Dir.trim()) blockers.push('Please specify a POD5 data directory.');
    if (input.inputSource === 'pod5' && input.pod5Uploading) blockers.push('Wait for the POD5 upload to finish.');
    if (input.inputSource === 'pod5' && input.barcodeKit && input.sampleSheetBlocker) blockers.push(input.sampleSheetBlocker);
    if (input.inputSource === 'pod5' && input.doradoMolecule === 'rna' && input.doradoMode === 'duplex') blockers.push('RNA duplex is unsupported by the locked Dorado runtime.');
    if (input.polyAInPlasmid && ![input.polyAFrontFlank, input.polyARearFlank].every((value) => /^[ACGT]{6,200}$/.test(polyAFlank(value)))) blockers.push('Paste the sequence just before and just after the poly(A) tail (6 to 200 bases, ACGT).');
    if (input.inputSource === 'pod5' && input.doradoMode === 'duplex' && !input.duplexPairs.trim()) blockers.push('Duplex basecalling requires a confined read-pairs file.');
    if (input.inputSource === 'pod5' && input.doradoMode === 'duplex' && input.barcodeKit) blockers.push('Barcode classification and duplex cannot be combined in the locked runtime.');
    const modificationBlocker = input.inputSource === 'pod5' ? modifiedBasesBlocker(input.selectedModifications, input.doradoMolecule, input.doradoModel, input.doradoMode) : null;
    if (modificationBlocker) blockers.push(modificationBlocker);
    if (input.inputSource === 'pod5' && input.canRunModkit && input.runModkit && input.modifiedBases === 'none') blockers.push(input.doradoMolecule === 'rna' ? 'Choose a modification model before generating modification tables.' : 'Choose a modification model before generating methylation tables.');
    if (input.inputSource === 'fastq' && input.canRunModkit && input.runModkit) blockers.push('FASTQ has no MM/ML modification probabilities. Disable methylation tables or select tagged BAM/POD5.');
    if (input.inputSource === 'bam' && !input.bamPath.trim()) blockers.push('Please specify a BAM file path.');
    if (input.inputSource === 'fastq' && !input.fastqPath.trim()) blockers.push('Please specify a FASTQ file path.');
    if (input.inputSource === 'fastq' && !['dna', 'clone', 'plasmidQc', 'constructScreening', 'fastqQc', 'pooledAssignment'].includes(input.selectedWorkflow)) blockers.push('The selected workflow does not accept FASTQ input.');
    if (input.molbioRevisionPairError) blockers.push(input.molbioRevisionPairError);
    if (input.managedReferenceBlocker) blockers.push(input.managedReferenceBlocker);
    if (input.usesExpectedPlasmidSize && input.runFastqQc && !input.hasValidExpectedPlasmidSize) blockers.push('Expected plasmid size must be Auto or an integer within the displayed bounds.');
    if (input.inputSource === 'fastq' && !input.hasValidFastqNumericControls) blockers.push('FASTQ QC numeric controls must be finite integers within the displayed bounds.');
    if (input.inputSource === 'pod5' && !input.validBatchSize) blockers.push('Dorado batch size must be 0 (native auto) or a positive integer; leave blank for the default.');
    return [...new Set(blockers)];
}

export interface NanoporeBuildRequestInput {
    jobName: string;
    executionTargetId: string | null;
    initialReturnPolicy: ExecutionPolicy;
    effectiveDoradoDevice: string;
    inputSource: InputSource;
    pinnedGpus: number[];
    minQscore: number;
    runModkit: boolean;
    canRunModkit: boolean;
    selectedWorkflow: WorkflowKey;
    runFastqQc: boolean;
    assembleOnly: boolean;
    runAssembly: boolean;
    pod5Dir: string;
    doradoModel: DoradoModel;
    doradoMode: DoradoMode;
    doradoMolecule: DoradoMolecule;
    modifiedBases: string;
    duplexPairs: string;
    barcodeKit: BarcodeKit;
    nativeBarcodeKit: boolean;
    barcodeBothEnds: boolean;
    sampleSheet: string;
    trimAdapters: boolean;
    emitSummary: boolean;
    emitMoves: boolean;
    allowMultiplePod5Runs: boolean;
    polyAEnabled: boolean;
    polyAInPlasmid: boolean;
    polyAFrontFlank: string;
    polyARearFlank: string;
    batchSize: number | null;
    bamPath: string;
    bamForceRealign: boolean;
    bamMinMapq: number;
    usesExpectedPlasmidSize: boolean;
    autoExpectedPlasmidSize: boolean;
    expectedPlasmidSize: string;
    fastqPath: string;
    minFastqReadLength: number;
    fastqMinimap2Preset: MinimapPreset;
    fastqMinimap2AllowSecondary: boolean;
    igvTrackWindowBp: number;
    igvReportMaxSites: number;
    igvReportFlankingBp: number;
    cloneFiles: Record<CloneFileField, string>;
    declaredCloneModel: string;
    assemblyTool: AssemblyTool;
    assemblyApproxSize: number;
    assemblyCoverage: number;
    assemblyTrimLength: number;
    assemblyMinQuality: number;
    wfCloneLargeConstruct: boolean;
    wfCloneFlyeQuality: FlyeReadQuality;
    wfCloneNonUniformCoverage: boolean;
    wfCloneCanuFast: boolean;
    wfCloneCutsiteMismatch: number;
    wfClonePrimerMismatch: number;
    wfCloneExpectedCoverage: number;
    wfCloneExpectedIdentity: number;
    wfCloneSample: string;
    samtoolsConsensusConfig: string | null;
    enableRotatingReferenceFrames: boolean;
    rotationScanStepBp: number;
    singleRefSplitMinMapq: number;
    singleRefSplitMinSegmentBp: number;
    singleRefSplitMaxQueryGapBp: number;
    modkitFilterThreshold: number | null;
    exactDomainExperimentId: string | null;
    exactStateRevisionId: string | null;
    selectedManagedReferenceId: string | null;
}

export function buildNanoporeSubmissionRequest(
    input: NanoporeBuildRequestInput,
    molbioNgsReceiptId = '',
    comparisonPanelReceiptId = '',
) {
    return {
        name: input.jobName,
        ...prepareExecutionPlacement({ execution_target_id: input.executionTargetId, execution_policy: input.initialReturnPolicy }),
        pinned_gpu: input.effectiveDoradoDevice !== 'cpu' && !input.executionTargetId && input.inputSource !== 'fastq' && input.pinnedGpus.length === 1 ? input.pinnedGpus[0] : null,
        params: {
            ...(molbioNgsReceiptId && { molbio_ngs_receipt_id: molbioNgsReceiptId }),
            ...(comparisonPanelReceiptId && { ngs_comparison_panel_receipt_id: comparisonPanelReceiptId }),
            min_qscore: input.inputSource === 'pod5' ? input.minQscore : undefined,
            run_modkit: input.runModkit && input.canRunModkit,
            ...buildNanoporeOperatorStageParams({
                selectedWorkflow: input.selectedWorkflow,
                inputSource: input.inputSource,
                // The QC box is hidden without an expected sequence, so it is not sent as on.
                runFastqQc: input.runFastqQc && !input.assembleOnly,
                runAssembly: input.runAssembly,
            }),
            ...(input.inputSource === 'pod5' && {
                pod5_dir: input.pod5Dir,
                dorado_quality_mode: input.doradoModel,
                dorado_basecall_mode: input.doradoMode,
                ont_molecule_type: input.doradoMolecule,
                modified_bases: input.modifiedBases,
                duplex_pairs: input.doradoMode === 'duplex' ? input.duplexPairs : undefined,
                barcode_kit: input.barcodeKit || undefined,
                ...(input.nativeBarcodeKit && input.barcodeBothEnds && { barcode_both_ends: true }),
                sample_sheet: input.barcodeKit ? (input.sampleSheet || undefined) : undefined,
                trim_adapters: input.trimAdapters,
                emit_summary: input.emitSummary,
                emit_moves: input.doradoMode === 'simplex' ? input.emitMoves : false,
                ...(input.allowMultiplePod5Runs && { allow_multiple_pod5_runs: true }),
                ...(input.polyAEnabled && {
                    estimate_poly_a: true,
                    poly_a_context: input.polyAInPlasmid ? 'plasmid' : 'molecule_end',
                    ...(input.polyAInPlasmid && {
                        poly_a_front_flank: polyAFlank(input.polyAFrontFlank),
                        poly_a_rear_flank: polyAFlank(input.polyARearFlank),
                    }),
                }),
                ...(input.effectiveDoradoDevice && { dorado_device: input.effectiveDoradoDevice }),
                ...(input.batchSize !== null && { dorado_batch_size: input.batchSize }),
            }),
            ...(input.inputSource === 'bam' && {
                bam_path: input.bamPath,
                bam_force_realign: input.bamForceRealign,
                bam_min_mapq: input.bamMinMapq,
            }),
            ...(input.usesExpectedPlasmidSize && { expected_plasmid_size: input.autoExpectedPlasmidSize ? null : Number(input.expectedPlasmidSize) }),
            ...(input.inputSource === 'fastq' && {
                fastq_path: input.fastqPath,
                min_fastq_read_length: input.minFastqReadLength,
                fastq_minimap2_preset: input.fastqMinimap2Preset,
                fastq_minimap2_allow_secondary: input.fastqMinimap2AllowSecondary,
                igv_track_window_bp: input.igvTrackWindowBp,
                igv_report_max_sites: input.igvReportMaxSites,
                igv_report_flanking_bp: input.igvReportFlankingBp,
            }),
            ...((input.selectedWorkflow === 'clone' || (input.selectedWorkflow === 'constructScreening' && input.runAssembly)) && {
                ...(input.cloneFiles.wfClonePrimers && { wf_clone_primers: input.cloneFiles.wfClonePrimers }),
                ...(input.cloneFiles.wfCloneInsertReference && { wf_clone_insert_reference: input.cloneFiles.wfCloneInsertReference }),
                ...(input.cloneFiles.wfCloneHostReference && { wf_clone_host_reference: input.cloneFiles.wfCloneHostReference }),
                ...(input.cloneFiles.wfCloneRegionsBedfile && { wf_clone_regions_bedfile: input.cloneFiles.wfCloneRegionsBedfile }),
                wf_clone_basecaller_model: input.declaredCloneModel,
                wf_clone_assembly_tool: input.assemblyTool,
                wf_clone_approx_size: input.assemblyApproxSize,
                wf_clone_assm_coverage: input.assemblyCoverage,
                wf_clone_trim_length: input.assemblyTrimLength,
                wf_clone_min_quality: input.assemblyMinQuality,
                wf_clone_large_construct: input.wfCloneLargeConstruct,
                wf_clone_flye_quality: input.wfCloneFlyeQuality,
                wf_clone_non_uniform_coverage: input.wfCloneNonUniformCoverage,
                wf_clone_canu_fast: input.wfCloneCanuFast,
                wf_clone_cutsite_mismatch: input.wfCloneCutsiteMismatch,
                wf_clone_primer_mismatch: input.wfClonePrimerMismatch,
                wf_clone_expected_coverage: input.wfCloneExpectedCoverage,
                wf_clone_expected_identity: input.wfCloneExpectedIdentity,
                ...(input.wfCloneSample.trim() && { wf_clone_sample: input.wfCloneSample.trim() }),
            }),
            ...((input.selectedWorkflow === 'dna' || input.selectedWorkflow === 'clone' || input.selectedWorkflow === 'plasmidQc' || input.selectedWorkflow === 'constructScreening' || input.selectedWorkflow === 'fastqQc') && {
                samtools_consensus_config: input.samtoolsConsensusConfig,
                enable_rotating_reference_frames: input.enableRotatingReferenceFrames,
                rotation_scan_step_bp: input.rotationScanStepBp,
                single_ref_split_min_mapq: input.singleRefSplitMinMapq,
                single_ref_split_min_segment_bp: input.singleRefSplitMinSegmentBp,
                single_ref_split_max_query_gap_bp: input.singleRefSplitMaxQueryGapBp,
            }),
            ...(input.runModkit && input.canRunModkit && input.modkitFilterThreshold != null && { modkit_filter_threshold: input.modkitFilterThreshold }),
        },
        ...(!molbioNgsReceiptId && input.exactDomainExperimentId && input.exactStateRevisionId && input.selectedManagedReferenceId && {
            managed_reference: {
                global_domain_experiment_id: input.exactDomainExperimentId,
                molbio_ngs_state_revision_id: input.exactStateRevisionId,
                ngs_reference_revision_id: input.selectedManagedReferenceId,
            },
        }),
    };
}
