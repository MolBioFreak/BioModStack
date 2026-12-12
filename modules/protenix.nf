/*
 * ═══════════════════════════════════════════════════════════════════════════════
 * PROTENIX — Structure Prediction Module
 * ═══════════════════════════════════════════════════════════════════════════════
 *
 * ByteDance's open-source structure predictor (AF3-level accuracy).
 * Supports protein, DNA, RNA, ligand, and ion complexes.
 *
 * External: https://github.com/bytedance/Protenix
 * Paper:    https://www.biorxiv.org/content/10.1101/2025.01.08.631790
 *
 * Input format: JSON (proteinChain/dnaSequence/rnaSequence/ligand/ion entities)
 * Output: mmCIF structures + confidence.json (13+ metrics)
 */

// ─────────────────────────────────────────────────────────────────────────────
// PROTENIX PREDICT — Single-chain protein structure prediction
// ─────────────────────────────────────────────────────────────────────────────

def useColabfoldCudaForProtenix(config) {
    def raw = config.containsKey('use_colabfold_cuda_protenix') && config.use_colabfold_cuda_protenix != null
        ? config.use_colabfold_cuda_protenix
        : (config.containsKey('use_colabfold_cuda') ? config.use_colabfold_cuda : false)
    if (!(raw == true || raw.toString().trim().equalsIgnoreCase('true'))) return false
    def useTemplate = (config.protenix_use_template == true || config.protenix_use_template == 'true')
    def anchorTarget = (config.protenix_anchor_target == true || config.protenix_anchor_target == 'true')
    def msaBackend = (config.protenix_msa_backend ?: 'auto').toString().trim().toLowerCase()
    return !useTemplate && !anchorTarget && msaBackend != 'esm'
}

