#!/usr/bin/env nextflow
nextflow.enable.dsl = 2

// Standalone plasmid QC workflow with wf-clone-validation assembly.
// Full and total nanopore plasmid QC pipeline.
//
// Input modes: POD5, BAM, FASTQ
//   POD5: DoradoBasecall → DoradoAlign/BamPrepare → CloneValidation
//   BAM:  BamPrepare → CloneValidation
//   FASTQ: FastqAlign → CloneValidation + FastqPlasmidQC

include { DoradoPreflight; DoradoBasecall } from '../../modules/ngs/dorado_basecall.nf'
include { DoradoAlign } from '../../modules/ngs/dorado_align.nf'
include { PrepareBamForAnalysis; ValidateMappedBam; BamToFastqForQC; FastqToUnalignedBam; isUnalignedBam } from '../../modules/ngs/bam_prepare.nf'
include { FastqAlign } from '../../modules/ngs/fastq_align.nf'
include { FastqPlasmidQC } from '../../modules/ngs/fastq_plasmid_qc.nf'
include { FastqDimerAnalysis; BuildDimerCanonicalOutputs } from '../../modules/ngs/fastq_dimer_qc.nf'
include { ConstructVerify } from '../../modules/ngs/construct_verify.nf'
include { RunCloneValidation; CloneValidationAdapter; ComparePlasmidConsensus; HostComposition } from '../../modules/ngs/clone_validation.nf'
include { ModkitAnalysis } from '../../modules/ngs/modkit_analysis.nf'

include { reportStage } from '../../modules/ngs/stage_reporting.nf'

