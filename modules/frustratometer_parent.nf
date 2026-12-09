nextflow.enable.dsl = 2

include { RunPyTorchFrustratometerBatch; RunPyTorchFrustratometerCandidate } from './frustratometer.nf'

process StageFrustratometerParentCandidate {
    tag "frustratometer-stage:${candidate_meta.candidate_id}"
    label 'CPU'
    stageInMode 'symlink'
    errorStrategy 'terminate'
    maxRetries 0

    input:
    tuple val(candidate_meta), path(structure_file)

    output:
    path 'candidate_*', emit: candidate_dir

    script:
    def safeId = candidate_meta.candidate_id.toString().replaceAll(/[^A-Za-z0-9._-]+/, '_')
    def metaBase64 = groovy.json.JsonOutput.toJson(candidate_meta).getBytes('UTF-8').encodeBase64().toString()
    """
    set -euo pipefail
    mkdir -p "candidate_${safeId}"
    cp -L '${structure_file}' "candidate_${safeId}/${structure_file.name}"
    '${params.api_python}' -c "import base64, pathlib; pathlib.Path('candidate_${safeId}/candidate_meta.json').write_bytes(base64.b64decode('${metaBase64}'))"
    """
}

process SubmitAndWaitFrustratometerChildren {
    tag "frustratometer-fanout:${parent_workflow_id}"
    label 'CPU'
    maxForks 1
    errorStrategy 'terminate'
    maxRetries 0
    publishDir "${params.out_dir}", mode: 'copy', pattern: 'frustratometer_parent_receipt.json'

    input:
    path candidate_dirs
    val parent_job_id
    val parent_workflow_id
    val settings_base64

    output:
    path 'frustratometer_parent_receipt.json', emit: receipt

    script:
    def apiUrl = params.api_url ?: System.getenv('API_BASE_URL') ?: 'http://localhost:8000'
    """
    set -euo pipefail
    '${params.api_python}' '${params.code_root}/scripts/run_frustratometer_parent_fanout.py' --mode local --api-url '${apiUrl}' --parent-job-id '${parent_job_id}' --parent-workflow-id '${parent_workflow_id}' --parent-out-dir '${params.out_dir}' --settings-base64 '${settings_base64}' --receipt-out frustratometer_parent_receipt.json --candidate-dirs ${candidate_dirs}
    """
}

process PrepareRemoteFrustratometerCandidate {
    tag "frustratometer-prep:${candidate_meta.candidate_id}"
    label 'CPU'
    stageInMode 'copy'
    errorStrategy 'terminate'
    maxRetries 0

    input:
    tuple val(candidate_meta), path(structure_file)
    val settings_base64

    output:
    tuple val(candidate_meta), path('prepared_request.json'), path(structure_file), emit: prepared

    script:
    def metaBase64 = groovy.json.JsonOutput.toJson(candidate_meta).getBytes('UTF-8').encodeBase64().toString()
    """
    set -euo pipefail
    '${params.api_python}' '${params.code_root}/scripts/run_frustratometer_parent_fanout.py' --mode prepare-remote --meta-base64 '${metaBase64}' --settings-base64 '${settings_base64}' --input '${structure_file}' --request-out prepared_request.json
    """
}

process PrepareRemoteFrustratometerBatch {
    tag "frustratometer-batch-prep:${parent_job_id}"
    label 'CPU'
    stageInMode 'copy'
    errorStrategy 'terminate'
    maxRetries 0

    input:
    path candidate_dirs
    val parent_job_id
    val settings_base64

    output:
    tuple path('batch_work/batch_manifest.json'), path('batch_work/items'), emit: batch_input

    script:
    """
    set -euo pipefail
    '${params.api_python}' '${params.code_root}/scripts/run_frustratometer_parent_fanout.py' --mode prepare-remote-batch --parent-job-id '${parent_job_id}' --settings-base64 '${settings_base64}' --work-out batch_work --candidate-dirs ${candidate_dirs}
    """
}

process FinalizeRemoteFrustratometerParent {
    tag "frustratometer-finalize:${parent_workflow_id}"
    label 'CPU'
    errorStrategy 'terminate'
    maxRetries 0
    publishDir "${params.out_dir}", mode: 'copy', pattern: 'frustratometer_parent_receipt.json'

    input:
    path candidate_receipts, stageAs: 'receipt_??_*.json'
    val parent_job_id
    val parent_workflow_id
    val settings_base64

    output:
    path 'frustratometer_parent_receipt.json', emit: receipt

    script:
    """
    set -euo pipefail
    '${params.api_python}' '${params.code_root}/scripts/run_frustratometer_parent_fanout.py' --mode finalize-remote --parent-job-id '${parent_job_id}' --parent-workflow-id '${parent_workflow_id}' --settings-base64 '${settings_base64}' --receipt-out frustratometer_parent_receipt.json --candidate-receipts ${candidate_receipts}
    """
}

workflow FrustratometerParentFanout {
    take:
    candidates_ch
    parent_job_id_ch
    parent_workflow_id_ch
    settings_base64_ch

    main:
    StageFrustratometerParentCandidate(candidates_ch)
    if (System.getenv('BMS_REMOTE_EXECUTION') == '1') {
        PrepareRemoteFrustratometerBatch(
            StageFrustratometerParentCandidate.out.candidate_dir.collect(),
            parent_job_id_ch,
            settings_base64_ch,
        )
        RunPyTorchFrustratometerBatch(PrepareRemoteFrustratometerBatch.out.batch_input)
        candidate_receipts_ch = RunPyTorchFrustratometerBatch.out.candidate_receipts
            .flatten()
            .collect()
        FinalizeRemoteFrustratometerParent(
            candidate_receipts_ch,
            parent_job_id_ch,
            parent_workflow_id_ch,
            settings_base64_ch,
        )
        receipt_ch = FinalizeRemoteFrustratometerParent.out.receipt
    } else {
        SubmitAndWaitFrustratometerChildren(
            StageFrustratometerParentCandidate.out.candidate_dir.collect(),
            parent_job_id_ch,
            parent_workflow_id_ch,
            settings_base64_ch,
        )
        receipt_ch = SubmitAndWaitFrustratometerChildren.out.receipt
    }

    emit:
    receipt = receipt_ch
}