process ProtenixPredict {
    label 'Protenix'
    label 'gpu'
    publishDir "${params.out_dir}/run/protenix", mode: 'copy', pattern: "*.log"
    publishDir "${params.out_dir}/run/protenix/producer", mode: 'copy', pattern: "producer_publication/**/*.json", saveAs: { filename -> filename.substring('producer_publication/'.length()) }
    publishDir "${params.out_dir}/msa", mode: 'copy', pattern: "msa_prepared/msa_report.json", saveAs: { ignoredFilename -> "protenix_msa_report.json" }
    publishDir "${params.out_dir}/pdb_files/predictions", mode: 'copy', pattern: "structure_publication/**", saveAs: { filename -> filename.substring('structure_publication/'.length()) }

    input:
    tuple val(producer_meta), val(sequence), val(sequence_name), path(prepared_msa)

    output:
    tuple val(producer_meta), path("producer_candidates.json"), path("predictions/**/*.cif"), emit: typed_cifs
    path "producer_publication/**/*.json", emit: producer_publication
    path "structure_publication/**/*.{cif,pdb,json}", emit: publication_files
    path "predictions/**/*confidence*.json", emit: confidence, optional: true
    path "predictions/**/*full_data*.json", emit: full_confidence, optional: true
    path "msa_prepared/msa_report.json", emit: msa_report, optional: true
    path "*.log", emit: logs, optional: true

    script:
    def model_name = params.protenix_model_weights ?: 'protenix-v2'
    def seeds = params.protenix_seeds != null ? params.protenix_seeds : '42'
    def n_sample = params.protenix_n_sample ?: 5
    def n_step = params.protenix_n_step ?: 200
    def n_cycle = params.protenix_n_cycle ?: 10
    def use_template = (params.protenix_use_template == true || params.protenix_use_template == 'true')
    def enable_cache = (params.protenix_enable_cache == true || params.protenix_enable_cache == 'true' || params.protenix_enable_cache == null)
    def enable_fusion = (params.protenix_enable_fusion == true || params.protenix_enable_fusion == 'true' || params.protenix_enable_fusion == null)
    def msa_backend = params.protenix_msa_backend ?: 'auto'
    def msa_cache_only_flag = (params.msa_cache_only == true || params.msa_cache_only == 'true') ? '--cache-only' : ''

    // V2 is an invariant even when MSA is disabled; do not silently downgrade.
    def producerMetadataBase64 = groovy.json.JsonOutput.toJson(producer_meta).getBytes('UTF-8').encodeBase64().toString()
    def use_msa = (params.protenix_use_msa == true || params.protenix_use_msa == 'true' || params.protenix_use_msa == null)
    if (model_name != 'protenix-v2') {
        throw new IllegalArgumentException("Protenix is pinned to V2 weights; received ${model_name}")
    }
    def effective_model = 'protenix-v2'
    def use_cf_cuda = useColabfoldCudaForProtenix(params)
    def protenix_gpu_count = ((params.get('protenix_gpu_count', 1) ?: 1) as Integer)
    def cf_pub_flags = use_cf_cuda ? '--producer-dialect colabfold_cuda_af3_v1 --producer-runtime-commit b3b5187eb624132aa8ab1593cad1dd4793c9d7d9 --runtime-backend colabfold_cuda --fp8-enabled true' : ''

    """
    #!/bin/bash
    set -euo pipefail

    # Read checkpoints/common data from the installed model-weights store.
    # nextflow.config binds params.protenix_weights into this container at /protenix_weights.
    export PROTENIX_ROOT_DIR="/protenix_weights"
    # Installed weights/common data are immutable; generated caches are task-owned.
    export XDG_CACHE_HOME="\$PWD/.protenix_cache"
    export MPLCONFIGDIR="\$XDG_CACHE_HOME/matplotlib"
    export PYTHONNOUSERSITE=1
    export PIP_NO_USER=1
    export PATH="/root/miniconda3/bin:\$PATH"
    _bms_jit_py=\$(command -v python3 || command -v python || true)
    if [ -n "\${_bms_jit_py}" ] && [ -f "${params.code_root}/scripts/lib/jit_cache.py" ]; then
        _bms_jit_exports=\$("\${_bms_jit_py}" "${params.code_root}/scripts/lib/jit_cache.py" --private-root "\$XDG_CACHE_HOME" --keys TORCH_EXTENSIONS_DIR,TRITON_CACHE_DIR,TORCHINDUCTOR_CACHE_DIR --ignore-existing-values /tmp/triton --shell-exports || true)
        if [ -n "\${_bms_jit_exports}" ]; then eval "\${_bms_jit_exports}"; fi
    fi
    if [ "\${TRITON_CACHE_DIR:-}" = "/tmp/triton" ] || [ -z "\${TRITON_CACHE_DIR:-}" ]; then export TRITON_CACHE_DIR="\$XDG_CACHE_HOME/triton"; fi
    export TORCH_EXTENSIONS_DIR="\${TORCH_EXTENSIONS_DIR:-\$XDG_CACHE_HOME/torch_extensions}"
    export TORCHINDUCTOR_CACHE_DIR="\${TORCHINDUCTOR_CACHE_DIR:-\$XDG_CACHE_HOME/inductor}"
    mkdir -p "\$XDG_CACHE_HOME" "\$TRITON_CACHE_DIR" "\$TORCH_EXTENSIONS_DIR" "\$TORCHINDUCTOR_CACHE_DIR" "\$MPLCONFIGDIR"

    # Validate the container has Python available for the repo-local wrapper.
    if ! command -v python3 &> /dev/null; then
        echo "[PROTENIX] ERROR: python3 not found in container image"
        exit 127
    fi

    if [ "${use_template}" = "true" ]; then
        template_dir="\$PROTENIX_ROOT_DIR/mmcif"
        template_file=""
        if [ -d "\$template_dir" ]; then
            template_file="\$(find "\$template_dir" -type f \\( -name '*.cif' -o -name '*.mmcif' -o -name '*.cif.gz' -o -name '*.mmcif.gz' \\) | head -n 1 || true)"
        fi
        if [ -z "\$template_file" ]; then
            echo "[PROTENIX] ERROR: Template mode requested but no mmCIF template database was found at \$template_dir" | tee -a protenix_predict.log
            echo "[PROTENIX] Set protenix_use_template=false or populate \$template_dir with template CIF files." | tee -a protenix_predict.log
            exit 89
        fi
        echo "[PROTENIX] Template database detected: \$template_file"
    fi

    echo "[PROTENIX] Requested model: ${model_name} | Effective model: ${effective_model}"
    echo "[PROTENIX] Seeds: ${seeds} | Samples: ${n_sample} | Steps: ${n_step} | Cycles: ${n_cycle}"
    echo "[PROTENIX] MSA: ${use_msa} | Template: ${use_template} | Cache: ${enable_cache} | Fusion: ${enable_fusion}"

    # ═══════════════════════════════════════════════════════════════════════
    # Generate Protenix input JSON
    # Uses proteinChain entity format.
    # ═══════════════════════════════════════════════════════════════════════
    python3 - << 'PY'
import json
import sys
from pathlib import Path
sys.path.insert(0, "${params.code_root}/scripts")
from prepare_protenix_msa import build_native_protenix_input
payload = build_native_protenix_input(
    seeds=[${seeds}], sequences=[("${sequence_name}", "${sequence}")])
Path("input.json").write_text(json.dumps(payload, indent=2), encoding="utf-8")
PY

    PROTENIX_INPUT_JSON="input.json"
    # The wrapper prepares per-chain template-search inputs and preserves
    # explicit native hit files; the mmCIF database is configured by PROTENIX_ROOT_DIR.
    if [ "${use_msa}" = "true" ]; then
        PROTENIX_MSA_CACHE_DIR="${params.msa_cache_dir}"
        if [ -z "\$PROTENIX_MSA_CACHE_DIR" ] || ! mkdir -p "\$PROTENIX_MSA_CACHE_DIR/.locks" 2>/dev/null; then
            PROTENIX_MSA_CACHE_DIR="\$PWD/msa_prepared/cache"
            mkdir -p "\$PROTENIX_MSA_CACHE_DIR"
            echo "[PROTENIX] Shared MSA cache unavailable; using task-local cache at \$PROTENIX_MSA_CACHE_DIR"
        else
            echo "[PROTENIX] Using shared MSA cache at \$PROTENIX_MSA_CACHE_DIR"
        fi
        python3 ${params.code_root}/scripts/prepare_protenix_msa.py \\
            ${prepared_msa ? '--prepared-inputs "' + prepared_msa + '" --prepared-sha256 "' + params.protenix_prepared_msa_sha256 + '"' : ''} \\
            --input_json "\$PROTENIX_INPUT_JSON" \\
            --output_json prepared_input.json \\
            --out_dir msa_prepared \\
            --report_json msa_prepared/msa_report.json \\
            --backend "${msa_backend}" \\
            --colabfold-api-host "${params.colabfold_api_host ?: 'https://api.colabfold.com'}" \\
            --cache-dir "\$PROTENIX_MSA_CACHE_DIR" \\
            ${msa_cache_only_flag} \\
            2>&1 | tee protenix_msa_prep.log
        PROTENIX_INPUT_JSON="prepared_input.json"
    fi

    # ═══════════════════════════════════════════════════════════════════════
    # Run structure prediction
    # ═══════════════════════════════════════════════════════════════════════
    if [ "${use_cf_cuda}" = "true" ]; then
        echo "[PROTENIX] Running structure prediction via colabfold-cuda (cf-af3, gpus=${protenix_gpu_count})..."
        python3 ${params.code_root}/scripts/run_cf_protenix_adapter.py \\
            --input "\$PROTENIX_INPUT_JSON" \\
            --out-dir predictions/ \\
            --work-dir "\$PWD/.cf_protenix_work" \\
            --cf-weights-dir /cf_weights \\
            --ccd /protenix_weights/common/components.cif \\
            --model-name ${effective_model} \\
            --seeds "${seeds}" \\
            --sample ${n_sample} \\
            --step ${n_step} \\
            --cycle ${n_cycle} \\
            --use-msa ${use_msa} \\
            --gpus ${protenix_gpu_count} \\
            2>&1 | tee protenix_predict.log
    else
        echo "[PROTENIX] Running structure prediction..."
        python3 ${params.code_root}/scripts/run_protenix_inference.py \\
            --input "\$PROTENIX_INPUT_JSON" \\
            --out_dir predictions/ \\
            --model_name ${effective_model} \\
            --seeds "${seeds}" \\
            --sample ${n_sample} \\
            --step ${n_step} \\
            --cycle ${n_cycle} \\
            --use_msa ${use_msa} \\
            --use_template ${use_template} \\
            --enable_cache ${enable_cache} \\
            --enable_fusion ${enable_fusion} \\
            2>&1 | tee protenix_predict.log

    fi

    first_cif="\$(find predictions/ -type f -name '*.cif' | head -n 1 || true)"
    if [ -z "\$first_cif" ]; then
        echo "[PROTENIX] ERROR: Protenix returned without producing any CIF output" | tee -a protenix_predict.log
        if [ -d predictions/ERR ]; then
            echo "[PROTENIX] Error reports under predictions/ERR:" | tee -a protenix_predict.log
            find predictions/ERR -type f | head -20 | tee -a protenix_predict.log || true
            first_err="\$(find predictions/ERR -type f | head -n 1 || true)"
            if [ -n "\$first_err" ]; then
                echo "[PROTENIX] First error report (\$first_err):" | tee -a protenix_predict.log
                sed -n '1,80p' "\$first_err" | tee -a protenix_predict.log || true
            fi
        fi
        exit 86
    fi

    python3 "${params.code_root}/scripts/lib/cf_af3_common.py" \\
        --inspect-roles predictions/ \\
        --dialect "${use_cf_cuda ? 'colabfold_cuda_af3_v1' : 'pytorch_af3'}" \\
        --require-coordinates \\
        --label PROTENIX \\
        2>&1 | tee -a protenix_predict.log

    echo "[PROTENIX] Prediction complete. Listing outputs:"
    python3 '${params.code_root}/scripts/write_structure_producer_manifest.py' \\
      --predictions-root predictions \\
      --producer-method protenix \\
      --sequence-metadata-base64 '${producerMetadataBase64}' \\
      --format mmcif \\
      --publication-dir producer_publication \\
      --published-structure-root pdb_files/predictions \\
      ${cf_pub_flags} \\
      --output producer_candidates.json
    find predictions/ -type f \\( -name "*.cif" -o -name "*confidence*.json" \\) | head -20 || true
    """
}


