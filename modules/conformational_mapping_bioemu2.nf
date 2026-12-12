nextflow.enable.dsl = 2

process PrepareBioEmu2Execution {
    tag "cm-bioemu2-preflight:${request_id}"
    stageInMode 'copy'

    input:
    tuple val(request_id), path(request_root)

    output:
    tuple val(request_id), path('bioemu2_preflight'), emit: prepared

    script:
    def image_store = params.runtime_image_store ?: System.getenv('BMS_RUNTIME_IMAGE_STORE') ?: "${params.container_dir}/.image-store"
    def msa_cache_arg = params.msa_cache_dir ? "--msa-cache-dir '${params.msa_cache_dir}'" : ''
    def cfRaw = (params.containsKey('use_colabfold_cuda_bioemu2') && params.use_colabfold_cuda_bioemu2 != null) ? params.use_colabfold_cuda_bioemu2 : params.use_colabfold_cuda
    def useCfBioemu2 = (cfRaw == true || cfRaw?.toString()?.trim()?.toLowerCase() in ['true', '1', 'yes', 'on'])
    if (!useCfBioemu2) {
        def image_path = params.bioemu2_container_path ?: (System.getenv('BMS_SELECTED_IMAGE_BIOEMU2_SIF') ?: "${params.container_dir}/bioemu2.sif")
        return """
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
    def cf_image_path = params.colabfold_cuda_container_path ?: (System.getenv('BMS_COLABFOLD_CUDA_CONTAINER_PATH') ?: (System.getenv('BMS_SELECTED_IMAGE_COLABFOLD_CUDA_SIF') ?: "${params.container_dir}/colabfold_cuda.sif"))
    def cf_weights = params.colabfold_cuda_weights ?: "${params.weights_root}/colabfold_cuda"
    return """
    #!/bin/bash
    set -euo pipefail
    REQUEST_ROOT="${request_root}"
    REQUEST="\$REQUEST_ROOT/cm_request_v1.json"
    SNAPSHOTS="\$REQUEST_ROOT/cm_complex_snapshots_v1.json"
    REGISTRY="\$REQUEST_ROOT/cm_runtime_registry_v1.json"
    test -f "\$REQUEST"
    test -f "\$SNAPSHOTS"

    ${params.api_python} - "\$REQUEST_ROOT" "${cf_weights}" "${params.code_root}" "${params.msa_cache_dir ?: ''}" bioemu2_preflight <<'PY'
import json, shutil, sys, types, yaml
from pathlib import Path

req_root = Path(sys.argv[1]).resolve()
cf_weights = Path(sys.argv[2]).resolve()
code_root = Path(sys.argv[3]).resolve()
msa_cache_arg = sys.argv[4].strip()
out_dir = Path(sys.argv[5]).resolve()

api_root = code_root / "platform" / "api"
sys.path.insert(0, str(api_root))
sys.path.insert(0, str(code_root / "scripts"))
if "services" not in sys.modules:
    pkg = types.ModuleType("services")
    pkg.__path__ = [str(api_root / "services")]
    sys.modules["services"] = pkg
if "services.conformational_mapping" not in sys.modules:
    cm_pkg = types.ModuleType("services.conformational_mapping")
    cm_pkg.__path__ = [str(api_root / "services" / "conformational_mapping")]
    sys.modules["services.conformational_mapping"] = cm_pkg

from services.conformational_mapping.bioemu2 import (
    COLABFOLD_CUDA_BIOEMU2_BLOB_RELPATH,
    _atomic_json,
    build_bioemu2_runtime_bundle,
    prepare_bioemu2_execution_snapshot,
    stage_bioemu2_msas,
    stage_bioemu2_x0_sources,
)
from services.conformational_mapping.bioemu2_contract import (
    bioemu2_protein_msa_enabled,
    normalize_cm_bioemu2_settings,
)
import prepare_bioemu2_conformational_mapping as prep_mod

request = json.loads((req_root / "cm_request_v1.json").read_text(encoding="utf-8"))
snapshots = json.loads((req_root / "cm_complex_snapshots_v1.json").read_text(encoding="utf-8"))
registry_path = req_root / "cm_runtime_registry_v1.json"
registry = json.loads(registry_path.read_text(encoding="utf-8")) if registry_path.is_file() else {}
if registry and str(registry.get("runtime_backend") or "pytorch").strip().lower() != "colabfold_cuda":
    raise SystemExit(
        f"refusing colabfold_cuda BioEmu2 execution against non-colabfold_cuda registry ({registry.get('runtime_backend')!r})"
    )
bio_settings = normalize_cm_bioemu2_settings(request.get("bioemu2"))

out_dir.mkdir(parents=True, exist_ok=True)
shutil.copytree(req_root, out_dir / "request")

bundle = build_bioemu2_runtime_bundle(request, snapshots)
for target_entry in bundle.get("targets", []):
    t_slug = str(target_entry.get("target_storage_slug") or target_entry.get("target_slug") or "target")
    t_dir = out_dir / "targets" / t_slug
    t_dir.mkdir(parents=True, exist_ok=True)
    (t_dir / "system.yaml").write_text(
        yaml.safe_dump(target_entry["system"], sort_keys=False),
        encoding="utf-8",
    )
msa_map = None
if bioemu2_protein_msa_enabled(request.get("feature_policy") or {}):
    payload, target_chains = prep_mod.build_bioemu2_generated_msa_payload(bundle)
    if payload:
        msa_map = prep_mod.resolve_bioemu2_generated_msa(
            generated_service="protenix:generated_msa",
            payload=payload,
            target_chains=target_chains,
        )

msa_plan = stage_bioemu2_msas(
    request,
    bundle,
    out_dir=out_dir,
    msa_map=msa_map,
    msa_cache_dir=Path(msa_cache_arg) if msa_cache_arg else None,
)
_atomic_json(out_dir / "msa_plan.json", msa_plan)

x0_summary = None
staged_x0 = stage_bioemu2_x0_sources(req_root, bio_settings, out_dir=out_dir)
if staged_x0 is not None:
    x0_doc, x0_summary = staged_x0
    _atomic_json(out_dir / "x0_plan.json", x0_doc)

expected_sha = registry.get("checkpoint_sha256") if registry.get("runtime_backend") == "colabfold_cuda" else None
prepare_bioemu2_execution_snapshot(
    weights_root=cf_weights,
    runner_script=code_root / "scripts" / "run_cf_bioemu2_adapter.py",
    runtime_root=out_dir / "execution-snapshot",
    receipt_path=out_dir / "cm_bioemu2_execution_snapshot_v1.json",
    checkpoint_relpath=str(registry.get("checkpoint_relative_path") or COLABFOLD_CUDA_BIOEMU2_BLOB_RELPATH),
    expected_checkpoint_sha256=expected_sha,
    msa_plan_summary={"manifest_path": "msa_plan.json", "staged_count": msa_plan.get("staged_count", 0)},
    x0_plan=x0_summary,
    runtime_backend="colabfold_cuda",
)
fin_src = code_root / "scripts" / "finalize_bioemu2_conformational_mapping.py"
if fin_src.is_file():
    fin_dst = out_dir / "execution-snapshot" / "bms-wrapper" / fin_src.name
    shutil.copyfile(fin_src, fin_dst)
    fin_dst.chmod(0o444)
PY

    if [ -f "\$REGISTRY" ] && [ -f "${cf_image_path}" ]; then
      ${params.api_python} ${params.code_root}/scripts/prepare_runtime_image_attestation.py \
        --image "${cf_image_path}" \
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
    def cfRaw = (params.containsKey('use_colabfold_cuda_bioemu2') && params.use_colabfold_cuda_bioemu2 != null) ? params.use_colabfold_cuda_bioemu2 : params.use_colabfold_cuda
    def useCfBioemu2 = (cfRaw == true || cfRaw?.toString()?.trim()?.toLowerCase() in ['true', '1', 'yes', 'on'])
    if (!useCfBioemu2) {
        return """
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
    export BIOEMU2_EMBEDS_CACHE="\$PWD/.bioemu2_cache/embeds"
    export BIOEMU2_CCD_CACHE="\$PWD/.bioemu2_cache/ccd"
    export BIOEMU2_TEMPLATE_CACHE="\$PWD/.bioemu2_cache/templates"
    export MPLCONFIGDIR="\$PWD/.bioemu2_cache/matplotlib"
    _bms_jit_py=\$(command -v python3 || command -v python || true)
    if [ -n "\${_bms_jit_py}" ] && [ -f "${params.code_root}/scripts/lib/jit_cache.py" ]; then
        _bms_jit_exports=\$("\${_bms_jit_py}" "${params.code_root}/scripts/lib/jit_cache.py" --private-root "\$PWD/.bioemu2_cache" --keys TRITON_CACHE_DIR,TORCH_EXTENSIONS_DIR,TORCHINDUCTOR_CACHE_DIR --ignore-existing-values /tmp/bioemu2-triton --shell-exports || true)
        if [ -n "\${_bms_jit_exports}" ]; then eval "\${_bms_jit_exports}"; fi
    fi
    if [ "\${TRITON_CACHE_DIR:-}" = "/tmp/bioemu2-triton" ] || [ -z "\${TRITON_CACHE_DIR:-}" ]; then export TRITON_CACHE_DIR="\$PWD/.bioemu2_cache/triton"; fi
    export TORCH_EXTENSIONS_DIR="\${TORCH_EXTENSIONS_DIR:-\$PWD/.bioemu2_cache/torch_extensions}"
    export TORCHINDUCTOR_CACHE_DIR="\${TORCHINDUCTOR_CACHE_DIR:-\$PWD/.bioemu2_cache/inductor}"
    mkdir -p "\$XDG_CACHE_HOME" "\$TRITON_CACHE_DIR" "\$TORCH_EXTENSIONS_DIR" "\$TORCHINDUCTOR_CACHE_DIR" "\$BIOEMU2_EMBEDS_CACHE" "\$BIOEMU2_CCD_CACHE" "\$BIOEMU2_TEMPLATE_CACHE" "\$MPLCONFIGDIR" native_bioemu2/runtime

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
    return """
    #!/bin/bash
    set -euo pipefail
    PREFLIGHT="${preflight}"
    REQUEST="\$PREFLIGHT/request/cm_request_v1.json"
    SNAPSHOTS="\$PREFLIGHT/request/cm_complex_snapshots_v1.json"
    EXEC_RECEIPT="\$PREFLIGHT/cm_bioemu2_execution_snapshot_v1.json"
    WRAPPER="\$PREFLIGHT/execution-snapshot/bms-wrapper/run_cf_bioemu2_adapter.py"
    test -f "\$REQUEST"
    test -f "\$SNAPSHOTS"
    test -f "\$EXEC_RECEIPT"
    test -f "\$WRAPPER"
    test -d /cf_weights/af3am-bioemu2

    export HF_HUB_OFFLINE=1
    export TRANSFORMERS_OFFLINE=1
    export PYTHONNOUSERSITE=1
    export PIP_NO_USER=1
    export BMS_CODE_ROOT="${params.code_root}"
    export XDG_CACHE_HOME="\$PWD/.bioemu2_cache/xdg"
    mkdir -p "\$XDG_CACHE_HOME" native_bioemu2/runtime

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
      --cf-weights-root /cf_weights \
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
