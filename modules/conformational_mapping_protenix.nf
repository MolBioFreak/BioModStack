nextflow.enable.dsl = 2

// Resolve on the host before container selection, including resumed preflight
// outputs. Only small reference/receipt files cross the task staging boundary.
def resolveProtenixSharedImage(preflight, storeRoot, python, codeRoot) {
    def command = [python.toString(), "${codeRoot}/scripts/prepare_runtime_image_attestation.py".toString(),
        '--resolve-reference', '--store-root', storeRoot.toString(),
        '--registry', preflight.resolve('request/cm_runtime_registry_v1.json').toString(),
        '--reference', preflight.resolve('runtime-image-reference.json').toString(),
        '--receipt', preflight.resolve('runtime-image-receipt.json').toString()]
    def process = new ProcessBuilder(command).start()
    def stdout = new StringBuffer()
    def stderr = new StringBuffer()
    process.waitForProcessOutput(stdout, stderr)
    if (process.exitValue() != 0) {
        throw new IllegalStateException("Protenix shared image verification failed: ${stderr}")
    }
    return stdout.toString().trim()
}

process PrepareProtenixExecution {
    tag "cm-protenix-preflight:${request_id}"
    stageInMode 'copy'

    input:
    tuple val(request_id), path(request_root)

    output:
    tuple val(request_id), path('protenix_preflight'), emit: prepared

    script:
    def image_path = params.protenix_container_path ?: "${params.container_dir}/protenix.sif"
    def image_store = params.runtime_image_store ?: System.getenv('BMS_RUNTIME_IMAGE_STORE') ?: "${params.container_dir}/.image-store"
    def cfRaw = (params.containsKey('use_colabfold_cuda_protenix') && params.use_colabfold_cuda_protenix != null) ? params.use_colabfold_cuda_protenix : params.use_colabfold_cuda
    def useCfProtenix = (cfRaw == true || cfRaw?.toString()?.trim()?.toLowerCase() in ['true', '1', 'yes', 'on'])
    if (!useCfProtenix) {
        return """
    #!/bin/bash
    set -euo pipefail
    REQUEST_ROOT="${request_root}"
    REQUEST="\$REQUEST_ROOT/cm_request_v1.json"
    REGISTRY="\$REQUEST_ROOT/cm_runtime_registry_v1.json"
    test -f "\$REQUEST"
    test -f "\$REQUEST_ROOT/cm_complex_snapshots_v1.json"
    test -f "\$REGISTRY"
    mkdir -p protenix_preflight/request
    cp -a "\$REQUEST_ROOT"/. protenix_preflight/request/

    ${params.api_python} ${params.code_root}/scripts/prepare_runtime_image_attestation.py \
      --image "${image_path}" --registry "\$REGISTRY" \
      --store-root "${image_store}" --reference protenix_preflight/runtime-image-reference.json \
      --receipt protenix_preflight/runtime-image-receipt.json
    ${params.api_python} ${params.code_root}/scripts/prepare_protenix_execution_snapshot.py \
      --registry "\$REGISTRY" --weights-root "${params.protenix_weights}" \
      --wrapper "${params.code_root}/scripts/run_protenix_inference.py" \
      --runtime-root protenix_preflight/execution-snapshot \
      --receipt protenix_preflight/execution-snapshot-receipt.json
    """
    }
    def cf_image_path = params.colabfold_cuda_container_path ?: (System.getenv('BMS_COLABFOLD_CUDA_CONTAINER_PATH') ?: (System.getenv('BMS_SELECTED_IMAGE_COLABFOLD_CUDA_SIF') ?: "${params.container_dir}/colabfold_cuda.sif"))
    def cf_weights = params.colabfold_cuda_weights ?: "${params.weights_root}/colabfold_cuda"
    return """
    #!/bin/bash
    set -euo pipefail
    REQUEST_ROOT="${request_root}"
    REQUEST="\$REQUEST_ROOT/cm_request_v1.json"
    REGISTRY="\$REQUEST_ROOT/cm_runtime_registry_v1.json"
    test -f "\$REQUEST"
    test -f "\$REQUEST_ROOT/cm_complex_snapshots_v1.json"
    test -f "\$REGISTRY"
    mkdir -p protenix_preflight/request
    cp -a "\$REQUEST_ROOT"/. protenix_preflight/request/

    ${params.api_python} ${params.code_root}/scripts/prepare_runtime_image_attestation.py \
      --image "${cf_image_path}" --registry "\$REGISTRY" \
      --store-root "${image_store}" --reference protenix_preflight/runtime-image-reference.json \
      --receipt protenix_preflight/runtime-image-receipt.json
    ${params.api_python} - "${params.code_root}" "\$REGISTRY" "${cf_weights}" protenix_preflight/execution-snapshot protenix_preflight/execution-snapshot-receipt.json <<'PY'
import sys
from pathlib import Path
code_root = Path(sys.argv[1]).resolve()
sys.path.insert(0, str(code_root / "platform" / "api"))
from services.conformational_mapping.protenix import prepare_colabfold_cuda_execution_snapshot
prepare_colabfold_cuda_execution_snapshot(
    registry_path=Path(sys.argv[2]),
    weights_root=Path(sys.argv[3]),
    wrapper=code_root / "scripts" / "finalize_protenix_conformational_mapping.py",
    runtime_root=Path(sys.argv[4]),
    receipt_path=Path(sys.argv[5]),
)
PY
    """
}