workflow WF_CLONE_VALIDATION {
    main:
    def runFastqQc = params.run_fastq_qc != false
    def forceBamRealign = params.bam_force_realign == true

    println("Running wf-clone-validation (full plasmid QC pipeline)")
    println("  POD5 dir:    ${params.pod5_dir ?: '(none)'}")
    println("  BAM path:    ${params.bam_path ?: '(none)'}")
    println("  FASTQ path:  ${params.fastq_path ?: '(none)'}")
    println("  Reference:   ${params.reference_fasta ?: '(none)'}")
    println("  Assembly:    ${params.wf_clone_assembly_tool ?: 'flye'}")
    println("  Run QC:      ${runFastqQc}")
    println("  Approx size: ${params.wf_clone_approx_size ?: 7000}")
    println("  Upstream model: ${params.wf_clone_basecaller_model ?: 'dna_r10.4.1_e8.2_400bps_hac@v6.0.0'}")

    // --- Input validation ---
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
    def reference_file = null
    if (has_reference) {
        reference_file = file(params.reference_fasta)
        if (!reference_file.exists()) {
            error("Reference FASTA not found: ${params.reference_fasta}")
        }
    }

    // Without an expected sequence this workflow assembles and annotates only.
    // Reads are then aligned to the assembled consensus; no expected-sequence check runs.
    def assembly_reads = null

    // Validate minimap2 preset for FASTQ
    if (has_fastq) {
        def allowed_presets = ['map-ont', 'map-hifi', 'map-pb', 'sr'] as Set
        def preset = (params.fastq_minimap2_preset ?: 'map-ont').toString().trim()
        if (!allowed_presets.contains(preset)) {
            error("Unsupported --fastq_minimap2_preset '${preset}'. Supported: ${allowed_presets.join(', ')}")
        }
    }

    def analysis_bam = null

    // --- POD5 input: Dorado basecalling + alignment ---
    if (has_pod5) {
        def pod5_input = file(params.pod5_dir)
        if (!pod5_input.exists()) {
            error("POD5 directory not found: ${params.pod5_dir}")
        }

        if (params.barcode_kit && params.barcode_kit.toString().trim()) {
            error("barcoded POD5 must be demultiplexed by ont_basecall_dna before downstream per-barcode submission")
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

        if (!has_reference) {
            assembly_reads = DoradoBasecall.out.bam
        } else {
        DoradoAlign(DoradoBasecall.out.bam, Channel.of(reference_file))
        DoradoAlign.out.aligned.subscribe { bam, bai ->
            reportStage(params, "dorado_align", [
                "${params.out_dir}/align/aligned.bam",
                "${params.out_dir}/align/aligned.bam.bai",
                "${params.out_dir}/align/reference.fasta",
                "${params.out_dir}/align/reference.fasta.fai",
                "${params.out_dir}/align/align.log",
            ])
        }
        analysis_bam = DoradoAlign.out.aligned
        }
    }

    // --- BAM input: prepare (sort/index) or realign ---
    if (has_bam) {
        def bam_input = file(params.bam_path)
        if (!bam_input.exists()) {
            error("BAM file not found: ${params.bam_path}")
        }

        if (!has_reference) {
            assembly_reads = Channel.of(bam_input)
        } else if (forceBamRealign || isUnalignedBam(bam_input)) {
            DoradoAlign(Channel.of(bam_input), Channel.of(reference_file))
            DoradoAlign.out.aligned.subscribe { bam, bai ->
                reportStage(params, "dorado_align", [
                    "${params.out_dir}/align/aligned.bam",
                    "${params.out_dir}/align/aligned.bam.bai",
                    "${params.out_dir}/align/align.log",
                ])
            }
            analysis_bam = DoradoAlign.out.aligned
        } else {
            PrepareBamForAnalysis(Channel.of(bam_input))
            PrepareBamForAnalysis.out.aligned.subscribe { bam, bai ->
                reportStage(params, "bam_prepare", [
                    "${params.out_dir}/align/aligned.bam",
                    "${params.out_dir}/align/aligned.bam.bai",
                    "${params.out_dir}/align/bam_prepare.log",
                    "${params.out_dir}/align/reference.fasta",
                    "${params.out_dir}/align/reference.fasta.fai",
                ])
            }
            analysis_bam = PrepareBamForAnalysis.out.aligned

            // Validate mapped reads before assembly
            ValidateMappedBam(analysis_bam, Channel.of(reference_file))
            analysis_bam = ValidateMappedBam.out.aligned
        }
    }

    // --- FASTQ input: minimap2 alignment ---
    if (has_fastq) {
        def fastq_input = file(params.fastq_path)
        if (!fastq_input.exists()) {
            error("FASTQ file not found: ${params.fastq_path}")
        }

        if (!has_reference) {
            FastqToUnalignedBam(Channel.of(fastq_input))
            assembly_reads = FastqToUnalignedBam.out.bam
        } else {
        FastqAlign(Channel.of(fastq_input), Channel.of(reference_file))
        FastqAlign.out.aligned.subscribe { bam, bai ->
            reportStage(params, "fastq_align", [
                "${params.out_dir}/align/aligned.bam",
                "${params.out_dir}/align/aligned.bam.bai",
                "${params.out_dir}/align/reference.fasta",
                "${params.out_dir}/align/reference.fasta.fai",
                "${params.out_dir}/align/fastq_align.log",
            ])
        }
        analysis_bam = FastqAlign.out.aligned
        }
    }

    if (!has_reference) {
        println("No expected sequence: assembling and annotating only; expected-sequence checks are not run")
        RunCloneValidation(assembly_reads.map { bam -> [bam, ''] })
        def consensus = RunCloneValidation.out.out.map { dir ->
            def found = files("${dir}/*.final.fasta")
            if (found.size() != 1) {
                error("clone assembly did not produce one consensus sequence")
            }
            found[0]
        }.first()
        DoradoAlign(assembly_reads, consensus)
        DoradoAlign.out.aligned.subscribe { bam, bai ->
            reportStage(params, "dorado_align", [
                "${params.out_dir}/align/aligned.bam",
                "${params.out_dir}/align/aligned.bam.bai",
                "${params.out_dir}/align/reference.fasta",
                "${params.out_dir}/align/reference.fasta.fai",
                "${params.out_dir}/align/align.log",
            ])
        }
        CloneValidationAdapter(
            RunCloneValidation.out.out,
            RunCloneValidation.out.runtime_provenance,
            DoradoAlign.out.aligned,
            consensus,
        )
        if (params.wf_clone_host_reference && params.wf_clone_host_reference.toString().trim()) {
            HostComposition(DoradoAlign.out.aligned, Channel.of(file(params.wf_clone_host_reference.toString().trim())))
        }
        // FASTQ carries no MM/ML tags, so there is nothing for modkit to read.
        if (params.run_modkit == true && !has_fastq) {
            ModkitAnalysis(DoradoAlign.out.aligned, consensus)
        }
    } else {
    // --- wf-clone-validation assembly (required for this workflow) ---
    if (analysis_bam == null) {
        error("wf-clone-validation requires BAM-capable output from basecall/align stage")
    }

    println("Running wf-clone-validation assembly stage")
    def clone_input = analysis_bam.map { bam, bai -> [bam, reference_file.toString()] }
    RunCloneValidation(clone_input)
    CloneValidationAdapter(
        RunCloneValidation.out.out,
        RunCloneValidation.out.runtime_provenance,
        analysis_bam,
        Channel.of(reference_file),
    )
    if (params.wf_clone_host_reference && params.wf_clone_host_reference.toString().trim()) {
        HostComposition(analysis_bam, Channel.of(file(params.wf_clone_host_reference.toString().trim())))
    }
    def verificationInput = CloneValidationAdapter.out.verification_input
    def breakpointEvidence = CloneValidationAdapter.out.breakpoint_call
    def secondaryEvidence = CloneValidationAdapter.out.secondary_summary
    if (runFastqQc) {
        def qcReads = null
        if (has_fastq) {
            qcReads = Channel.value(file(params.fastq_path))
        } else {
            BamToFastqForQC(analysis_bam)
            qcReads = BamToFastqForQC.out.fastq
        }
        FastqDimerAnalysis(qcReads, Channel.value(reference_file))
        BuildDimerCanonicalOutputs(
            FastqDimerAnalysis.out.summary,
            FastqDimerAnalysis.out.junction_events,
            FastqDimerAnalysis.out.single_ref_split_events,
            FastqDimerAnalysis.out.single_ref_split_profile,
            FastqDimerAnalysis.out.breakpoint_screen,
            FastqDimerAnalysis.out.dimer_reference,
        )
        breakpointEvidence = BuildDimerCanonicalOutputs.out.breakpoint_call
        secondaryEvidence = BuildDimerCanonicalOutputs.out.secondary_summary
        FastqPlasmidQC(analysis_bam, Channel.value(reference_file), qcReads)
        ComparePlasmidConsensus(CloneValidationAdapter.out.verification_input, FastqPlasmidQC.out.consensus)
        verificationInput = ComparePlasmidConsensus.out.verification_input
    }
    // Optional tandem methylation tables from the same aligned reads.
    // FASTQ carries no MM/ML tags, so there is nothing for modkit to read.
    if (params.run_modkit == true && !has_fastq) {
        ModkitAnalysis(analysis_bam, Channel.value(reference_file))
    }
    // Always verify the assembled sequence in this workflow. Read-guided QC is
    // a separate observation, not a replacement for the assembly verdict.
    ConstructVerify(
        Channel.value(reference_file),
        verificationInput,
        CloneValidationAdapter.out.per_base_support,
        analysis_bam,
        CloneValidationAdapter.out.alignment_stats,
        breakpointEvidence,
        secondaryEvidence,
        Channel.value((params.sequencing_kits ?: '').toString()),
    )
    }

}

// Stage reports run at the top level, where `workflow` is the run metadata.
workflow.onComplete {
    def runFastqQc = params.run_fastq_qc != false
    if (params.reference_fasta && params.reference_fasta.toString().trim()) {
        if (workflow.success) {
            reportStage(params, "wf_clone_validation", [
                "${params.out_dir}/assembly/wf_clone_out",
                "${params.out_dir}/assembly/wf_clone.log",
                "${params.out_dir}/assembly/runtime_provenance.json",
                "${params.out_dir}/assembly/input_model_provenance.json",
                "${params.out_dir}/assembly/adapter/adapter_manifest.json",
            ])
            reportStage(params, "construct_verification", [
                "${params.out_dir}/verification/qc_manifest.json",
                "${params.out_dir}/verification/verification_summary.tsv",
            ])
            if (runFastqQc) {
                reportStage(params, "fastq_qc", ["${params.out_dir}/fastq_qc/qc_manifest.json"])
                reportStage(params, "dimer_qc", [
                    "${params.out_dir}/multimer_qc/dimer_breakpoint_call.tsv",
                    "${params.out_dir}/multimer_qc/dimer_secondary_summary.tsv",
                ])
            }
        }

    } else {
        if (workflow.success) {
            reportStage(params, "wf_clone_validation", [
                "${params.out_dir}/assembly/wf_clone_out",
                "${params.out_dir}/assembly/wf_clone.log",
                "${params.out_dir}/assembly/runtime_provenance.json",
                "${params.out_dir}/assembly/input_model_provenance.json",
                "${params.out_dir}/assembly/adapter/adapter_manifest.json",
            ])
        }

    }
}

// Entry point for standalone Wf Clone Validation workflow
workflow {
    WF_CLONE_VALIDATION()
}
