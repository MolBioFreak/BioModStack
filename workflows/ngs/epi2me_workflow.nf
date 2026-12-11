#!/usr/bin/env nextflow
nextflow.enable.dsl = 2

// Lock-driven EPI2ME Labs Wave 1-3 wrapper workflow (wf_bacterial_genomes, wf_amplicon, wf_aav_qc, wf_metagenomics, wf_16s, wf_transcriptomes, wf_single_cell, wf_human_variation, wf_somatic_variation).
// Preserves BMS POD5/BLOW5 raw-signal provenance, Dorado basecalling, optional Modkit, and
// normalized sequence_qc_manifest.json + epi2me_adapter_summary.json + IGV track config.

include { DoradoPreflight; DoradoBasecall } from '../../modules/ngs/dorado_basecall.nf'
include { DoradoAlign } from '../../modules/ngs/dorado_align.nf'
include { PrepareBamForAnalysis; BamToFastqForQC; isUnalignedBam } from '../../modules/ngs/bam_prepare.nf'
include { RunEpi2meWorkflow; Epi2meWorkflowAdapter } from '../../modules/ngs/epi2me_workflow.nf'
include { ModkitAnalysis } from '../../modules/ngs/modkit_analysis.nf'
include { reportStage } from '../../modules/ngs/stage_reporting.nf'

