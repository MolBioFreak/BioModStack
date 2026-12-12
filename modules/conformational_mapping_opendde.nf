nextflow.enable.dsl = 2

// Resolve on the host before container selection, including resumed preflight
// outputs. Only small reference/receipt files cross the task staging boundary.
def resolveOpenDDESharedImage(preflight, storeRoot, python, codeRoot) {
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
        throw new IllegalStateException("OpenDDE v2 shared image verification failed: ${stderr}")
    }
    return stdout.toString().trim()
}

process PrepareOpenDDEExecution {
    tag "cm-opendde-preflight:${request_id}"
    stageInMode 'copy'

    input:
    tuple val(request_id), path(request_root)

    output:
    tuple val(request_id), path('opendde_preflight'), emit: prepared

    script:
    def image_path = params.opendde_container_path ?: "${params.container_dir}/opendde.sif"
    def image_store = params.runtime_image_store ?: System.getenv('BMS_RUNTIME_IMAGE_STORE') ?: "${params.container_dir}/.image-store"
    def cfRaw = (params.containsKey('use_colabfold_cuda_opendde') && params.use_colabfold_cuda_opendde != null) ? params.use_colabfold_cuda_opendde : params.use_colabfold_cuda
    def use_cf = (cfRaw == true || cfRaw?.toString()?.trim()?.toLowerCase() in ['true', '1', 'yes', 'on']) && ((params.get('opendde_cp_size', 1) ?: 1) as Integer) <= 1
    if (!use_cf) {
        return """
    #!/bin/bash
    set -euo pipefail
    REQUEST_ROOT="${request_root}"
    REQUEST="\$REQUEST_ROOT/cm_request_v1.json"
    REGISTRY="\$REQUEST_ROOT/cm_runtime_registry_v1.json"
    test -f "\$REQUEST"
    test -f "\$REQUEST_ROOT/cm_complex_snapshots_v1.json"
    test -f "\$REGISTRY"
    mkdir -p opendde_preflight/request
    cp -a "\$REQUEST_ROOT"/. opendde_preflight/request/

    ${params.api_python} ${params.code_root}/scripts/prepare_runtime_image_attestation.py \
      --image "${image_path}" --registry "\$REGISTRY" \
      --store-root "${image_store}" --reference opendde_preflight/runtime-image-reference.json \
      --receipt opendde_preflight/runtime-image-receipt.json
    ${params.api_python} ${params.code_root}/scripts/prepare_opendde_execution_snapshot.py \
      --registry "\$REGISTRY" --weights-root "${params.opendde_weights}" \
      --wrapper "${params.code_root}/scripts/run_opendde_inference.py" \
      --runtime-root opendde_preflight/execution-snapshot \
      --receipt opendde_preflight/execution-snapshot-receipt.json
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
    mkdir -p opendde_preflight/request
    cp -a "\$REQUEST_ROOT"/. opendde_preflight/request/

    ${params.api_python} ${params.code_root}/scripts/prepare_runtime_image_attestation.py \
      --image "${cf_image_path}" --registry "\$REGISTRY" \
      --store-root "${image_store}" --reference opendde_preflight/runtime-image-reference.json \
      --receipt opendde_preflight/runtime-image-receipt.json
    ${params.api_python} - "${params.code_root}" "\$REGISTRY" "${cf_weights}" opendde_preflight/execution-snapshot opendde_preflight/execution-snapshot-receipt.json <<'PY'
import sys
from pathlib import Path
code_root = Path(sys.argv[1]).resolve()
sys.path.insert(0, str(code_root / "platform" / "api"))
from services.conformational_mapping.opendde import prepare_colabfold_cuda_execution_snapshot
prepare_colabfold_cuda_execution_snapshot(
    registry_path=Path(sys.argv[2]),
    weights_root=Path(sys.argv[3]),
    wrapper=code_root / "scripts" / "finalize_opendde_conformational_mapping.py",
    runtime_root=Path(sys.argv[4]),
    receipt_path=Path(sys.argv[5]),
)
PY
    """
}

process CanonicalOpenDDEEnsemble {
    tag "cm-opendde:${request_id}"
    label 'OpenDDE'
    label 'gpu'
    container { runtime_image }
    containerOptions {
        def object_dir = new File(runtime_image.toString()).parent
        "${task.ext.containerOptions ?: ''} --bind ${object_dir}:${object_dir}:ro"
    }
    stageInMode 'copy'

    // Host-side check immediately before Apptainer/udocker starts, binding the
    // same verified shared object read-only for in-container remeasurement.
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
    tuple val(request_id), path('canonical_opendde'), emit: canonical
    path 'canonical_opendde/cm_native_artifacts_v1.json', emit: native_manifest
    path 'canonical_opendde/cm_ensemble_v1.json', emit: ensemble_manifest

    script:
    def image_store = params.runtime_image_store ?: System.getenv('BMS_RUNTIME_IMAGE_STORE') ?: "${params.container_dir}/.image-store"
    def cfRaw = (params.containsKey('use_colabfold_cuda_opendde') && params.use_colabfold_cuda_opendde != null) ? params.use_colabfold_cuda_opendde : params.use_colabfold_cuda
    def use_cf = (cfRaw == true || cfRaw?.toString()?.trim()?.toLowerCase() in ['true', '1', 'yes', 'on']) && ((params.get('opendde_cp_size', 1) ?: 1) as Integer) <= 1
    if (!use_cf) {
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

    mkdir -p native_opendde/runtime native_opendde/predictions
    cp "\$IMAGE_RECEIPT" native_opendde/runtime/runtime-image-receipt.json
    cp "\$EXECUTION_RECEIPT" native_opendde/runtime/execution-snapshot-receipt.json
    ${params.api_python} ${params.code_root}/scripts/prepare_opendde_conformational_mapping.py \
      --request "\$REQUEST" --snapshots "\$SNAPSHOTS" --out prepared_opendde
    cp prepared_opendde/opendde_input.json native_opendde/runtime/input.json
    cp prepared_opendde/cm_opendde_composition_audits_v1.json native_opendde/runtime/composition-audit.json
    cp prepared_opendde/cm_opendde_coordinate_context_v1.json native_opendde/runtime/coordinate-context.json
    python3 - "\$REQUEST" native_opendde/runtime/feature-policy.json native_opendde/runtime/config.json <<'PY'
import json, sys
from pathlib import Path
request = json.loads(Path(sys.argv[1]).read_text(encoding='utf-8'))
Path(sys.argv[2]).write_text(json.dumps(request['feature_policy'], sort_keys=True, separators=(',', ':')), encoding='utf-8')
config = {'runtime_policy': request['runtime_policy'], 'opendde': request.get('opendde') or {}}
Path(sys.argv[3]).write_text(json.dumps(config, sort_keys=True, separators=(',', ':')), encoding='utf-8')
PY
    python3 - "\$REQUEST" native_opendde/runtime <<'PY'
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
    'rna_msa_enabled':False,
    'status':'enabled' if policy['protein_msa_enabled'] else 'disabled',
  },
  'template-record.json': {
    'kind':'template_features','mode':mode,
    'templates_enabled':False,
    'status':'disabled',
  },
}
for name, value in records.items():
    (root / name).write_text(json.dumps(value, sort_keys=True, separators=(',', ':')), encoding='utf-8')
PY
    eval "\$(python3 - "\$REQUEST" <<'PY'
import json, shlex, sys
req = json.load(open(sys.argv[1], encoding='utf-8'))
rp = req['runtime_policy']
fp = req['feature_policy']
od = req.get('opendde') or {}
use_default = bool(rp.get('use_default_params', True))
cycle = 10 if use_default else int(rp['n_cycle'])
step = 200 if use_default else int(rp['n_step'])
ckpt = str(od.get('checkpoint', 'opendde_v2'))
if ckpt != 'opendde_v2':
    raise SystemExit(f'OpenDDE v2-only policy rejected checkpoint {ckpt!r}')
if fp.get('templates_enabled'):
    raise SystemExit('CM OpenDDE v2 enforces --use_template false')
if fp.get('rna_msa_enabled'):
    raise SystemExit('CM OpenDDE v2 enforces --use_rna_msa false')
vals = {
    'SEEDS': ','.join(map(str, req['ordered_seeds'])),
    'SAMPLES': str(int(req['samples_per_seed'])),
    'CYCLES': str(cycle),
    'STEPS': str(step),
    'USE_MSA': str(bool(fp['protein_msa_enabled'])).lower(),
    'DTYPE': str(od.get('dtype', 'bf16')),
    'KERNEL_MODE': str(od.get('kernel_mode', 'auto')),
    'LOW_MEMORY': str(bool(od.get('low_memory', False))).lower(),
    'NUMERIC_MODE': str(od.get('numeric_mode', 'default')),
    'ENABLE_TF32': str(bool(od.get('enable_tf32', True))).lower(),
    'ENABLE_CACHE': str(bool(od.get('enable_cache', True))).lower(),
    'ENABLE_FUSION': str(bool(od.get('enable_fusion', True))).lower(),
    'DETERMINISTIC': str(bool(od.get('deterministic', False))).lower(),
    'TRIATT_KERNEL': str(od.get('triatt_kernel', 'auto')),
    'TRIMUL_KERNEL': str(od.get('trimul_kernel', 'auto')),
    'CP_SIZE': str(int(od.get('cp_size', 1))),
}
for k, v in vals.items():
    print(f'{k}={shlex.quote(v)}')
PY
)"
    CHECKPOINT_REL="\$(python3 - "\$REGISTRY" <<'PY'
