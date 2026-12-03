nextflow.enable.dsl = 2

process PrepareBioEmu2Execution {
    tag "cm-bioemu2-preflight:${request_id}"
    stageInMode 'copy'

    input:
    tuple val(request_id), path(request_root)

    output:
    tuple val(request_id), path('bioemu2_preflight'), emit: prepared

    script:
    def image_path = params.bioemu2_container_path ?: (System.getenv('BMS_SELECTED_IMAGE_BIOEMU2_SIF') ?: "${params.container_dir}/bioemu2.sif")
    def image_store = params.runtime_image_store ?: System.getenv('BMS_RUNTIME_IMAGE_STORE') ?: "${params.container_dir}/.image-store"
    def msa_cache_arg = params.msa_cache_dir ? "--msa-cache-dir '${params.msa_cache_dir}'" : ''
    """
    #!/bin/bash
    set -euo pipefail
    REQUEST_ROOT="${request_root}"
    REQUEST="\$REQUEST_ROOT/cm_request_v1.json"
    SNAPSHOTS="\$REQUEST_ROOT/cm_complex_snapshots_v1.json"
    REGISTRY="\$REQUEST_ROOT/cm_runtime_registry_v1.json"
    test -f "\$REQUEST"
    test -f "\$SNAPSHOTS"

    ${params.api_python} ${params.code_root}/scripts/prepare_bioemu2_conformational_mapping.py \
      --request "\$REQUEST" \
      --snapshots "\$SNAPSHOTS" \
      --weights-root "${params.bioemu2_weights}" \
      --runner-script "${params.code_root}/scripts/run_bioemu2_conformational_mapping.py" \
      --generated-service protenix:generated_msa \
      ${msa_cache_arg} \
      --out bioemu2_preflight

    if [ -f "\$REGISTRY" ] && [ -f "${image_path}" ]; then
      ${params.api_python} ${params.code_root}/scripts/prepare_runtime_image_attestation.py \
        --image "${image_path}" \
        --registry "\$REGISTRY" \
        --store-root "${image_store}" \
        --reference bioemu2_preflight/runtime-image-reference.json \
        --receipt bioemu2_preflight/runtime-image-receipt.json
    fi
    """
}

process CanonicalBioEmu2Ensemble {
    tag "cm-bioemu2:${request_id}"
    label 'BioEmu2'
    label 'gpu'
    stageInMode 'symlink'

    input:
    tuple val(request_id), path(preflight), path(partial_anchor, stageAs: 'bioemu2_partial_anchor')

    output:
    tuple val(request_id), path('canonical_bioemu2'), emit: canonical
    path 'canonical_bioemu2/cm_native_artifacts_v1.json', emit: native_manifest
    path 'canonical_bioemu2/cm_ensemble_v1.json', emit: ensemble_manifest

    script:
    """
    #!/bin/bash
    set -euo pipefail
    PREFLIGHT="${preflight}"
    REQUEST="\$PREFLIGHT/request/cm_request_v1.json"
    SNAPSHOTS="\$PREFLIGHT/request/cm_complex_snapshots_v1.json"
    EXEC_RECEIPT="\$PREFLIGHT/cm_bioemu2_execution_snapshot_v1.json"
    WRAPPER="\$PREFLIGHT/execution-snapshot/bms-wrapper/run_bioemu2_conformational_mapping.py"
    test -f "\$REQUEST"
    test -f "\$SNAPSHOTS"
    test -f "\$EXEC_RECEIPT"
    test -f "\$WRAPPER"
    test -d /weights/bioemu2

    export HF_HUB_OFFLINE=1
    export TRANSFORMERS_OFFLINE=1
    export PYTHONNOUSERSITE=1
    export PIP_NO_USER=1
    export BMS_CODE_ROOT="${params.code_root}"
    export XDG_CACHE_HOME="\$PWD/.bioemu2_cache/xdg"
    export TRITON_CACHE_DIR="\$PWD/.bioemu2_cache/triton"
    export BIOEMU2_EMBEDS_CACHE="\$PWD/.bioemu2_cache/embeds"
    export BIOEMU2_CCD_CACHE="\$PWD/.bioemu2_cache/ccd"
    export BIOEMU2_TEMPLATE_CACHE="\$PWD/.bioemu2_cache/templates"
    export MPLCONFIGDIR="\$PWD/.bioemu2_cache/matplotlib"
    mkdir -p "\$XDG_CACHE_HOME" "\$TRITON_CACHE_DIR" "\$BIOEMU2_EMBEDS_CACHE" "\$BIOEMU2_CCD_CACHE" "\$BIOEMU2_TEMPLATE_CACHE" "\$MPLCONFIGDIR" native_bioemu2/runtime

    IMG_ARGS=()
    if [ -f "\$PREFLIGHT/runtime-image-receipt.json" ]; then
      IMG_ARGS+=(--image-receipt "\$PREFLIGHT/runtime-image-receipt.json")
    fi
    EXECUTING_IMAGE="\${BMS_EXECUTING_IMAGE:-\${APPTAINER_CONTAINER:-\${SINGULARITY_CONTAINER:-}}}"
    if [ -n "\$EXECUTING_IMAGE" ] && [ -f "\$EXECUTING_IMAGE" ]; then
      IMG_ARGS+=(--runtime-image "\$EXECUTING_IMAGE")
    fi

    PARTIAL_DIR="\$(dirname "\$(readlink -f bioemu2_partial_anchor)")"
    mkdir -p "\$PARTIAL_DIR"

    python3 "\$WRAPPER" \
      --preflight "\$PREFLIGHT" \
      --weights-root /weights/bioemu2 \
      --out native_bioemu2 \
      --partial-dir "\$PARTIAL_DIR" \
      \${IMG_ARGS[@]+"\${IMG_ARGS[@]}"} 2>&1 | tee native_bioemu2/runtime/process.log

    FINALIZE_SCRIPT="\$PREFLIGHT/execution-snapshot/bms-wrapper/finalize_bioemu2_conformational_mapping.py"
    if [ ! -f "\$FINALIZE_SCRIPT" ]; then
      FINALIZE_SCRIPT="${params.code_root}/scripts/finalize_bioemu2_conformational_mapping.py"
    fi
    python3 "\$FINALIZE_SCRIPT" \
      --request "\$REQUEST" \
      --snapshots "\$SNAPSHOTS" \
      --native-root native_bioemu2 \
      --runtime native_bioemu2/runtime/bioemu2-runtime-attestation.json \
      --out canonical_bioemu2
    """
}

workflow CONFORMATIONAL_MAPPING_BIOEMU2 {
    take:
    request_tuples

    main:
    PrepareBioEmu2Execution(request_tuples)
    def prepared_with_partial = PrepareBioEmu2Execution.out.prepared.map { request_id, preflight ->
        def partial_dir = file("${workflow.workDir}/bioemu2_partial/${request_id}")
        partial_dir.mkdirs()
        def anchor = file("${partial_dir}/.partial_anchor")
        if (!anchor.exists()) {
            anchor.text = "${request_id}\n"
        }
        tuple(request_id, preflight, anchor)
    }
    CanonicalBioEmu2Ensemble(prepared_with_partial)

    emit:
    canonical = CanonicalBioEmu2Ensemble.out.canonical
    native_manifest = CanonicalBioEmu2Ensemble.out.native_manifest
    ensemble_manifest = CanonicalBioEmu2Ensemble.out.ensemble_manifest
}