workflow EPI2ME_WORKFLOW {
    main:
    def wfId = (params.epi2me_workflow_id ?: params.ont_workflow_id ?: params.workflow_id ?: '').toString().trim()
    def supportedWorkflows = ['wf_bacterial_genomes', 'wf_amplicon', 'wf_aav_qc', 'wf_metagenomics', 'wf_16s', 'wf_transcriptomes', 'wf_single_cell', 'wf_human_variation', 'wf_somatic_variation'] as Set
    if (!supportedWorkflows.contains(wfId)) {
        error("Unsupported EPI2ME workflow '${wfId}'. Supported: ${supportedWorkflows.join(', ')}")
    }

    def has_pod5 = params.pod5_dir && params.pod5_dir.toString().trim()
    def has_bam = params.bam_path && params.bam_path.toString().trim()
    def has_fastq = params.fastq_path && params.fastq_path.toString().trim()
    def selected_input_count = [has_pod5, has_bam, has_fastq].count { it }
    if (selected_input_count == 0) {
        error("One primary input is required (--pod5_dir or --bam_path or --fastq_path)")
    }
    if (selected_input_count > 1) {
        error("Specify exactly one primary input: --pod5_dir OR --bam_path OR --fastq_path")
    }

    def has_reference = params.reference_fasta && params.reference_fasta.toString().trim()
    def reference_path_str = has_reference ? params.reference_fasta.toString().trim() : ''
    def reference_file = null
    if (has_reference) {
        reference_file = file(reference_path_str)
        if (!reference_file.exists()) {
            error("Reference FASTA not found: ${reference_path_str}")
        }
    }

    def epi2me_reads = null
    def epi2me_format = 'fastq'
    def input_mode = has_pod5 ? 'pod5' : (has_bam ? 'bam' : 'fastq')
    def modkit_bam = null
    def source_bam_str = ''
    def source_bai_str = ''
    def requiresAlignedBam = wfId in ['wf_human_variation', 'wf_somatic_variation']
    def forceBamRealign = params.bam_force_realign == true

    if (wfId == 'wf_somatic_variation' && has_fastq) {
        error("wf_somatic_variation requires BAM or POD5 input (FASTQ is unsupported by EPI2ME wf-somatic-variation)")
    }

    if (has_pod5) {
        def pod5_input = file(params.pod5_dir)
        if (!pod5_input.exists()) {
            error("POD5 directory not found: ${params.pod5_dir}")
        }
        def pod5_channel = Channel.value(pod5_input)
        DoradoPreflight(pod5_channel)
        DoradoBasecall(pod5_channel, DoradoPreflight.out.manifest)
        DoradoBasecall.out.bam.subscribe { _ignored ->
            reportStage(params, "dorado_basecall", [
                "${params.out_dir}/basecall/calls.bam",
                "${params.out_dir}/basecall/basecall.log",
                "${params.out_dir}/basecall/dorado_preflight.json",
                "${params.out_dir}/basecall/dorado_runtime_provenance.json",
            ])
        }
        def needsPod5Align = has_reference && (requiresAlignedBam || params.run_modkit == true)
        if (needsPod5Align) {
            DoradoAlign(DoradoBasecall.out.bam, Channel.of(reference_file))
            if (requiresAlignedBam) {
                epi2me_reads = DoradoAlign.out.aligned.map { bam, bai -> bam }
                epi2me_format = 'bam'
                source_bam_str = "${params.out_dir}/align/aligned.bam"
                source_bai_str = "${params.out_dir}/align/aligned.bam.bai"
            } else {
                epi2me_reads = DoradoBasecall.out.bam
                epi2me_format = 'bam'
                source_bam_str = "${params.out_dir}/basecall/calls.bam"
            }
            if (params.run_modkit == true) {
                modkit_bam = DoradoAlign.out.aligned
            }
        } else {
            epi2me_reads = DoradoBasecall.out.bam
            epi2me_format = 'bam'
            source_bam_str = "${params.out_dir}/basecall/calls.bam"
        }
    } else if (has_bam) {
        def bam_input = file(params.bam_path)
        if (!bam_input.exists()) {
            error("BAM file not found: ${params.bam_path}")
        }
        def bamNeedsAlign = has_reference && (forceBamRealign || isUnalignedBam(bam_input))
        def prepared_bam = null
        if (bamNeedsAlign) {
            DoradoAlign(Channel.of(bam_input), Channel.of(reference_file))
            DoradoAlign.out.aligned.subscribe { bam, bai ->
                reportStage(params, "dorado_align", [
                    "${params.out_dir}/align/aligned.bam",
                    "${params.out_dir}/align/aligned.bam.bai",
                    "${params.out_dir}/align/reference.fasta",
                    "${params.out_dir}/align/reference.fasta.fai",
                    "${params.out_dir}/align/align.log",
                ])
            }
            prepared_bam = DoradoAlign.out.aligned
        } else {
            PrepareBamForAnalysis(Channel.of(bam_input))
            PrepareBamForAnalysis.out.aligned.subscribe { bam, bai ->
                reportStage(params, "bam_prepare", [
                    "${params.out_dir}/align/aligned.bam",
                    "${params.out_dir}/align/aligned.bam.bai",
                    "${params.out_dir}/align/bam_prepare.log",
                ])
            }
            prepared_bam = PrepareBamForAnalysis.out.aligned
        }
        if (params.epi2me_convert_bam_to_fastq == true && !requiresAlignedBam) {
            BamToFastqForQC(prepared_bam)
            epi2me_reads = BamToFastqForQC.out.fastq
            epi2me_format = 'fastq'
        } else {
            epi2me_reads = prepared_bam.map { bam, bai -> bam }
            epi2me_format = 'bam'
        }
        source_bam_str = "${params.out_dir}/align/aligned.bam"
        source_bai_str = "${params.out_dir}/align/aligned.bam.bai"
        if (params.run_modkit == true && has_reference) {
            modkit_bam = prepared_bam
        }
    } else {
        def fastq_input = file(params.fastq_path)
        if (!fastq_input.exists()) {
            error("FASTQ file not found: ${params.fastq_path}")
        }
        epi2me_reads = Channel.of(fastq_input)
        epi2me_format = 'fastq'
    }

    RunEpi2meWorkflow(
        Channel.value(wfId),
        epi2me_reads,
        Channel.value(epi2me_format),
        Channel.value(reference_path_str),
    )

    Epi2meWorkflowAdapter(
        Channel.value(wfId),
        RunEpi2meWorkflow.out.out,
        RunEpi2meWorkflow.out.runtime_provenance,
        Channel.value(source_bam_str),
        Channel.value(source_bai_str),
        Channel.value(reference_path_str),
        Channel.value(input_mode),
    )

    if (modkit_bam != null && has_reference) {
        ModkitAnalysis(modkit_bam, Channel.of(reference_file))
    }
}

workflow.onComplete {
    if (workflow.success) {
        reportStage(params, "epi2me_workflow", [
            "${params.out_dir}/epi2me/epi2me.log",
            "${params.out_dir}/epi2me/runtime_provenance.json",
            "${params.out_dir}/epi2me/adapter/epi2me_adapter_summary.json",
            "${params.out_dir}/epi2me/adapter/sequence_qc_manifest.json",
            "${params.out_dir}/epi2me/adapter/igv_track_config.json",
        ])
    }
}

workflow {
    EPI2ME_WORKFLOW()
}
