#!/usr/bin/env nextflow
nextflow.enable.dsl = 2

// Standalone DNA basecalling workflow.
// POD5 → BAM via Dorado basecaller, optional alignment.
//
// Inputs: POD5, BAM, FASTQ. Referenced read analysis reuses the shared
// QC/modkit path; run_fastq_qc is optional and defaults off for general DNA.
// BLOW5/SLOW5 must first use raw-signal import and Restore POD5.
//   POD5: DoradoBasecall → optional DoradoAlign; unreferenced output remains an unaligned BAM.

include { DoradoPreflight; DoradoBasecall; DoradoDemux } from '../../modules/ngs/dorado_basecall.nf'

include { ONT_PLASMID_QC as DNA_READ_ANALYSIS } from './ont_plasmid_qc.nf'

include { reportStage } from '../../modules/ngs/stage_reporting.nf'

workflow ONT_BASECALL_DNA {
    main:
    println("Running ONT DNA basecalling workflow")
    println("  POD5 dir:    ${params.pod5_dir ?: '(none)'}")
    println("  Reference:   ${params.reference_fasta ?: '(none)'}")
    println("  Dorado quality:${params.dorado_quality_mode ?: 'sup'}")

    def isBarcoded = params.barcode_kit && params.barcode_kit.toString().trim()
    def hasRef = params.reference_fasta && params.reference_fasta.toString().trim()
    if (isBarcoded && (hasRef || params.run_modkit == true)) {
        error("Barcoded POD5 demultiplexing (--barcode_kit) emits per-barcode unaligned BAMs and cannot be combined with --reference_fasta or --run_modkit; demultiplex first with ont_basecall_dna, then submit per-barcode BAMs to ont_plasmid_qc, ont_methylation_analysis, or ont_construct_screening.")
    }
    if (params.run_modkit == true && !hasRef) {
        error("Modkit methylation analysis requires --reference_fasta")
    }
    def analyzeReads = params.bam_path || params.fastq_path || (params.reference_fasta && !params.barcode_kit)
    if (analyzeReads) {
        DNA_READ_ANALYSIS()
    } else {
        // --- Input validation ---
        def has_pod5 = params.pod5_dir && params.pod5_dir.toString().trim()
        if (!has_pod5) {
            error("POD5 input is required (--pod5_dir)")
        }

        def pod5_input = file(params.pod5_dir)
        if (!pod5_input.exists()) {
            error("POD5 directory not found: ${params.pod5_dir}")
        }

        def has_reference = params.reference_fasta && params.reference_fasta.toString().trim()
        def reference_file = null
        if (has_reference) {
            reference_file = file(params.reference_fasta)
            if (!reference_file.exists()) {
                error("Reference FASTA not found: ${params.reference_fasta}")
            }
        }

        // --- Dorado basecalling ---
        def pod5_channel = Channel.value(pod5_input)
        DoradoPreflight(pod5_channel)
        DoradoBasecall(pod5_channel, DoradoPreflight.out.manifest)
        DoradoBasecall.out.bam.subscribe { ignoredValue ->
            reportStage(params, "dorado_basecall", [
                "${params.out_dir}/basecall/calls.bam",
                "${params.out_dir}/basecall/basecall.log",
                "${params.out_dir}/basecall/dorado_preflight.json",
                "${params.out_dir}/basecall/dorado_runtime_provenance.json",
            ])
        }

        // --- Optional: demultiplex classified reads, or align/prepare unbarcoded reads ---
        def is_barcoded = params.barcode_kit && params.barcode_kit.toString().trim()
        if (is_barcoded) {
            DoradoDemux(DoradoBasecall.out.bam, DoradoBasecall.out.preflight)
        }
    }
}

// Entry point for standalone Ont Basecall Dna workflow
workflow {
    ONT_BASECALL_DNA()
}

// publishDir is asynchronous with respect to process-output subscriptions.
// Anchor terminal demux products only after Nextflow has completed publication.
workflow.onComplete {
    def is_barcoded = params.barcode_kit && params.barcode_kit.toString().trim()
    if (workflow.success && is_barcoded) {
        reportStage(params, "dorado_demux", [
            "${params.out_dir}/demux/demux_manifest.json",
            "${params.out_dir}/demux/per_barcode_units.json",
            "${params.out_dir}/demux/demux/units",
        ])
    }
}