// ─────────────────────────────────────────────────────────────────────────────
// PREP PROTENIX COMPLEX — Convert BMS complex JSON → Protenix-format JSON
// ─────────────────────────────────────────────────────────────────────────────
// BMS format:  {"components": [{"type": "protein", "id": "A", "sequence": "..."}]}
// Protenix:    [{"name": "...", "modelSeeds": [42], "sequences": [{"proteinChain": {"sequence": "...", "count": 1}}]}]

process PrepProtenixComplex {
    label 'CPU'

    input:
    tuple val(name), path(complex_json), path(msa_file), path(prepared_msa)

    output:
    tuple val(name), path("protenix_input.json"), path(prepared_msa), emit: protenix_json

    script:
    def seeds = params.protenix_seeds != null ? params.protenix_seeds : '42'
    """
    #!${params.api_python}
    import json, sys
    from pathlib import Path

    input_path = Path("${complex_json}")

    sys.path.insert(0, "${params.code_root}/scripts")
    from prepare_protenix_msa import load_native_protenix_input
    protenix_input = load_native_protenix_input({
        "complex_json_path": str(input_path), "protenix_seeds": "${seeds}"
    })

    with open("protenix_input.json", "w") as f:
        json.dump(protenix_input, f, indent=2)

    print(f"[PrepProtenixComplex] Prepared {len(protenix_input)} Protenix tasks from {input_path}")
    """
}


// ─────────────────────────────────────────────────────────────────────────────
// PROTENIX FROM COMPLEX — Multi-chain complex prediction
// ─────────────────────────────────────────────────────────────────────────────
// Handles: protein + DNA + RNA + ligand + ion complexes
// Input: Pre-built Protenix-format JSON (from build_nextflow_command or UI)

// Match the native geometry finalizer's applicability; only its PDB carries
// conditioned/frozen coordinates. Keep the original CIF as a raw artifact.
def protenixComplexFinalizesGeometry(config) {
    def anchored = config.protenix_anchor_target == true || config.protenix_anchor_target == 'true'
    def mode = config.protenix_target_geometry_mode ?: (anchored ? 'conditioned' : 'flexible')
    return mode != 'flexible' && config.fixed_target_source_path &&
        config.fixed_target_source_chains && config.target_chains
}

