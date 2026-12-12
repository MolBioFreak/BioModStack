#!/usr/bin/env nextflow
nextflow.enable.dsl = 2

include { PrepProteinCadRequest ; RunLaProteina ; RunDISCO } from '../modules/denovo_generation.nf'
include { PrepOpenDDEDesignRequest ; OpenDDEDesignBackbone } from '../modules/opendde_design.nf'

workflow PROTEIN_CAD_EXPERIMENTAL {
    main:
        def backend = (params.pcad_backend ?: 'disco').toString().trim().toLowerCase()

        def native_pdbs
        def native_jsons
        def native_manifest

        if (backend == 'opendde_co') {
            PrepOpenDDEDesignRequest()
            def openddePreparedMsa = params.opendde_prepared_msa_dir ? file(params.opendde_prepared_msa_dir, checkIfExists: true) : []
            OpenDDEDesignBackbone(PrepOpenDDEDesignRequest.out.request, PrepOpenDDEDesignRequest.out.input_dir, openddePreparedMsa)
            native_pdbs = OpenDDEDesignBackbone.out.pdbs
            native_jsons = OpenDDEDesignBackbone.out.jsons
            native_manifest = OpenDDEDesignBackbone.out.manifest
        }
        else if (backend == 'laproteina') {
            PrepProteinCadRequest()
            RunLaProteina(PrepProteinCadRequest.out.request, PrepProteinCadRequest.out.input_dir)
            native_pdbs = RunLaProteina.out.pdbs
            native_jsons = RunLaProteina.out.jsons
            native_manifest = RunLaProteina.out.manifest
        }
        else {
            PrepProteinCadRequest()
            RunDISCO(PrepProteinCadRequest.out.request, PrepProteinCadRequest.out.input_dir)
            native_pdbs = RunDISCO.out.pdbs
            native_jsons = RunDISCO.out.jsons
            native_manifest = RunDISCO.out.manifest
        }

    emit:
        pdbs = native_pdbs
        jsons = native_jsons
        manifest = native_manifest
}

workflow {
    println("=" * 60)
    println("Protein CAD Experimental Workflow")
    println("=" * 60)
    println("* Backend: ${params.pcad_backend}")
    println("* Task: ${params.pcad_task}")
    println("* Num designs: ${params.pcad_num_designs}")
    println("* Target lengths: ${params.pcad_target_lengths}")
    PROTEIN_CAD_EXPERIMENTAL()
}
