#!/usr/bin/env nextflow
nextflow.enable.dsl = 2
include { RunPyTorchFrustratometer } from '../modules/frustratometer'
workflow {
    RunPyTorchFrustratometer(
        Channel.value(file(params.frustratometer_request, checkIfExists: true)),
        Channel.value(file(params.frustratometer_input, checkIfExists: true))
    )
}