process ProtenixFromComplex {
    label 'Protenix'
    label 'gpu'
    errorStrategy { params.containsKey('plr_validator_suite_active') && params.plr_validator_suite_active == true ? 'ignore' : 'terminate' }
    publishDir "${params.out_dir}/run/protenix_complex", mode: 'copy', pattern: "*.log"
    publishDir "${params.out_dir}/run/protenix/producer", mode: 'copy', pattern: "producer_publication/**/*.json", saveAs: { filename -> filename.substring('producer_publication/'.length()) }
    publishDir "${params.out_dir}/${params.containsKey('plr_validator_suite_active') && params.plr_validator_suite_active == true ? 'validation/protenix_v2/' + input_sample.candidate_id : 'msa'}", mode: 'copy', pattern: "msa_prepared/msa_report.json", saveAs: { ignoredFilename -> params.containsKey('plr_validator_suite_active') && params.plr_validator_suite_active == true ? 'msa_report.json' : 'protenix_complex_msa_report.json' }
    publishDir "${params.out_dir}/${params.containsKey('plr_validator_suite_active') && params.plr_validator_suite_active == true ? 'validation/protenix_v2/' + input_sample.candidate_id : 'pdb_files/predictions'}", mode: 'copy', pattern: "structure_publication/**", saveAs: { filename -> filename.substring('structure_publication/'.length()) }
    // Use the module's lexical helper, not the process-directive delegate.
    publishDir "${params.out_dir}/run/protenix_complex/raw", mode: 'copy', pattern: "predictions/**/*.cif", enabled: this.protenixComplexFinalizesGeometry(params)

    input:
    tuple val(input_sample), path(complex_json), path(prepared_msa)

    output:
    tuple val(input_sample), path("producer_candidates.json"), path("predictions/**/*.${protenixComplexFinalizesGeometry(params) ? 'pdb' : 'cif'}"), emit: canonical_structures
    path "producer_publication/**/*.json", emit: producer_publication
    path "structure_publication/**/*.{cif,pdb,json}", emit: publication_files
    path "predictions/**/*.cif", emit: raw_structures
    path "predictions/**/*confidence*.json", emit: confidence, optional: true
    path "predictions/**/*full_data*.json", emit: full_confidence, optional: true
    path "msa_prepared/msa_report.json", emit: msa_report, optional: true
    path "*.log", emit: logs, optional: true

    script:
    def model_name = params.protenix_model_weights ?: 'protenix-v2'
    def seeds = params.protenix_seeds != null ? params.protenix_seeds : '42'
    def n_sample = params.protenix_n_sample ?: 5
    def n_step = params.protenix_n_step ?: 200
    def n_cycle = params.protenix_n_cycle ?: 10
    def requested_template = (params.protenix_use_template == true || params.protenix_use_template == 'true')
    def anchor_target = (params.protenix_anchor_target == true || params.protenix_anchor_target == 'true')
    def geometryMode = params.protenix_target_geometry_mode ?: (anchor_target ? 'conditioned' : 'flexible')
    def use_template = requested_template || anchor_target
    def enable_cache = (params.protenix_enable_cache == true || params.protenix_enable_cache == 'true' || params.protenix_enable_cache == null)
    def enable_fusion = (params.protenix_enable_fusion == true || params.protenix_enable_fusion == 'true' || params.protenix_enable_fusion == null)
    def msa_backend = params.protenix_msa_backend ?: 'auto'
    def msa_cache_only_flag = (params.msa_cache_only == true || params.msa_cache_only == 'true') ? '--cache-only' : ''
    def binderChainCsv = params.binder_chains ?: ''
    def epitopeResiduesCsv = params.epitope_residues ?: params.hotspot_residues ?: ''
    def producerSampleBase64 = input_sample.toString().getBytes('UTF-8').encodeBase64().toString()

    def use_msa = (params.protenix_use_msa == true || params.protenix_use_msa == 'true' || params.protenix_use_msa == null)
    if (model_name != 'protenix-v2') {
        throw new IllegalArgumentException("Protenix is pinned to V2 weights; received ${model_name}")
    }
    def hasExplicitEpitope = !epitopeResiduesCsv.toString().trim().isEmpty()
    def fixedTargetSourcePath = params.fixed_target_source_path ?: ''
    def resolvedFixedTargetSourcePath = fixedTargetSourcePath
    if (fixedTargetSourcePath && !fixedTargetSourcePath.startsWith('/')) {
        resolvedFixedTargetSourcePath = "${params.code_root}/${fixedTargetSourcePath}".replaceAll('/+', '/')
    }
    def constraintTargetSourcePath = fixedTargetSourcePath ?: (hasExplicitEpitope ? (params.target_pdb ?: '') : '')
    def resolvedConstraintTargetSourcePath = constraintTargetSourcePath
    if (constraintTargetSourcePath && !constraintTargetSourcePath.startsWith('/')) {
        resolvedConstraintTargetSourcePath = "${params.code_root}/${constraintTargetSourcePath}".replaceAll('/+', '/')
    }
    def constraintSourceTargetChains = params.fixed_target_source_chains ?: (hasExplicitEpitope ? (params.antigen_chains ?: params.target_chains ?: '') : '')
    def constraintTargetModelNumber = params.fixed_target_model_number != null ? params.fixed_target_model_number : (hasExplicitEpitope ? params.target_model_number : null)
    def effective_model = 'protenix-v2'
    def use_cf_cuda = useColabfoldCudaForProtenix(params)
    def protenix_gpu_count = ((params.get('protenix_gpu_count', 1) ?: 1) as Integer)
    def cf_pub_flags = use_cf_cuda ? '--producer-dialect colabfold_cuda_af3_v1 --producer-runtime-commit b3b5187eb624132aa8ab1593cad1dd4793c9d7d9 --runtime-backend colabfold_cuda --fp8-enabled true' : ''

    """
    #!/bin/bash
    set -euo pipefail

    SHARED_PROTENIX_ROOT="/protenix_weights"
    if [ "${requested_template}" = "true" ] && [ "${anchor_target}" = "true" ]; then
        export BMS_PROTENIX_GENERIC_MMCIF_DIR="\$SHARED_PROTENIX_ROOT/mmcif"
    fi
    if [ "${anchor_target}" = "true" ]; then
        if [ -z "${params.fixed_target_source_path ?: ''}" ] || [ -z "${params.fixed_target_source_chains ?: ''}" ]; then
            echo "[PROTENIX-COMPLEX] ERROR: protenix_anchor_target requires fixed_target_source_path and fixed_target_source_chains" | tee -a protenix_complex.log
            exit 84
        fi
        export PROTENIX_ROOT_DIR="\$PWD/.protenix_anchor_root"
        mkdir -p "\$PROTENIX_ROOT_DIR"
        if [ -d "\$SHARED_PROTENIX_ROOT/checkpoint" ] && [ ! -e "\$PROTENIX_ROOT_DIR/checkpoint" ]; then
            ln -s "\$SHARED_PROTENIX_ROOT/checkpoint" "\$PROTENIX_ROOT_DIR/checkpoint"
        fi
        if [ -d "\$SHARED_PROTENIX_ROOT/common" ] && [ ! -e "\$PROTENIX_ROOT_DIR/common" ]; then
            ln -s "\$SHARED_PROTENIX_ROOT/common" "\$PROTENIX_ROOT_DIR/common"
        fi
        if [ -d "\$SHARED_PROTENIX_ROOT/search_database" ] && [ ! -e "\$PROTENIX_ROOT_DIR/search_database" ]; then
            ln -s "\$SHARED_PROTENIX_ROOT/search_database" "\$PROTENIX_ROOT_DIR/search_database"
        fi
    else
        export PROTENIX_ROOT_DIR="\$SHARED_PROTENIX_ROOT"
    fi
    # Installed weights/common data are immutable; generated caches are task-owned.
    export XDG_CACHE_HOME="\$PWD/.protenix_cache"
    export MPLCONFIGDIR="\$XDG_CACHE_HOME/matplotlib"
    export PYTHONNOUSERSITE=1
    export PIP_NO_USER=1
    export PATH="/root/miniconda3/bin:\$PATH"
    _bms_jit_py=\$(command -v python3 || command -v python || true)
    if [ -n "\${_bms_jit_py}" ] && [ -f "${params.code_root}/scripts/lib/jit_cache.py" ]; then
        _bms_jit_exports=\$("\${_bms_jit_py}" "${params.code_root}/scripts/lib/jit_cache.py" --private-root "\$XDG_CACHE_HOME" --keys TORCH_EXTENSIONS_DIR,TRITON_CACHE_DIR,TORCHINDUCTOR_CACHE_DIR --ignore-existing-values /tmp/triton --shell-exports || true)
        if [ -n "\${_bms_jit_exports}" ]; then eval "\${_bms_jit_exports}"; fi
    fi
    if [ "\${TRITON_CACHE_DIR:-}" = "/tmp/triton" ] || [ -z "\${TRITON_CACHE_DIR:-}" ]; then export TRITON_CACHE_DIR="\$XDG_CACHE_HOME/triton"; fi
    export TORCH_EXTENSIONS_DIR="\${TORCH_EXTENSIONS_DIR:-\$XDG_CACHE_HOME/torch_extensions}"
    export TORCHINDUCTOR_CACHE_DIR="\${TORCHINDUCTOR_CACHE_DIR:-\$XDG_CACHE_HOME/inductor}"
    mkdir -p "\$XDG_CACHE_HOME" "\$TRITON_CACHE_DIR" "\$TORCH_EXTENSIONS_DIR" "\$TORCHINDUCTOR_CACHE_DIR" "\$MPLCONFIGDIR"
    RESOLVED_FIXED_TARGET_SOURCE_PATH="${resolvedFixedTargetSourcePath}"

    # Validate container runtime is self-contained (no runtime installs or patching).
    if ! command -v python3 &> /dev/null; then
        echo "[PROTENIX-COMPLEX] ERROR: python3 not found in container image"
        exit 127
    fi

    if [ "${anchor_target}" = "true" ]; then
        if [ -z "\$RESOLVED_FIXED_TARGET_SOURCE_PATH" ] || [ ! -f "\$RESOLVED_FIXED_TARGET_SOURCE_PATH" ]; then
            echo "[PROTENIX-COMPLEX] ERROR: Fixed-target source PDB not found: \$RESOLVED_FIXED_TARGET_SOURCE_PATH" | tee -a protenix_complex.log
            exit 84
        fi
        python3 ${params.code_root}/scripts/extract_target_templates.py \\
            --pdb_files "\$RESOLVED_FIXED_TARGET_SOURCE_PATH" \\
            --target_chains "${params.fixed_target_source_chains}" \\
            --out_dir "\$PROTENIX_ROOT_DIR/mmcif" \\
            --native-template-ids \\
            --manifest target_template_manifest.json \\
            ${params.fixed_target_model_number ? '--model_number ' + params.fixed_target_model_number : ''}
        echo "[PROTENIX-COMPLEX] Fixed-target mode enabled: staged target templates from \$RESOLVED_FIXED_TARGET_SOURCE_PATH" | tee -a protenix_complex.log
    fi

    if [ "${use_template}" = "true" ]; then
        template_dir="\$PROTENIX_ROOT_DIR/mmcif"
        template_file=""
        if [ -d "\$template_dir" ]; then
            template_file="\$(find "\$template_dir" -type f \\( -name '*.cif' -o -name '*.mmcif' -o -name '*.cif.gz' -o -name '*.mmcif.gz' \\) | head -n 1 || true)"
        fi
        if [ -z "\$template_file" ]; then
            echo "[PROTENIX-COMPLEX] ERROR: Template mode requested but no mmCIF template database was found at \$template_dir" | tee -a protenix_complex.log
            echo "[PROTENIX-COMPLEX] Set protenix_use_template=false or populate \$template_dir with template CIF files." | tee -a protenix_complex.log
            exit 89
        fi
        echo "[PROTENIX-COMPLEX] Template database detected: \$template_file"
    fi
    if [ "${requested_template}" = "true" ] && [ "${anchor_target}" != "true" ]; then
        echo "[PROTENIX-COMPLEX] Generic template DB conditioning enabled for this run; no explicit target anchoring is applied." | tee -a protenix_complex.log
    fi

    echo "[PROTENIX-COMPLEX] Requested model: ${model_name} | Effective model: ${effective_model}"
    echo "[PROTENIX-COMPLEX] Seeds: ${seeds} | Samples: ${n_sample} | Steps: ${n_step} | Cycles: ${n_cycle}"
    echo "[PROTENIX-COMPLEX] MSA: ${use_msa} | Template: ${use_template} | Cache: ${enable_cache} | Fusion: ${enable_fusion}"
    echo "[PROTENIX-COMPLEX] Input JSON: ${complex_json}"
    cat ${complex_json}

    PROTENIX_INPUT_JSON="${complex_json}"
    # The wrapper prepares per-chain template-search inputs and preserves
    # explicit native hit files; the mmCIF database is configured by PROTENIX_ROOT_DIR.
    RESOLVED_CONSTRAINT_TARGET_SOURCE_PATH="${resolvedConstraintTargetSourcePath}"
    if [ "${use_cf_cuda}" != "true" ]; then
        python3 ${params.code_root}/scripts/prepare_protenix_constraints.py \\
            --input_json "\$PROTENIX_INPUT_JSON" \\
            --output_json protenix_input_conditioned.json \\
            --binder_chains "${binderChainCsv}" \\
            --predicted_target_chains "${params.target_chains ?: ''}" \\
            --epitope_residues "${epitopeResiduesCsv}" \\
            --target_pdb "\$RESOLVED_CONSTRAINT_TARGET_SOURCE_PATH" \\
            --source_target_chains "${constraintSourceTargetChains}" \\
            ${hasExplicitEpitope ? '' : '--auto-pocket-if-missing'} \\
            --auto-pocket-max-residues ${params.protenix_auto_pocket_residue_count ?: 24} \\
            --pocket-max-distance ${params.protenix_pocket_max_distance ?: 8.0} \\
            ${constraintTargetModelNumber != null ? '--target_model_number ' + constraintTargetModelNumber : ''} \\
            2>&1 | tee -a protenix_msa_prep.log
        PROTENIX_INPUT_JSON="protenix_input_conditioned.json"
    fi
    if [ "${use_msa}" = "true" ]; then
        PROTENIX_MSA_CACHE_DIR="${params.msa_cache_dir}"
        if [ -z "\$PROTENIX_MSA_CACHE_DIR" ] || ! mkdir -p "\$PROTENIX_MSA_CACHE_DIR/.locks" 2>/dev/null; then
            PROTENIX_MSA_CACHE_DIR="\$PWD/msa_prepared/cache"
            mkdir -p "\$PROTENIX_MSA_CACHE_DIR"
            echo "[PROTENIX-COMPLEX] Shared MSA cache unavailable; using task-local cache at \$PROTENIX_MSA_CACHE_DIR"
        else
            echo "[PROTENIX-COMPLEX] Using shared MSA cache at \$PROTENIX_MSA_CACHE_DIR"
        fi
        python3 ${params.code_root}/scripts/prepare_protenix_msa.py \\
            ${!prepared_msa && (params.plr_validator_suite_active == true || params.plr_validator_suite_active == 'true') ? '--generated-service protenix:generated_msa' : ''} \\
            ${prepared_msa ? '--prepared-inputs "' + prepared_msa + '" --prepared-sha256 "' + params.protenix_prepared_msa_sha256 + '"' : ''} \\
            --input_json "\$PROTENIX_INPUT_JSON" \\
            --output_json prepared_input.json \\
            --out_dir msa_prepared \\
            --report_json msa_prepared/msa_report.json \\
            --backend "${msa_backend}" \\
            --binder-chain-ids "${binderChainCsv}" \\
            --binder-max-unpaired-msa-rows ${params.protenix_binder_max_unpaired_msa_rows ?: 256} \\
            --binder-min-residue-coverage ${params.protenix_binder_min_residue_coverage ?: 0.5} \\
            --colabfold-api-host "${params.colabfold_api_host ?: 'https://api.colabfold.com'}" \\
            --cache-dir "\$PROTENIX_MSA_CACHE_DIR" \\
            ${msa_cache_only_flag} \\
            2>&1 | tee protenix_msa_prep.log
        PROTENIX_INPUT_JSON="prepared_input.json"
    fi
    ALLOW_EXACT_DUPLICATE_TEMPLATE_PDB_IDS=""
    if [ "${anchor_target}" = "true" ]; then
        python3 ${params.code_root}/scripts/prepare_protenix_exact_templates.py \\
            --input_json "\$PROTENIX_INPUT_JSON" \\
            --output_json prepared_input_exact_templates.json \\
            ${requested_template ? '--generic-templates' : ''} \\
            --manifest target_template_manifest.json \\
            --target_chains "${params.target_chains ?: ''}" \\
            --out_dir exact_target_templates \\
            2>&1 | tee -a protenix_msa_prep.log
        PROTENIX_INPUT_JSON="prepared_input_exact_templates.json"
        ALLOW_EXACT_DUPLICATE_TEMPLATE_PDB_IDS="\$(python3 -c 'import json; print(",".join(dict.fromkeys(r["template_id"] for r in json.load(open("target_template_manifest.json")).values())))')"
    fi

    # Run structure prediction
    if [ "${use_cf_cuda}" = "true" ]; then
        echo "[PROTENIX-COMPLEX] Running structure prediction via colabfold-cuda (cf-af3, gpus=${protenix_gpu_count})..."
        python3 ${params.code_root}/scripts/run_cf_protenix_adapter.py \\
            --input "\$PROTENIX_INPUT_JSON" \\
            --out-dir predictions/ \\
            --work-dir "\$PWD/.cf_protenix_work" \\
            --cf-weights-dir /cf_weights \\
            --ccd /protenix_weights/common/components.cif \\
            --model-name ${effective_model} \\
            --seeds "${seeds}" \\
            --sample ${n_sample} \\
            --step ${n_step} \\
            --cycle ${n_cycle} \\
            --use-msa ${use_msa} \\
            --gpus ${protenix_gpu_count} \\
            2>&1 | tee protenix_complex.log
    else
        echo "[PROTENIX-COMPLEX] Running structure prediction..."
        python3 ${params.code_root}/scripts/run_protenix_inference.py \\
            --input "\$PROTENIX_INPUT_JSON" \\
            --out_dir predictions/ \\
            --model_name ${effective_model} \\
            --seeds "${seeds}" \\
            --sample ${n_sample} \\
            --step ${n_step} \\
            --cycle ${n_cycle} \\
            --use_msa ${use_msa} \\
            --use_template ${use_template} \\
            --enable_cache ${enable_cache} \\
            --enable_fusion ${enable_fusion} \\
            ${anchor_target ? '--allow_exact_duplicate_template_pdb_ids "$ALLOW_EXACT_DUPLICATE_TEMPLATE_PDB_IDS"' : ''} \\
            2>&1 | tee protenix_complex.log

    fi

    first_cif="\$(find predictions/ -type f -name '*.cif' | head -n 1 || true)"
    if [ -z "\$first_cif" ]; then
        echo "[PROTENIX-COMPLEX] ERROR: Protenix returned without producing any CIF output" | tee -a protenix_complex.log
        if [ -d predictions/ERR ]; then
            echo "[PROTENIX-COMPLEX] Error reports under predictions/ERR:" | tee -a protenix_complex.log
            find predictions/ERR -type f | head -20 | tee -a protenix_complex.log || true
            first_err="\$(find predictions/ERR -type f | head -n 1 || true)"
            if [ -n "\$first_err" ]; then
                echo "[PROTENIX-COMPLEX] First error report (\$first_err):" | tee -a protenix_complex.log
                sed -n '1,80p' "\$first_err" | tee -a protenix_complex.log || true
            fi
        fi
        exit 86
    fi

    python3 "${params.code_root}/scripts/lib/cf_af3_common.py" \\
        --inspect-roles predictions/ \\
        --dialect "${use_cf_cuda ? 'colabfold_cuda_af3_v1' : 'pytorch_af3'}" \\
        --require-coordinates \\
        --label PROTENIX-COMPLEX \\
        2>&1 | tee -a protenix_complex.log

    if [ "${use_cf_cuda}" != "true" ] && [ "${protenixComplexFinalizesGeometry(params)}" = "true" ]; then
        python3 ${params.code_root}/scripts/finalize_target_geometry.py \\
            --prediction_dir predictions \\
            --backend protenix \\
            --geometry_mode "${geometryMode}" \\
            --target_pdb "\$RESOLVED_FIXED_TARGET_SOURCE_PATH" \\
            --reference_target_chains "${params.fixed_target_source_chains}" \\
            --predicted_target_chains "${params.target_chains}" \\
            ${params.fixed_target_model_number ? '--target_model_number ' + params.fixed_target_model_number : ''} \\
            2>&1 | tee -a protenix_complex.log
    fi

    echo "[PROTENIX-COMPLEX] Prediction complete. Listing outputs:"
    find predictions/ -type f \\( -name "*.cif" -o -name "*confidence*.json" \\) | head -20 || true
    python3 '${params.code_root}/scripts/write_structure_producer_manifest.py' \
      --predictions-root predictions \
      --producer-method protenix \
      --producer-sample-base64 '${producerSampleBase64}' \
      --format ${protenixComplexFinalizesGeometry(params) ? 'pdb' : 'mmcif'} \
      --publication-dir producer_publication \\
      --published-structure-root '${params.containsKey('plr_validator_suite_active') && params.plr_validator_suite_active == true ? 'validation/protenix_v2/' + input_sample.candidate_id : 'pdb_files/predictions'}' \\
      ${cf_pub_flags} \\
      --output producer_candidates.json
    """
}
// ─────────────────────────────────────────────────────────────────────────────
// PROTENIX PREDICT BATCH — Single-container cf-af3 --serve multi-entry folding
// ─────────────────────────────────────────────────────────────────────────────