process CanonicalProtenixEnsemble {
    tag "cm-protenix:${request_id}"
    label 'Protenix'
    label 'gpu'
    container { runtime_image }
    containerOptions {
        def object_dir = new File(runtime_image.toString()).parent
        "${task.ext.containerOptions ?: ''} --bind ${object_dir}:${object_dir}:ro"
    }
    stageInMode 'copy'

    // This is host-side: validate again immediately before Apptainer starts,
    // and expose the same shared object read-only for in-container remeasurement.
    beforeScript {
        def store = params.runtime_image_store ?: System.getenv('BMS_RUNTIME_IMAGE_STORE') ?: "${params.container_dir}/.image-store"
        """
        ${params.api_python} ${params.code_root}/scripts/prepare_runtime_image_attestation.py \
          --resolve-reference --store-root "${store}" \
          --registry "${preflight_source}/request/cm_runtime_registry_v1.json" \
          --reference "${preflight_source}/runtime-image-reference.json" \
          --receipt "${preflight_source}/runtime-image-receipt.json" \
          --executing-image "${runtime_image}" >/dev/null || exit 1

        """
    }

    input:
    tuple val(request_id), path(preflight), val(runtime_image), val(preflight_source)

    output:
    tuple val(request_id), path('canonical_protenix'), emit: canonical
    path 'canonical_protenix/cm_native_artifacts_v1.json', emit: native_manifest
    path 'canonical_protenix/cm_ensemble_v1.json', emit: ensemble_manifest

    script:
    def image_store = params.runtime_image_store ?: System.getenv('BMS_RUNTIME_IMAGE_STORE') ?: "${params.container_dir}/.image-store"
    def cfRaw = (params.containsKey('use_colabfold_cuda_protenix') && params.use_colabfold_cuda_protenix != null) ? params.use_colabfold_cuda_protenix : params.use_colabfold_cuda
    def useCfProtenix = (cfRaw == true || cfRaw?.toString()?.trim()?.toLowerCase() in ['true', '1', 'yes', 'on'])
    if (!useCfProtenix) {
        return """
    #!/bin/bash
    set -euo pipefail
    PREFLIGHT="${preflight}"
    REQUEST="\$PREFLIGHT/request/cm_request_v1.json"
    SNAPSHOTS="\$PREFLIGHT/request/cm_complex_snapshots_v1.json"
    REGISTRY="\$PREFLIGHT/request/cm_runtime_registry_v1.json"
    IMAGE_RECEIPT="\$PREFLIGHT/runtime-image-receipt.json"
    EXECUTION_RECEIPT="\$PREFLIGHT/execution-snapshot-receipt.json"
    SNAPSHOT_ROOT="\$PREFLIGHT/execution-snapshot"
    test -f "\$REQUEST"
    test -f "\$SNAPSHOTS"
    test -f "\$REGISTRY"
    test -f "\$IMAGE_RECEIPT"
    test -f "\$EXECUTION_RECEIPT"

    RUNTIME_IMAGE="${runtime_image}"
    EXECUTING_IMAGE="\${BMS_EXECUTING_IMAGE:-\${APPTAINER_CONTAINER:-\${SINGULARITY_CONTAINER:-}}}"
    test -n "\$EXECUTING_IMAGE"
    python3 ${params.code_root}/scripts/prepare_runtime_image_attestation.py \
      --resolve-reference --store-root "${image_store}" --registry "\$REGISTRY" \
      --reference "\$PREFLIGHT/runtime-image-reference.json" --receipt "\$IMAGE_RECEIPT" \
      --executing-image "\$EXECUTING_IMAGE" >/dev/null
    test "\$EXECUTING_IMAGE" = "\$RUNTIME_IMAGE"

    mkdir -p native_protenix/runtime native_protenix/predictions
    cp "\$IMAGE_RECEIPT" native_protenix/runtime/runtime-image-receipt.json
    cp "\$EXECUTION_RECEIPT" native_protenix/runtime/execution-snapshot-receipt.json
    ${params.api_python} ${params.code_root}/scripts/prepare_protenix_conformational_mapping.py \
      --request "\$REQUEST" --snapshots "\$SNAPSHOTS" --out prepared_protenix
    cp prepared_protenix/protenix_input.json native_protenix/runtime/input.json
    cp prepared_protenix/cm_protenix_composition_audits_v1.json native_protenix/runtime/composition-audit.json
    cp prepared_protenix/cm_protenix_coordinate_context_v1.json native_protenix/runtime/coordinate-context.json
    python3 - "\$REQUEST" native_protenix/runtime/feature-policy.json native_protenix/runtime/config.json <<'PY'
import json, sys
from pathlib import Path
request = json.loads(Path(sys.argv[1]).read_text(encoding='utf-8'))
Path(sys.argv[2]).write_text(json.dumps(request['feature_policy'], sort_keys=True, separators=(',', ':')), encoding='utf-8')
Path(sys.argv[3]).write_text(json.dumps(request['runtime_policy'], sort_keys=True, separators=(',', ':')), encoding='utf-8')
PY
    python3 - "\$REQUEST" native_protenix/runtime <<'PY'
import json, sys
from pathlib import Path
request = json.loads(Path(sys.argv[1]).read_text(encoding='utf-8'))
root = Path(sys.argv[2])
policy = request['feature_policy']
mode = policy['mode']
records = {
  'preprocessing-record.json': {'kind':'preprocessing','mode':mode,'status':'configured','policy':policy},
  'msa-record.json': {
    'kind':'msa_features','mode':mode,
    'protein_msa_enabled':policy['protein_msa_enabled'],
    'rna_msa_enabled':policy['rna_msa_enabled'],
    'status':'enabled' if policy['protein_msa_enabled'] or policy['rna_msa_enabled'] else 'disabled',
  },
  'template-record.json': {
    'kind':'template_features','mode':mode,
    'templates_enabled':policy['templates_enabled'],
    'status':'enabled' if policy['templates_enabled'] else 'disabled',
  },
}
for name, value in records.items():
    (root / name).write_text(json.dumps(value, sort_keys=True, separators=(',', ':')), encoding='utf-8')
PY
    SEEDS="\$(python3 -c 'import json,sys; print(",".join(map(str,json.load(open(sys.argv[1]))["ordered_seeds"])))' "\$REQUEST")"
    SAMPLES="\$(python3 -c 'import json,sys; print(json.load(open(sys.argv[1]))["samples_per_seed"])' "\$REQUEST")"
    USE_DEFAULT="\$(python3 -c 'import json,sys; print(str(json.load(open(sys.argv[1]))["runtime_policy"]["use_default_params"]).lower())' "\$REQUEST")"
    USE_MSA="\$(python3 -c 'import json,sys; print(str(json.load(open(sys.argv[1]))["feature_policy"]["protein_msa_enabled"]).lower())' "\$REQUEST")"
    USE_TEMPLATE="\$(python3 -c 'import json,sys; print(str(json.load(open(sys.argv[1]))["feature_policy"]["templates_enabled"]).lower())' "\$REQUEST")"
    USE_RNA_MSA="\$(python3 -c 'import json,sys; print(str(json.load(open(sys.argv[1]))["feature_policy"]["rna_msa_enabled"]).lower())' "\$REQUEST")"
    CHECKPOINT_REL="\$(python3 - "\$REGISTRY" <<'PY'
import json, sys
from pathlib import PurePosixPath
value = json.load(open(sys.argv[1], encoding='utf-8'))['checkpoint_relative_path']
path = PurePosixPath(value)
if path.is_absolute() or any(part in {'', '.', '..'} for part in path.parts):
    raise SystemExit('unsafe checkpoint relative path')
print(path.as_posix())
PY
)"
    # Same selected native root as standalone prediction and antibody validation.
    # The installed bind is read-only; no checkpoint bytes enter task staging.
    export PROTENIX_ROOT_DIR="/protenix_weights"
    CHECKPOINT="\$PROTENIX_ROOT_DIR/\$CHECKPOINT_REL"
    WRAPPER="\$SNAPSHOT_ROOT/bms-wrapper/run_protenix_inference.py"
    test -f "\$CHECKPOINT"
    test -f "\$WRAPPER"
    python3 - "${params.code_root}/scripts" "\$EXECUTION_RECEIPT" "\$CHECKPOINT" "\$WRAPPER" <<'PY'
import sys
from pathlib import Path
sys.path.insert(0, sys.argv[1])
from attest_protenix_runtime import _validate_execution_receipt
_validate_execution_receipt(*(Path(value) for value in sys.argv[2:]))
PY
    # Installed weights/common data are immutable; generated caches are task-owned.
    export XDG_CACHE_HOME="\$PWD/.protenix_cache"
    export MPLCONFIGDIR="\$XDG_CACHE_HOME/matplotlib"
    export PYTHONNOUSERSITE=1 PIP_NO_USER=1
    _bms_jit_py=\$(command -v python3 || command -v python || true)
    if [ -n "\${_bms_jit_py}" ] && [ -f "${params.code_root}/scripts/lib/jit_cache.py" ]; then
        _bms_jit_exports=\$("\${_bms_jit_py}" "${params.code_root}/scripts/lib/jit_cache.py" --private-root "\$XDG_CACHE_HOME" --keys TORCH_EXTENSIONS_DIR,TRITON_CACHE_DIR,TORCHINDUCTOR_CACHE_DIR --ignore-existing-values /tmp/triton --shell-exports || true)
        if [ -n "\${_bms_jit_exports}" ]; then eval "\${_bms_jit_exports}"; fi
    fi
    if [ "\${TRITON_CACHE_DIR:-}" = "/tmp/triton" ] || [ -z "\${TRITON_CACHE_DIR:-}" ]; then export TRITON_CACHE_DIR="\$XDG_CACHE_HOME/triton"; fi
    export TORCH_EXTENSIONS_DIR="\${TORCH_EXTENSIONS_DIR:-\$XDG_CACHE_HOME/torch_extensions}"
    export TORCHINDUCTOR_CACHE_DIR="\${TORCHINDUCTOR_CACHE_DIR:-\$XDG_CACHE_HOME/inductor}"
    mkdir -p "\$XDG_CACHE_HOME" "\$TRITON_CACHE_DIR" "\$TORCH_EXTENSIONS_DIR" "\$TORCHINDUCTOR_CACHE_DIR" "\$MPLCONFIGDIR"

    EXTRA=()
    if [ "\$USE_DEFAULT" = false ]; then
      CYCLES="\$(python3 -c 'import json,sys; print(json.load(open(sys.argv[1]))["runtime_policy"]["n_cycle"])' "\$REQUEST")"
      STEPS="\$(python3 -c 'import json,sys; print(json.load(open(sys.argv[1]))["runtime_policy"]["n_step"])' "\$REQUEST")"
      EXTRA+=(--cycle "\$CYCLES" --step "\$STEPS")
    fi
    # Preserve the original request-derived input/composition audit. Hydrate a
    # separate native input, through the same declared controller service.
    PROTENIX_INPUT=prepared_protenix/protenix_input.json
    if [ "\$USE_RNA_MSA" = true ]; then
      printf '%s\\n' 'CM RNA-MSA is unsupported by the hosted protein-MSA artifact contract' >&2
      exit 1
    fi
    if [ "\$USE_MSA" = true ]; then
      python3 ${params.code_root}/scripts/prepare_protenix_msa.py \
        --generated-service protenix:generated_msa \
        --input_json "\$PROTENIX_INPUT" \
        --output_json native_protenix/runtime/msa-input.json \
        --out_dir native_protenix/runtime/msa-prepared \
        --report_json native_protenix/runtime/msa-prepared/msa-report.json \
        --backend "${params.msa_provider}"
      PROTENIX_INPUT=native_protenix/runtime/msa-input.json
    fi
    COMMAND_ARGS=(
      --input "\$PROTENIX_INPUT"
      --out_dir native_protenix/predictions
      --model_name protenix-v2 --seeds "\$SEEDS" --sample "\$SAMPLES"
      --use_default_params "\$USE_DEFAULT"
      --use_msa "\$USE_MSA" --use_template "\$USE_TEMPLATE" --use_rna_msa "\$USE_RNA_MSA"
      --cm-coordinate-ledger native_protenix/cm_protenix_coordinate_ledger_v1.jsonl
      --cm-coordinate-context prepared_protenix/cm_protenix_coordinate_context_v1.json
      "\${EXTRA[@]}"
    )
    python3 - native_protenix/runtime/command.json "\${COMMAND_ARGS[@]}" <<'PY'
import json, sys
from pathlib import Path
Path(sys.argv[1]).write_text(json.dumps(['run_protenix_inference.py', *sys.argv[2:]], separators=(',', ':')), encoding='utf-8')
PY
    STARTED_AT="\$(python3 -c 'from datetime import datetime,timezone; print(datetime.now(timezone.utc).isoformat().replace("+00:00","Z"))')"
    python3 "\$WRAPPER" "\${COMMAND_ARGS[@]}" 2>&1 | tee native_protenix/runtime/process.log

    cat > native_protenix/runtime/global-artifacts.json <<'JSON'
[
  {"semantic_role":"runtime_input","relative_path":"runtime/input.json"},
  {"semantic_role":"feature_policy","relative_path":"runtime/feature-policy.json"},
  {"semantic_role":"log","relative_path":"runtime/process.log"},
  {"semantic_role":"runtime_config","relative_path":"runtime/config.json"},
  {"semantic_role":"composition_audit","relative_path":"runtime/composition-audit.json"},
  {"semantic_role":"coordinate_ledger","relative_path":"cm_protenix_coordinate_ledger_v1.jsonl"},
  {"semantic_role":"coordinate_context","relative_path":"runtime/coordinate-context.json"},
  {"semantic_role":"preprocessing_record","relative_path":"runtime/preprocessing-record.json"},
  {"semantic_role":"msa_record","relative_path":"runtime/msa-record.json"},
  {"semantic_role":"template_record","relative_path":"runtime/template-record.json"},
  {"semantic_role":"runtime_attestation","relative_path":"runtime/protenix-runtime-attestation.json"},
  {"semantic_role":"runtime_image_receipt","relative_path":"runtime/runtime-image-receipt.json"},
  {"semantic_role":"execution_snapshot_receipt","relative_path":"runtime/execution-snapshot-receipt.json"}
]
JSON
    python3 ${params.code_root}/scripts/prepare_runtime_image_attestation.py \
      --resolve-reference --store-root "${image_store}" --registry "\$REGISTRY" \
      --reference "\$PREFLIGHT/runtime-image-reference.json" --receipt "\$IMAGE_RECEIPT" \
      --executing-image "\$EXECUTING_IMAGE" >/dev/null
    test -f "\$RUNTIME_IMAGE"
    python3 ${params.code_root}/scripts/attest_protenix_runtime.py \
      --registry "\$REGISTRY" --image-receipt "\$IMAGE_RECEIPT" \
      --runtime-image "\$RUNTIME_IMAGE" --checkpoint "\$CHECKPOINT" \
      --wrapper "\$WRAPPER" --execution-receipt "\$EXECUTION_RECEIPT" \
      --command-json native_protenix/runtime/command.json \
      --global-artifacts-json native_protenix/runtime/global-artifacts.json \
      --started-at "\$STARTED_AT" --model-name protenix-v2 \
      --output native_protenix/runtime/protenix-runtime-attestation.json
    ${params.api_python} ${params.code_root}/scripts/finalize_protenix_conformational_mapping.py \
      --request "\$REQUEST" --snapshots "\$SNAPSHOTS" \
      --native-root native_protenix \
      --runtime native_protenix/runtime/protenix-runtime-attestation.json \
      --out canonical_protenix
    """
    }
    def gpu_count = ((params.get('protenix_gpu_count', 1) ?: 1) as Integer)
    return """
    #!/bin/bash
    set -euo pipefail
    PREFLIGHT="${preflight}"
    REQUEST="\$PREFLIGHT/request/cm_request_v1.json"
    SNAPSHOTS="\$PREFLIGHT/request/cm_complex_snapshots_v1.json"
    REGISTRY="\$PREFLIGHT/request/cm_runtime_registry_v1.json"
    IMAGE_RECEIPT="\$PREFLIGHT/runtime-image-receipt.json"
    EXECUTION_RECEIPT="\$PREFLIGHT/execution-snapshot-receipt.json"
    SNAPSHOT_ROOT="\$PREFLIGHT/execution-snapshot"
    test -f "\$REQUEST"
    test -f "\$SNAPSHOTS"
    test -f "\$REGISTRY"
    test -f "\$IMAGE_RECEIPT"
    test -f "\$EXECUTION_RECEIPT"

    RUNTIME_IMAGE="${runtime_image}"
    EXECUTING_IMAGE="\${BMS_EXECUTING_IMAGE:-\${APPTAINER_CONTAINER:-\${SINGULARITY_CONTAINER:-}}}"
    test -n "\$EXECUTING_IMAGE"
    python3 ${params.code_root}/scripts/prepare_runtime_image_attestation.py \
      --resolve-reference --store-root "${image_store}" --registry "\$REGISTRY" \
      --reference "\$PREFLIGHT/runtime-image-reference.json" --receipt "\$IMAGE_RECEIPT" \
      --executing-image "\$EXECUTING_IMAGE" >/dev/null
    test "\$EXECUTING_IMAGE" = "\$RUNTIME_IMAGE"

    mkdir -p native_protenix/runtime native_protenix/predictions
    cp "\$IMAGE_RECEIPT" native_protenix/runtime/runtime-image-receipt.json
    cp "\$EXECUTION_RECEIPT" native_protenix/runtime/execution-snapshot-receipt.json
    ${params.api_python} ${params.code_root}/scripts/prepare_protenix_conformational_mapping.py \
      --request "\$REQUEST" --snapshots "\$SNAPSHOTS" --out prepared_protenix
    cp prepared_protenix/protenix_input.json native_protenix/runtime/input.json
    cp prepared_protenix/cm_protenix_composition_audits_v1.json native_protenix/runtime/composition-audit.json
    cp prepared_protenix/cm_protenix_coordinate_context_v1.json native_protenix/runtime/coordinate-context.json
    python3 - "\$REQUEST" native_protenix/runtime/feature-policy.json native_protenix/runtime/config.json native_protenix/runtime <<'PY'
import json, sys
from pathlib import Path
request = json.loads(Path(sys.argv[1]).read_text(encoding='utf-8'))
Path(sys.argv[2]).write_text(json.dumps(request['feature_policy'], sort_keys=True, separators=(',', ':')), encoding='utf-8')
Path(sys.argv[3]).write_text(json.dumps(request['runtime_policy'], sort_keys=True, separators=(',', ':')), encoding='utf-8')
root = Path(sys.argv[4])
policy = request['feature_policy']
mode = policy['mode']
for name, value in {
  'preprocessing-record.json': {'kind':'preprocessing','mode':mode,'status':'configured','policy':policy},
  'msa-record.json': {
    'kind':'msa_features','mode':mode,
    'protein_msa_enabled':policy['protein_msa_enabled'],
    'rna_msa_enabled':policy['rna_msa_enabled'],
    'status':'enabled' if policy['protein_msa_enabled'] or policy['rna_msa_enabled'] else 'disabled',
  },
  'template-record.json': {
    'kind':'template_features','mode':mode,
    'templates_enabled':policy['templates_enabled'],
    'status':'enabled' if policy['templates_enabled'] else 'disabled',
  },
}.items():
    (root / name).write_text(json.dumps(value, sort_keys=True, separators=(',', ':')), encoding='utf-8')
PY
    USE_MSA="\$(python3 -c 'import json,sys; print(str(json.load(open(sys.argv[1]))["feature_policy"]["protein_msa_enabled"]).lower())' "\$REQUEST")"
    USE_RNA_MSA="\$(python3 -c 'import json,sys; print(str(json.load(open(sys.argv[1]))["feature_policy"]["rna_msa_enabled"]).lower())' "\$REQUEST")"
    if [ "\$USE_RNA_MSA" = true ]; then
      printf '%s\\n' 'CM RNA-MSA is unsupported by the hosted protein-MSA artifact contract' >&2
      exit 1
    fi
    PROTENIX_INPUT=prepared_protenix/protenix_input.json
    if [ "\$USE_MSA" = true ]; then
      python3 ${params.code_root}/scripts/prepare_protenix_msa.py \
        --generated-service protenix:generated_msa \
        --input_json "\$PROTENIX_INPUT" \
        --output_json native_protenix/runtime/msa-input.json \
        --out_dir native_protenix/runtime/msa-prepared \
        --report_json native_protenix/runtime/msa-prepared/msa-report.json \
        --backend "${params.msa_provider}"
      PROTENIX_INPUT=native_protenix/runtime/msa-input.json
    fi

    CHECKPOINT="/cf_weights/af3am-protenix2/protenix2.int8.bin.zst"
    WRAPPER="\$SNAPSHOT_ROOT/bms-wrapper/finalize_protenix_conformational_mapping.py"
    PROVENANCE_PATH="\${BMS_COLABFOLD_CUDA_BUILD_PROVENANCE_PATH:-/opt/colabfold-cuda/BUILD_PROVENANCE.json}"
    test -f "\$CHECKPOINT"
    test -f "\$WRAPPER"
    test -f "\$PROVENANCE_PATH"
    STARTED_AT="\$(python3 -c 'from datetime import datetime,timezone; print(datetime.now(timezone.utc).isoformat().replace("+00:00","Z"))')"

    ${params.api_python} - "${params.code_root}" "\$REQUEST" "\$PROTENIX_INPUT" native_protenix /cf_weights /protenix_weights/common/components.cif "${gpu_count}" 2>&1 <<'PY' | tee native_protenix/runtime/process.log
import json, sys
from pathlib import Path
code_root = Path(sys.argv[1]).resolve()
sys.path.insert(0, str(code_root / "platform" / "api"))
from services.conformational_mapping.protenix import run_colabfold_cuda_protenix_ensemble
request = json.loads(Path(sys.argv[2]).read_text(encoding="utf-8"))
ccd = Path(sys.argv[6]) if Path(sys.argv[6]).is_file() else None
run_colabfold_cuda_protenix_ensemble(
    request=request,
    input_json_path=Path(sys.argv[3]),
    native_root=Path(sys.argv[4]),
    cf_weights_dir=Path(sys.argv[5]),
    ccd_path=ccd,
    gpu_count=int(sys.argv[7]),
)
PY

    cat > native_protenix/runtime/global-artifacts.json <<'JSON'
[
  {"semantic_role":"runtime_input","relative_path":"runtime/input.json"},
  {"semantic_role":"feature_policy","relative_path":"runtime/feature-policy.json"},
  {"semantic_role":"log","relative_path":"runtime/process.log"},
  {"semantic_role":"runtime_config","relative_path":"runtime/config.json"},
  {"semantic_role":"composition_audit","relative_path":"runtime/composition-audit.json"},
  {"semantic_role":"coordinate_ledger","relative_path":"cm_protenix_coordinate_ledger_v1.jsonl"},
  {"semantic_role":"coordinate_context","relative_path":"runtime/coordinate-context.json"},
  {"semantic_role":"preprocessing_record","relative_path":"runtime/preprocessing-record.json"},
  {"semantic_role":"msa_record","relative_path":"runtime/msa-record.json"},
  {"semantic_role":"template_record","relative_path":"runtime/template-record.json"},
  {"semantic_role":"runtime_attestation","relative_path":"runtime/protenix-runtime-attestation.json"},
  {"semantic_role":"runtime_image_receipt","relative_path":"runtime/runtime-image-receipt.json"},
  {"semantic_role":"execution_snapshot_receipt","relative_path":"runtime/execution-snapshot-receipt.json"}
]
JSON
    python3 ${params.code_root}/scripts/prepare_runtime_image_attestation.py \
      --resolve-reference --store-root "${image_store}" --registry "\$REGISTRY" \
      --reference "\$PREFLIGHT/runtime-image-reference.json" --receipt "\$IMAGE_RECEIPT" \
      --executing-image "\$EXECUTING_IMAGE" >/dev/null
    ${params.api_python} - "${params.code_root}" "\$REGISTRY" "\$IMAGE_RECEIPT" "\$RUNTIME_IMAGE" "\$CHECKPOINT" "\$PROVENANCE_PATH" "\$WRAPPER" "\$EXECUTION_RECEIPT" native_protenix/runtime/global-artifacts.json "\$STARTED_AT" native_protenix/runtime/protenix-runtime-attestation.json <<'PY'
import json, sys
from pathlib import Path
code_root = Path(sys.argv[1]).resolve()
sys.path.insert(0, str(code_root / "platform" / "api"))
from services.conformational_mapping.protenix import (
    _atomic_json,
    build_colabfold_cuda_protenix_runtime_attestation,
)
att = build_colabfold_cuda_protenix_runtime_attestation(
    registry=json.loads(Path(sys.argv[2]).read_text(encoding="utf-8")),
    image_receipt_path=Path(sys.argv[3]),
    runtime_image=Path(sys.argv[4]),
    checkpoint=Path(sys.argv[5]),
    build_provenance=json.loads(Path(sys.argv[6]).read_text(encoding="utf-8")),
    wrapper=Path(sys.argv[7]),
    execution_receipt_path=Path(sys.argv[8]),
    command=["cf-af3", "--model=protenix2", "--weights-dir=/cf_weights"],
    global_artifacts=json.loads(Path(sys.argv[9]).read_text(encoding="utf-8")),
    started_at=sys.argv[10],
)
_atomic_json(Path(sys.argv[11]), att)
PY
    ${params.api_python} ${params.code_root}/scripts/finalize_protenix_conformational_mapping.py \
      --request "\$REQUEST" --snapshots "\$SNAPSHOTS" \
      --native-root native_protenix \
      --runtime native_protenix/runtime/protenix-runtime-attestation.json \
      --out canonical_protenix
    """
}

workflow CONFORMATIONAL_MAPPING_PROTENIX {
    take:
    request_tuples

    main:
    PrepareProtenixExecution(request_tuples)
    prepared_images = PrepareProtenixExecution.out.prepared.map { request_id, preflight ->
        def store = params.runtime_image_store ?: System.getenv('BMS_RUNTIME_IMAGE_STORE') ?: "${params.container_dir}/.image-store"
        tuple(request_id, preflight, resolveProtenixSharedImage(preflight, store, params.api_python, params.code_root), preflight.toString())
    }
    CanonicalProtenixEnsemble(prepared_images)

    emit:
    canonical = CanonicalProtenixEnsemble.out.canonical
    native_manifest = CanonicalProtenixEnsemble.out.native_manifest
    ensemble_manifest = CanonicalProtenixEnsemble.out.ensemble_manifest
}
