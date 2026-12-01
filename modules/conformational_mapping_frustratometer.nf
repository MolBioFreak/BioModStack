nextflow.enable.dsl = 2

process PrepareConformationalMappingFrustratometer {
    tag "cm-frustratometer-prepare:${request_id}"
    label 'CPU'
    errorStrategy 'terminate'
    maxRetries 0
    stageInMode 'rellink'

    input:
    tuple val(request_id), val(backend_dir), path(request_root), path(canonical_dir)

    output:
    tuple val(request_id), val(backend_dir), path('frustratometer_prepared'), \
        path('cm_frustratometer_preparation_manifest_v1.json'), emit: prepared

    script:
    """
    set -euo pipefail
    '${params.api_python}' '${params.code_root}/scripts/prepare_conformational_mapping_frustratometer.py' \
      --parent-job-id '${params.job_id}' \
      --request '${request_root}/cm_request_v1.json' \
      --snapshots '${canonical_dir}/cm_complex_snapshots_v1.json' \
      --canonical '${canonical_dir}' \
      --output-dir frustratometer_prepared \
      --manifest cm_frustratometer_preparation_manifest_v1.json
    """
}

process CanonicalConformationalAnalysisPlane {
    tag "cm-analysis:${request_id}"
    label 'CPU'
    errorStrategy 'terminate'
    maxRetries 0
    stageInMode 'rellink'

    publishDir "${params.out_dir}/final/conformational_mapping/${backend_dir}", \
        mode: 'copy', overwrite: true

    input:
    tuple val(request_id), val(backend_dir), path(request_root), path(canonical_dir)
    path(prepared_dir)
    path(preparation_manifest)
    path(parent_receipt)

    output:
    tuple val(request_id), path('canonical_result'), emit: canonical

    script:
    """
    set -euo pipefail
    '${params.api_python}' '${params.code_root}/scripts/postprocess_conformational_mapping_frustratometer.py' \
      --request '${request_root}/cm_request_v1.json' \
      --canonical '${canonical_dir}' \
      --prepared-dir '${prepared_dir}' \
      --preparation-manifest '${preparation_manifest}' \
      --parent-receipt '${parent_receipt}' \
      --parent-out-dir '${params.out_dir}' \
      --out canonical_result
    """
}

process FinalizeConformationalMappingEnsembleOnly {
    tag "cm-finalize:${request_id}"
    label 'CPU'
    errorStrategy 'terminate'
    maxRetries 0
    stageInMode 'rellink'

    publishDir "${params.out_dir}/final/conformational_mapping/${backend_dir}", \
        mode: 'copy', overwrite: true

    input:
    tuple val(request_id), val(backend_dir), path(request_root), path(canonical_dir)

    output:
    tuple val(request_id), path('canonical_result'), emit: canonical

    script:
    """
    set -euo pipefail
    '${params.api_python}' '${params.code_root}/scripts/postprocess_conformational_mapping_frustratometer.py' \
      --skip-frustratometer \
      --request '${request_root}/cm_request_v1.json' \
      --canonical '${canonical_dir}' \
      --out canonical_result
    """
}