process ProtenixPredictBatch {
    label 'Protenix'
    label 'gpu'
    publishDir "${params.out_dir}/run/protenix", mode: 'copy', pattern: "*.log"
    publishDir "${params.out_dir}/run/protenix/producer", mode: 'copy', pattern: "producer_publication/**/*.json", saveAs: { filename -> filename.substring('producer_publication/'.length()) }
    publishDir "${params.out_dir}/msa", mode: 'copy', pattern: "msa_prepared/msa_report.json", saveAs: { ignoredFilename -> "protenix_msa_report.json" }
    publishDir "${params.out_dir}/pdb_files/predictions", mode: 'copy', pattern: "structure_publication/**", saveAs: { filename -> filename.substring('structure_publication/'.length()) }

    input:
    tuple val(batch_entries), path(prepared_msa)

    output:
    tuple val(batch_entries), path("entries"), emit: batch_entries_out
    path "producer_publication/**/*.json", emit: producer_publication
    path "structure_publication/**/*.{cif,pdb,json}", emit: publication_files
    path "predictions/**/*confidence*.json", emit: confidence, optional: true
    path "predictions/**/*full_data*.json", emit: full_confidence, optional: true
    path "msa_prepared/msa_report.json", emit: msa_report, optional: true
    path "*.log", emit: logs, optional: true

    script:
    def model_name = params.protenix_model_weights ?: 'protenix-v2'
    def seeds = params.protenix_seeds != null ? params.protenix_seeds : '42'
    def n_sample = params.protenix_n_sample ?: 5
    def n_step = params.protenix_n_step ?: 200
    def n_cycle = params.protenix_n_cycle ?: 10
    def msa_backend = params.protenix_msa_backend ?: 'auto'
    def msa_cache_only_flag = (params.msa_cache_only == true || params.msa_cache_only == 'true') ? '--cache-only' : ''
    def use_msa = (params.protenix_use_msa == true || params.protenix_use_msa == 'true' || params.protenix_use_msa == null)
    if (model_name != 'protenix-v2') {
        throw new IllegalArgumentException("Protenix is pinned to V2 weights; received ${model_name}")
    }
    def effective_model = 'protenix-v2'
    def batchEntriesBase64 = groovy.json.JsonOutput.toJson(batch_entries).getBytes('UTF-8').encodeBase64().toString()
    def cf_pub_flags = '--producer-dialect colabfold_cuda_af3_v1 --producer-runtime-commit b3b5187eb624132aa8ab1593cad1dd4793c9d7d9 --runtime-backend colabfold_cuda --fp8-enabled true'

    """
    #!/bin/bash
    set -euo pipefail

    export PROTENIX_ROOT_DIR="/protenix_weights"
    export XDG_CACHE_HOME="\$PWD/.protenix_cache"
    export MPLCONFIGDIR="\$XDG_CACHE_HOME/matplotlib"
    export PYTHONNOUSERSITE=1
    export PIP_NO_USER=1
    export PATH="/root/miniconda3/bin:\$PATH"
    mkdir -p "\$XDG_CACHE_HOME" "\$MPLCONFIGDIR" predictions entries producer_publication structure_publication

    if ! command -v python3 &> /dev/null; then
        echo "[PROTENIX-BATCH] ERROR: python3 not found in container image"
        exit 127
    fi

    python3 - << 'PY'
import base64
import json
import sys
from pathlib import Path

sys.path.insert(0, "${params.code_root}/scripts")
from prepare_protenix_msa import build_native_protenix_input

entries = json.loads(base64.b64decode("${batchEntriesBase64}").decode("utf-8"))
Path("batch_entries.json").write_text(json.dumps(entries, indent=2), encoding="utf-8")
payload = build_native_protenix_input(
    seeds=[${seeds}],
    sequences=[(row["sequence_name"], row["sequence"]) for row in entries],
)
Path("input.json").write_text(json.dumps(payload, indent=2), encoding="utf-8")
print(f"[PROTENIX-BATCH] Prepared single-container batch with {len(entries)} sequence(s)")
PY

    PROTENIX_INPUT_JSON="input.json"
    if [ "${use_msa}" = "true" ]; then
        PROTENIX_MSA_CACHE_DIR="${params.msa_cache_dir}"
        if [ -z "\$PROTENIX_MSA_CACHE_DIR" ] || ! mkdir -p "\$PROTENIX_MSA_CACHE_DIR/.locks" 2>/dev/null; then
            PROTENIX_MSA_CACHE_DIR="\$PWD/msa_prepared/cache"
            mkdir -p "\$PROTENIX_MSA_CACHE_DIR"
            echo "[PROTENIX-BATCH] Shared MSA cache unavailable; using task-local cache at \$PROTENIX_MSA_CACHE_DIR"
        else
            echo "[PROTENIX-BATCH] Using shared MSA cache at \$PROTENIX_MSA_CACHE_DIR"
        fi
        python3 ${params.code_root}/scripts/prepare_protenix_msa.py \\
            ${prepared_msa ? '--prepared-inputs "' + prepared_msa + '" --prepared-sha256 "' + params.protenix_prepared_msa_sha256 + '"' : ''} \\
            --input_json "\$PROTENIX_INPUT_JSON" \\
            --output_json prepared_input.json \\
            --out_dir msa_prepared \\
            --report_json msa_prepared/msa_report.json \\
            --backend "${msa_backend}" \\
            --colabfold-api-host "${params.colabfold_api_host ?: 'https://api.colabfold.com'}" \\
            --cache-dir "\$PROTENIX_MSA_CACHE_DIR" \\
            ${msa_cache_only_flag} \\
            2>&1 | tee protenix_msa_prep_batch.log
        PROTENIX_INPUT_JSON="prepared_input.json"
    fi

    echo "[PROTENIX-BATCH] Running batched structure prediction via colabfold-cuda (cf-af3 --serve, gpus=1)..."
    python3 ${params.code_root}/scripts/run_cf_protenix_adapter.py \\
        --input "\$PROTENIX_INPUT_JSON" \\
        --out-dir predictions/ \\
        --work-dir "\$PWD/.cf_protenix_work" \\
        --cf-weights-dir /cf_weights \\
        --ccd /protenix_weights/common/components.cif \\
        --model-name ${effective_model} \\
        --seeds "${seeds}" \\
        --sample ${n_sample} \\
        --step ${n_step} \\
        --cycle ${n_cycle} \\
        --use-msa ${use_msa} \\
        --gpus 1 \\
        2>&1 | tee protenix_predict_batch.log

    python3 - << 'PY'
import base64
import json
import shlex
import shutil
import subprocess
import sys
from pathlib import Path

sys.path.insert(0, "${params.code_root}/scripts/lib")
from cf_af3_common import DIALECT_AF3, inspect_af3_predictions_roles

entries = json.loads(Path("batch_entries.json").read_text(encoding="utf-8"))
predictions_root = Path("predictions")
pub_flags = shlex.split("${cf_pub_flags}")

for idx, entry in enumerate(entries):
    seq_name = str(entry["sequence_name"])
    src_dir = predictions_root / seq_name
    if not src_dir.is_dir():
        raise SystemExit(f"[PROTENIX-BATCH] Missing predictions directory for entry {seq_name}: {src_dir}")
    role_inv = inspect_af3_predictions_roles(src_dir, dialect=DIALECT_AF3)
    if not role_inv["coordinate_paths"]:
        raise SystemExit(f"[PROTENIX-BATCH] Entry {seq_name} produced no CIF output")
    if not role_inv["full_detail_paths"]:
        print(
            f"[PROTENIX-BATCH] WARNING: Entry {seq_name} produced no full-detail confidence JSON "
            f"(coordinates={role_inv['counts']['coordinates']}, summary={role_inv['counts']['summary']}, full_detail=0); "
            "continuing with available roles",
            flush=True,
        )

    entry_dir = Path("entries") / f"entry_{idx}"
    entry_preds = entry_dir / "predictions" / seq_name
    shutil.copytree(src_dir, entry_preds, symlinks=False)

    meta_b64 = base64.b64encode(json.dumps(entry["producer_meta"]).encode("utf-8")).decode("ascii")
    cmd = [
        sys.executable,
        "${params.code_root}/scripts/write_structure_producer_manifest.py",
        "--predictions-root", str(entry_dir / "predictions"),
        "--producer-method", "protenix",
        "--sequence-metadata-base64", meta_b64,
        "--format", "mmcif",
        "--publication-dir", "producer_publication",
        "--published-structure-root", "pdb_files/predictions",
        *pub_flags,
        "--output", str(entry_dir / "producer_candidates.json"),
    ]
    subprocess.run(cmd, check=True)
PY
    """
}


