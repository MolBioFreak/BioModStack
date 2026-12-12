nextflow.enable.dsl = 2

params.family_msa_request_dir = null
params.out_dir = 'bms_results'

process RunFamilyMSA {
    label 'FamilyMSA'
    publishDir "${params.out_dir}/family_msa", mode: 'copy', overwrite: true, saveAs: { fn ->
        fn.startsWith('output/') ? fn.substring('output/'.length()) : fn
    }

    input:
    path request_dir, stageAs: 'request'

    output:
    path 'output/*', emit: results

    script:
    """
    python3 "${params.code_root}/scripts/run_family_msa_remote.py" \
        --request-dir request \
        --output-dir output
    """
}

workflow {
    if (!params.family_msa_request_dir) {
        error "params.family_msa_request_dir is required"
    }
    request_ch = Channel.fromPath(params.family_msa_request_dir, type: 'dir', checkIfExists: true)
    RunFamilyMSA(request_ch)
}