import json, sys
from pathlib import PurePosixPath
value = json.load(open(sys.argv[1], encoding='utf-8'))['checkpoint_relative_path']
path = PurePosixPath(value)
if path.is_absolute() or any(part in {'', '.', '..'} for part in path.parts):
    raise SystemExit('unsafe checkpoint relative path')
if path.as_posix() != 'checkpoint/opendde_v2.pt':
    raise SystemExit(f'OpenDDE v2-only policy rejected checkpoint path: {path.as_posix()}')
print(path.as_posix())
PY
)"
    # Read-only installed OpenDDE weights mount; zero checkpoint copy into task staging.
    OPENDDE_WEIGHTS_DIR="\${BMS_OPENDDE_WEIGHTS_DIR:-/opendde_weights}"
    CHECKPOINT="\$OPENDDE_WEIGHTS_DIR/\$CHECKPOINT_REL"
    WRAPPER="\$SNAPSHOT_ROOT/bms-wrapper/run_opendde_inference.py"
    test -f "\$CHECKPOINT"
    test -f "\$WRAPPER"
    python3 ${params.code_root}/scripts/prepare_opendde_execution_snapshot.py \
      --verify-receipt --receipt "\$EXECUTION_RECEIPT" \
      --checkpoint "\$CHECKPOINT" --wrapper "\$WRAPPER"
    export PYTHONNOUSERSITE=1 PIP_NO_USER=1

    # Hydrate controller-prepared protein MSAs only (Vast Apptainer + Colab udocker).
    OPENDDE_INPUT=prepared_opendde/opendde_input.json
    if [ "\$USE_MSA" = true ]; then
      python3 ${params.code_root}/scripts/prepare_protenix_msa.py \
        --generated-service protenix:generated_msa \
        --input_json "\$OPENDDE_INPUT" \
        --output_json native_opendde/runtime/msa-input.json \
        --out_dir native_opendde/runtime/msa-prepared \
        --report_json native_opendde/runtime/msa-prepared/msa-report.json \
        --backend "${params.msa_provider}"
      OPENDDE_INPUT=native_opendde/runtime/msa-input.json
    fi

    COMMAND_ARGS=(
      --weights-dir "\$OPENDDE_WEIGHTS_DIR"
      --work-cache "\$PWD/.opendde_cache"
      --checkpoint opendde_v2
      --input "\$OPENDDE_INPUT"
      --out-dir native_opendde/predictions
      --seeds "\$SEEDS"
      --sample "\$SAMPLES"
      --cycle "\$CYCLES"
      --step "\$STEPS"
      --dtype "\$DTYPE"
      --use-msa "\$USE_MSA"
      --kernel-mode "\$KERNEL_MODE"
      --low-memory "\$LOW_MEMORY"
      --numeric-mode "\$NUMERIC_MODE"
      --enable-tf32 "\$ENABLE_TF32"
      --enable-cache "\$ENABLE_CACHE"
      --enable-fusion "\$ENABLE_FUSION"
      --deterministic "\$DETERMINISTIC"
      --triatt-kernel "\$TRIATT_KERNEL"
      --trimul-kernel "\$TRIMUL_KERNEL"
      --cp-size "\$CP_SIZE"
      --need-atom-confidence true
      --use-tfg-guidance false
      --manifest-out native_opendde/runtime/opendde-run-manifest.json
    )
    python3 - native_opendde/runtime/command.json "\${COMMAND_ARGS[@]}" <<'PY'