// ─────────────────────────────────────────────────────────────────────────────
// PROTENIX FROM COMPLEX BATCH — Single-container cf-af3 --serve complex batch
// ─────────────────────────────────────────────────────────────────────────────

process ProtenixFromComplexBatch {
    label 'Protenix'
    label 'gpu'
    publishDir "${params.out_dir}/run/protenix_complex", mode: 'copy', pattern: "*.log"
    publishDir "${params.out_dir}/run/protenix/producer", mode: 'copy', pattern: "producer_publication/**/*.json", saveAs: { filename -> filename.substring('producer_publication/'.length()) }
    publishDir "${params.out_dir}/msa", mode: 'copy', pattern: "msa_prepared/msa_report.json", saveAs: { ignoredFilename -> 'protenix_complex_msa_report.json' }
    publishDir "${params.out_dir}/pdb_files/predictions", mode: 'copy', pattern: "structure_publication/**", saveAs: { filename -> filename.substring('structure_publication/'.length()) }

    input:
    tuple val(batch_samples), path(complex_jsons, stageAs: 'inputs/complex??.json'), path(prepared_msa)

    output:
    tuple val(batch_samples), path("entries"), emit: batch_entries_out
    path "producer_publication/**/*.json", emit: producer_publication
    path "structure_publication/**/*.{cif,pdb,json}", emit: publication_files
    path "predictions/**/*.cif", emit: raw_structures
    path "predictions/**/*confidence*.json", emit: confidence, optional: true
    path "predictions/**/*full_data*.json", emit: full_confidence, optional: true
    path "msa_prepared/msa_report.json", emit: msa_report, optional: true
    path "*.log", emit: logs, optional: true

    script:
    def model_name = params.protenix_model_weights ?: 'protenix-v2'
    def seeds = params.protenix_seeds != null ? params.protenix_seeds : '42'
    def n_sample = params.protenix_n_sample ?: 5
    def n_step = params.protenix_n_step ?: 200
    def n_cycle = params.protenix_n_cycle ?: 10
    def msa_backend = params.protenix_msa_backend ?: 'auto'
    def msa_cache_only_flag = (params.msa_cache_only == true || params.msa_cache_only == 'true') ? '--cache-only' : ''
    def binderChainCsv = params.binder_chains ?: ''
    def use_msa = (params.protenix_use_msa == true || params.protenix_use_msa == 'true' || params.protenix_use_msa == null)
    if (model_name != 'protenix-v2') {
        throw new IllegalArgumentException("Protenix is pinned to V2 weights; received ${model_name}")
    }
    def effective_model = 'protenix-v2'
    def jsonFiles = complex_jsons instanceof Collection ? complex_jsons as List : [complex_jsons]
    def batchPayload = (0..<batch_samples.size()).collect { idx ->
        [sample: batch_samples[idx].toString(), json_path: jsonFiles[idx].toString()]
    }
    def batchPayloadBase64 = groovy.json.JsonOutput.toJson(batchPayload).getBytes('UTF-8').encodeBase64().toString()
    def cf_pub_flags = '--producer-dialect colabfold_cuda_af3_v1 --producer-runtime-commit b3b5187eb624132aa8ab1593cad1dd4793c9d7d9 --runtime-backend colabfold_cuda --fp8-enabled true'

    """
    #!/bin/bash
    set -euo pipefail

    export PROTENIX_ROOT_DIR="/protenix_weights"
    export XDG_CACHE_HOME="\$PWD/.protenix_cache"
    export MPLCONFIGDIR="\$XDG_CACHE_HOME/matplotlib"
    export PYTHONNOUSERSITE=1
    export PIP_NO_USER=1
    export PATH="/root/miniconda3/bin:\$PATH"
    mkdir -p "\$XDG_CACHE_HOME" "\$MPLCONFIGDIR" predictions entries producer_publication structure_publication

    if ! command -v python3 &> /dev/null; then
        echo "[PROTENIX-COMPLEX-BATCH] ERROR: python3 not found in container image"
        exit 127
    fi

    python3 - << 'PY'
import base64
import json
from pathlib import Path

batch_items = json.loads(base64.b64decode("${batchPayloadBase64}").decode("utf-8"))
merged_tasks = []
seen_names = set()
manifest = []
for idx, item in enumerate(batch_items):
    raw = json.loads(Path(item["json_path"]).read_text(encoding="utf-8"))
    tasks = raw if isinstance(raw, list) else [raw]
    task_names = []
    for task in tasks:
        tname = str(task.get("name") or "")
        if not tname or tname in seen_names:
            raise SystemExit(f"[PROTENIX-COMPLEX-BATCH] Invalid or duplicate task name in complex batch: {tname!r}")
        seen_names.add(tname)
        task_names.append(tname)
        merged_tasks.append(task)
    manifest.append({"index": idx, "sample": item["sample"], "task_names": task_names})

Path("merged_input.json").write_text(json.dumps(merged_tasks, indent=2), encoding="utf-8")
Path("batch_manifest.json").write_text(json.dumps(manifest, indent=2), encoding="utf-8")
print(f"[PROTENIX-COMPLEX-BATCH] Merged {len(merged_tasks)} Protenix complex tasks across {len(manifest)} sample(s)")
PY

    PROTENIX_INPUT_JSON="merged_input.json"
    if [ "${use_msa}" = "true" ]; then
        PROTENIX_MSA_CACHE_DIR="${params.msa_cache_dir}"
        if [ -z "\$PROTENIX_MSA_CACHE_DIR" ] || ! mkdir -p "\$PROTENIX_MSA_CACHE_DIR/.locks" 2>/dev/null; then
            PROTENIX_MSA_CACHE_DIR="\$PWD/msa_prepared/cache"
            mkdir -p "\$PROTENIX_MSA_CACHE_DIR"
            echo "[PROTENIX-COMPLEX-BATCH] Shared MSA cache unavailable; using task-local cache at \$PROTENIX_MSA_CACHE_DIR"
        else
            echo "[PROTENIX-COMPLEX-BATCH] Using shared MSA cache at \$PROTENIX_MSA_CACHE_DIR"
        fi
        python3 ${params.code_root}/scripts/prepare_protenix_msa.py \\
            ${prepared_msa ? '--prepared-inputs "' + prepared_msa + '" --prepared-sha256 "' + params.protenix_prepared_msa_sha256 + '"' : ''} \\
            --input_json "\$PROTENIX_INPUT_JSON" \\
            --output_json prepared_input.json \\
            --out_dir msa_prepared \\
            --report_json msa_prepared/msa_report.json \\
            --backend "${msa_backend}" \\
            --binder-chain-ids "${binderChainCsv}" \\
            --binder-max-unpaired-msa-rows ${params.protenix_binder_max_unpaired_msa_rows ?: 256} \\
            --binder-min-residue-coverage ${params.protenix_binder_min_residue_coverage ?: 0.5} \\
            --colabfold-api-host "${params.colabfold_api_host ?: 'https://api.colabfold.com'}" \\
            --cache-dir "\$PROTENIX_MSA_CACHE_DIR" \\
            ${msa_cache_only_flag} \\
            2>&1 | tee protenix_msa_prep_batch.log
        PROTENIX_INPUT_JSON="prepared_input.json"
    fi

    echo "[PROTENIX-COMPLEX-BATCH] Running batched complex prediction via colabfold-cuda (cf-af3 --serve, gpus=1)..."
    python3 ${params.code_root}/scripts/run_cf_protenix_adapter.py \\
        --input "\$PROTENIX_INPUT_JSON" \\
        --out-dir predictions/ \\
        --work-dir "\$PWD/.cf_protenix_work" \\
        --cf-weights-dir /cf_weights \\
        --ccd /protenix_weights/common/components.cif \\
        --model-name ${effective_model} \\
        --seeds "${seeds}" \\
        --sample ${n_sample} \\
        --step ${n_step} \\
        --cycle ${n_cycle} \\
        --use-msa ${use_msa} \\
        --gpus 1 \\
        2>&1 | tee protenix_complex_batch.log

    python3 - << 'PY'
import base64
import json
import shlex
import shutil
import subprocess
import sys
from pathlib import Path

sys.path.insert(0, "${params.code_root}/scripts/lib")
from cf_af3_common import DIALECT_AF3, inspect_af3_predictions_roles

manifest = json.loads(Path("batch_manifest.json").read_text(encoding="utf-8"))
predictions_root = Path("predictions")
pub_flags = shlex.split("${cf_pub_flags}")

for item in manifest:
    idx = item["index"]
    sample = str(item["sample"])
    entry_dir = Path("entries") / f"entry_{idx}"
    entry_preds_root = entry_dir / "predictions"
    entry_preds_root.mkdir(parents=True, exist_ok=True)
    for tname in item["task_names"]:
        src_dir = predictions_root / tname
        if not src_dir.is_dir():
            raise SystemExit(f"[PROTENIX-COMPLEX-BATCH] Missing predictions directory for task {tname}: {src_dir}")
        shutil.copytree(src_dir, entry_preds_root / tname, symlinks=False)
    role_inv = inspect_af3_predictions_roles(entry_preds_root, dialect=DIALECT_AF3)
    if not role_inv["coordinate_paths"]:
        raise SystemExit(f"[PROTENIX-COMPLEX-BATCH] Sample {sample} produced no CIF output")
    if not role_inv["full_detail_paths"]:
        print(
            f"[PROTENIX-COMPLEX-BATCH] WARNING: Sample {sample} produced no full-detail confidence JSON "
            f"(coordinates={role_inv['counts']['coordinates']}, summary={role_inv['counts']['summary']}, full_detail=0); "
            "continuing with available roles",
            flush=True,
        )

    sample_b64 = base64.b64encode(sample.encode("utf-8")).decode("ascii")
    cmd = [
        sys.executable,
        "${params.code_root}/scripts/write_structure_producer_manifest.py",
        "--predictions-root", str(entry_preds_root),
        "--producer-method", "protenix",
        "--producer-sample-base64", sample_b64,
        "--format", "mmcif",
        "--publication-dir", "producer_publication",
        "--published-structure-root", "pdb_files/predictions",
        *pub_flags,
        "--output", str(entry_dir / "producer_candidates.json"),
    ]
    subprocess.run(cmd, check=True)
PY
    """
}