import json, sys
from pathlib import Path
Path(sys.argv[1]).write_text(json.dumps(['run_opendde_inference.py', *sys.argv[2:]], separators=(',', ':')), encoding='utf-8')
PY
    STARTED_AT="\$(python3 -c 'from datetime import datetime,timezone; print(datetime.now(timezone.utc).isoformat().replace("+00:00","Z"))')"
    python3 "\$WRAPPER" "\${COMMAND_ARGS[@]}" 2>&1 | tee native_opendde/runtime/process.log

    ${params.api_python} ${params.code_root}/scripts/finalize_opendde_conformational_mapping.py \
      --emit-ledger --request "\$REQUEST" \
      --context prepared_opendde/cm_opendde_coordinate_context_v1.json \
      --native-root native_opendde \
      --ledger native_opendde/cm_opendde_coordinate_ledger_v1.jsonl

    cat > native_opendde/runtime/global-artifacts.json <<'JSON'
[
  {"semantic_role":"runtime_input","relative_path":"runtime/input.json"},
  {"semantic_role":"feature_policy","relative_path":"runtime/feature-policy.json"},
  {"semantic_role":"log","relative_path":"runtime/process.log"},
  {"semantic_role":"runtime_config","relative_path":"runtime/config.json"},
  {"semantic_role":"composition_audit","relative_path":"runtime/composition-audit.json"},
  {"semantic_role":"coordinate_ledger","relative_path":"cm_opendde_coordinate_ledger_v1.jsonl"},
  {"semantic_role":"coordinate_context","relative_path":"runtime/coordinate-context.json"},
  {"semantic_role":"preprocessing_record","relative_path":"runtime/preprocessing-record.json"},
  {"semantic_role":"msa_record","relative_path":"runtime/msa-record.json"},
  {"semantic_role":"template_record","relative_path":"runtime/template-record.json"},
  {"semantic_role":"runtime_attestation","relative_path":"runtime/opendde-runtime-attestation.json"},
  {"semantic_role":"runtime_image_receipt","relative_path":"runtime/runtime-image-receipt.json"},
  {"semantic_role":"execution_snapshot_receipt","relative_path":"runtime/execution-snapshot-receipt.json"}
]
JSON
    python3 ${params.code_root}/scripts/prepare_runtime_image_attestation.py \
      --resolve-reference --store-root "${image_store}" --registry "\$REGISTRY" \
      --reference "\$PREFLIGHT/runtime-image-reference.json" --receipt "\$IMAGE_RECEIPT" \
      --executing-image "\$EXECUTING_IMAGE" >/dev/null
    test -f "\$RUNTIME_IMAGE"
    PROVENANCE_PATH="\${BMS_OPENDDE_BUILD_PROVENANCE_PATH:-/opt/opendde/BUILD_PROVENANCE.json}"
    test -f "\$PROVENANCE_PATH"
    ${params.api_python} ${params.code_root}/scripts/finalize_opendde_conformational_mapping.py \
      --attest-runtime \
      --registry "\$REGISTRY" --image-receipt "\$IMAGE_RECEIPT" \
      --runtime-image "\$RUNTIME_IMAGE" --checkpoint "\$CHECKPOINT" \
      --wrapper "\$WRAPPER" --execution-receipt "\$EXECUTION_RECEIPT" \
      --provenance "\$PROVENANCE_PATH" \
      --command-json native_opendde/runtime/command.json \
      --global-artifacts-json native_opendde/runtime/global-artifacts.json \
      --started-at "\$STARTED_AT" \
      --output native_opendde/runtime/opendde-runtime-attestation.json
    ${params.api_python} ${params.code_root}/scripts/finalize_opendde_conformational_mapping.py \
      --request "\$REQUEST" --snapshots "\$SNAPSHOTS" \
      --native-root native_opendde \
      --runtime native_opendde/runtime/opendde-runtime-attestation.json \
      --out canonical_opendde
    """
    }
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

    mkdir -p native_opendde/runtime native_opendde/predictions
    cp "\$IMAGE_RECEIPT" native_opendde/runtime/runtime-image-receipt.json
    cp "\$EXECUTION_RECEIPT" native_opendde/runtime/execution-snapshot-receipt.json
    ${params.api_python} ${params.code_root}/scripts/prepare_opendde_conformational_mapping.py \
      --request "\$REQUEST" --snapshots "\$SNAPSHOTS" --out prepared_opendde
    cp prepared_opendde/opendde_input.json native_opendde/runtime/input.json
    cp prepared_opendde/cm_opendde_composition_audits_v1.json native_opendde/runtime/composition-audit.json
    cp prepared_opendde/cm_opendde_coordinate_context_v1.json native_opendde/runtime/coordinate-context.json
    python3 - "\$REQUEST" native_opendde/runtime/feature-policy.json native_opendde/runtime/config.json native_opendde/runtime <<'PY'
import json, sys
from pathlib import Path
request = json.loads(Path(sys.argv[1]).read_text(encoding='utf-8'))
Path(sys.argv[2]).write_text(json.dumps(request['feature_policy'], sort_keys=True, separators=(',', ':')), encoding='utf-8')
config = {'runtime_policy': request['runtime_policy'], 'opendde': request.get('opendde') or {}}
Path(sys.argv[3]).write_text(json.dumps(config, sort_keys=True, separators=(',', ':')), encoding='utf-8')
root = Path(sys.argv[4])
policy = request['feature_policy']
mode = policy['mode']
for name, value in {
  'preprocessing-record.json': {'kind':'preprocessing','mode':mode,'status':'configured','policy':policy},
  'msa-record.json': {
    'kind':'msa_features','mode':mode,
    'protein_msa_enabled':policy['protein_msa_enabled'],
    'rna_msa_enabled':False,
    'status':'enabled' if policy['protein_msa_enabled'] else 'disabled',
  },
  'template-record.json': {
    'kind':'template_features','mode':mode,
    'templates_enabled':False,
    'status':'disabled',
  },
}.items():
    (root / name).write_text(json.dumps(value, sort_keys=True, separators=(',', ':')), encoding='utf-8')
PY
    USE_MSA="\$(python3 -c 'import json,sys; print(str(json.load(open(sys.argv[1]))["feature_policy"]["protein_msa_enabled"]).lower())' "\$REQUEST")"
    OPENDDE_INPUT=prepared_opendde/opendde_input.json
    if [ "\$USE_MSA" = true ]; then
      python3 ${params.code_root}/scripts/prepare_protenix_msa.py \
        --generated-service protenix:generated_msa \
        --input_json "\$OPENDDE_INPUT" \
        --output_json native_opendde/runtime/msa-input.json \
        --out_dir native_opendde/runtime/msa-prepared \
        --report_json native_opendde/runtime/msa-prepared/msa-report.json \
        --backend "${params.msa_provider}"
      OPENDDE_INPUT=native_opendde/runtime/msa-input.json
    fi

    CHECKPOINT="/cf_weights/af3am-opendde_v2/opendde_v2.int8.bin.zst"
    WRAPPER="\$SNAPSHOT_ROOT/bms-wrapper/finalize_opendde_conformational_mapping.py"
    PROVENANCE_PATH="\${BMS_COLABFOLD_CUDA_BUILD_PROVENANCE_PATH:-/opt/colabfold-cuda/BUILD_PROVENANCE.json}"
    test -f "\$CHECKPOINT"
    test -f "\$WRAPPER"
    test -f "\$PROVENANCE_PATH"
    STARTED_AT="\$(python3 -c 'from datetime import datetime,timezone; print(datetime.now(timezone.utc).isoformat().replace("+00:00","Z"))')"

    ${params.api_python} - "${params.code_root}" "\$REQUEST" "\$OPENDDE_INPUT" native_opendde /cf_weights /opendde_weights/common/components.cif 2>&1 <<'PY' | tee native_opendde/runtime/process.log
import json, sys
from pathlib import Path
code_root = Path(sys.argv[1]).resolve()
sys.path.insert(0, str(code_root / "platform" / "api"))
from services.conformational_mapping.opendde import run_colabfold_cuda_opendde_ensemble
request = json.loads(Path(sys.argv[2]).read_text(encoding="utf-8"))
ccd = Path(sys.argv[6]) if Path(sys.argv[6]).is_file() else None
run_colabfold_cuda_opendde_ensemble(
    request=request,
    input_json_path=Path(sys.argv[3]),
    native_root=Path(sys.argv[4]),
    cf_weights_dir=Path(sys.argv[5]),
    ccd_path=ccd,
)
PY

    ${params.api_python} ${params.code_root}/scripts/finalize_opendde_conformational_mapping.py \
      --emit-ledger --request "\$REQUEST" \
      --context prepared_opendde/cm_opendde_coordinate_context_v1.json \
      --native-root native_opendde \
      --ledger native_opendde/cm_opendde_coordinate_ledger_v1.jsonl

    cat > native_opendde/runtime/global-artifacts.json <<'JSON'
[
  {"semantic_role":"runtime_input","relative_path":"runtime/input.json"},
  {"semantic_role":"feature_policy","relative_path":"runtime/feature-policy.json"},
  {"semantic_role":"log","relative_path":"runtime/process.log"},
  {"semantic_role":"runtime_config","relative_path":"runtime/config.json"},
  {"semantic_role":"composition_audit","relative_path":"runtime/composition-audit.json"},
  {"semantic_role":"coordinate_ledger","relative_path":"cm_opendde_coordinate_ledger_v1.jsonl"},
  {"semantic_role":"coordinate_context","relative_path":"runtime/coordinate-context.json"},
  {"semantic_role":"preprocessing_record","relative_path":"runtime/preprocessing-record.json"},
  {"semantic_role":"msa_record","relative_path":"runtime/msa-record.json"},
  {"semantic_role":"template_record","relative_path":"runtime/template-record.json"},
  {"semantic_role":"runtime_attestation","relative_path":"runtime/opendde-runtime-attestation.json"},
  {"semantic_role":"runtime_image_receipt","relative_path":"runtime/runtime-image-receipt.json"},
  {"semantic_role":"execution_snapshot_receipt","relative_path":"runtime/execution-snapshot-receipt.json"}
]
JSON
    python3 ${params.code_root}/scripts/prepare_runtime_image_attestation.py \
      --resolve-reference --store-root "${image_store}" --registry "\$REGISTRY" \
      --reference "\$PREFLIGHT/runtime-image-reference.json" --receipt "\$IMAGE_RECEIPT" \
      --executing-image "\$EXECUTING_IMAGE" >/dev/null
    ${params.api_python} - "${params.code_root}" "\$REGISTRY" "\$IMAGE_RECEIPT" "\$RUNTIME_IMAGE" "\$CHECKPOINT" "\$PROVENANCE_PATH" "\$WRAPPER" "\$EXECUTION_RECEIPT" native_opendde/runtime/global-artifacts.json "\$STARTED_AT" native_opendde/runtime/opendde-runtime-attestation.json <<'PY'
import json, sys
from pathlib import Path
code_root = Path(sys.argv[1]).resolve()
sys.path.insert(0, str(code_root / "platform" / "api"))
from services.conformational_mapping.opendde import (
    _atomic_json,
    build_colabfold_cuda_opendde_runtime_attestation,
)
att = build_colabfold_cuda_opendde_runtime_attestation(
    registry=json.loads(Path(sys.argv[2]).read_text(encoding="utf-8")),
    image_receipt_path=Path(sys.argv[3]),
    runtime_image=Path(sys.argv[4]),
    checkpoint=Path(sys.argv[5]),
    build_provenance=json.loads(Path(sys.argv[6]).read_text(encoding="utf-8")),
    wrapper=Path(sys.argv[7]),
    execution_receipt_path=Path(sys.argv[8]),
    command=["cf-af3", "--model=opendde_v2", "--weights-dir=/cf_weights"],
    global_artifacts=json.loads(Path(sys.argv[9]).read_text(encoding="utf-8")),
    started_at=sys.argv[10],
)
_atomic_json(Path(sys.argv[11]), att)
PY
    ${params.api_python} ${params.code_root}/scripts/finalize_opendde_conformational_mapping.py \
      --request "\$REQUEST" --snapshots "\$SNAPSHOTS" \
      --native-root native_opendde \
      --runtime native_opendde/runtime/opendde-runtime-attestation.json \
      --out canonical_opendde
    """
}

workflow CONFORMATIONAL_MAPPING_OPENDDE {
    take:
    request_tuples

    main:
    PrepareOpenDDEExecution(request_tuples)
    prepared_images = PrepareOpenDDEExecution.out.prepared.map { request_id, preflight ->
        def store = params.runtime_image_store ?: System.getenv('BMS_RUNTIME_IMAGE_STORE') ?: "${params.container_dir}/.image-store"
        tuple(request_id, preflight, resolveOpenDDESharedImage(preflight, store, params.api_python, params.code_root), preflight.toString())
    }
    CanonicalOpenDDEEnsemble(prepared_images)

    emit:
    canonical = CanonicalOpenDDEEnsemble.out.canonical
    native_manifest = CanonicalOpenDDEEnsemble.out.native_manifest
    ensemble_manifest = CanonicalOpenDDEEnsemble.out.ensemble_manifest
}
