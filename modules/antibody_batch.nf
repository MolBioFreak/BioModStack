def shellQuote(value) {
    String text = value == null ? '' : value.toString()
    return "'${text.replace("'", "'\"'\"'")}'"
}

def resolveCfCudaForModel(config, String modelKey) {
    def flagKey = "use_colabfold_cuda_${modelKey}".toString()
    def raw = (config.containsKey(flagKey) && config[flagKey] != null) ? config[flagKey] : config.use_colabfold_cuda
    if (raw instanceof Boolean) return raw
    return raw?.toString()?.trim()?.toLowerCase() in ['true', '1', 'yes', 'on']
}

process BatchBoltzValidation {
    label 'Boltz'
    label 'gpu'
    container { resolveCfCudaForModel(params, 'boltz2') ? (params.colabfold_cuda_container_path ?: "${params.container_dir}/colabfold_cuda.sif") : "${params.container_dir}/boltz2.sif" }

    // Stage raw Boltz artifacts; alignment runs in the dedicated PyRosetta container below.
    publishDir "${params.out_dir}/run/boltz", mode: 'copy', pattern: "*.log"

    input:
    path pdbs
    // List of PDB files
    path msa

    output:
    path "*_boltzpred.pdb", emit: raw_pdbs
    path "*_boltzpred.json", emit: raw_scores
    path "*_boltzpred{.pae.npz,_confidences.json}", emit: raw_aligned_error
    path "original_designs/*.pdb", emit: original_designs
    path "boltz_batch.log"

    script:
    def resolvedBinderChains = params.antibody_chains ?: params.binder_chains ?: 'H,L'
    def resolvedTargetChains = params.antigen_chains ?: params.target_chains ?: 'T'
    def anchor_target = (params.boltz_anchor_target == true || params.boltz_anchor_target == 'true')
    def geometryMode = params.boltz_target_geometry_mode ?: (anchor_target ? 'conditioned' : 'flexible')
    def anchor_strict = (params.boltz_anchor_strict == true || params.boltz_anchor_strict == 'true')
    def anchor_target_rmsd = params.boltz_anchor_target_max_rmsd ?: 1.5
    def boltzStrictArgs = (anchor_target && anchor_strict) ? "--strict_target_rmsd ${anchor_target_rmsd}" : ""
    def boltzAnchorArgs = anchor_target ? "--anchor_target --template_manifest target_templates/manifest.json" : ""
    def boltzBatchCache = shellQuote(params.get('boltz_models', '') ?: '')
    def boltzBatchCacheFallback = shellQuote("${params.get('data_root', '') ?: params.get('code_root', '.')}/cache/boltz")
    def boltzHomeFallback = shellQuote("${params.get('data_root', '') ?: params.get('code_root', '.')}/cache/boltz/home")
    def boltzSamples = params.boltz_diffusion_samples != null ? params.boltz_diffusion_samples : (params.boltz_num_samples != null ? params.boltz_num_samples : 1)
    def boltzRecycling = params.boltz_recycling_steps != null ? params.boltz_recycling_steps : 3
    def boltzSampling = params.boltz_sampling_steps != null ? params.boltz_sampling_steps : 50
    def boltzGpuCount = (params.boltz_gpu_count ?: 1) as Integer
    def useColabfoldCuda = (
        resolveCfCudaForModel(params, 'boltz2') &&
        !params.boltz_use_potentials &&
        !params.boltz_predict_affinity &&
        !params.boltz_method &&
        !params.boltz_extra_config
    )
    def cfBoltzSeedJson = params.boltz_seed != null ? params.boltz_seed.toString() : 'null'
    def cfBoltzStepScaleJson = params.boltz_step_scale != null ? params.boltz_step_scale.toString() : 'null'
    """
    set -euo pipefail
    shopt -s nullglob

    mkdir -p yamls predictions target_templates

    if [ "${anchor_target}" = "true" ]; then
        python3 ${params.code_root}/scripts/extract_target_templates.py \\
            --pdb_files ${pdbs} \\
            --target_chains "${resolvedTargetChains}" \\
            --out_dir target_templates/mmcif \\
            --manifest target_templates/manifest.json
    fi
    
    # Generate YAML config for each PDB sequence
    python3 ${params.code_root}/scripts/prep_boltz_batch.py \\
        --pdb_files ${pdbs} \\
        --msa_path ${msa} \\
        --out_dir yamls \\
        --binder_chains "${resolvedBinderChains}" \\
        --target_chains "${resolvedTargetChains}" \\
        --template_threshold ${params.target_template_threshold_angstrom ?: 2.0} \\
        ${params.epitope_residues ? '--epitope_residues "' + params.epitope_residues + '"' : ''} \\
        ${boltzAnchorArgs}
        
    # Run Boltz on the directory of YAMLs (Batch Mode)
    if [ "${useColabfoldCuda}" = "true" ]; then
        cf_yaml_count=\$(find yamls -maxdepth 1 -name '*.yaml' | wc -l)
        if [ "${boltzGpuCount}" -eq 1 ] && [ "\$cf_yaml_count" -ge 2 ]; then
            echo "[BatchBoltzValidation] Running \${cf_yaml_count} targets via single-container colabfold-cuda --serve batch driver (cf-af3 boltz2)..." | tee boltz_batch.log
            cat > cf_boltz2_serve_manifest.json <<CF_BOLTZ_MANIFEST
{
  "schema_name": "bms.cf_serve_batch.manifest.v1",
  "schema_version": 1,
  "family": "boltz2",
  "gpus": 1,
  "input_dir": "yamls",
  "output_dir": "boltz_results_yamls/predictions",
  "output_format": "pdb",
  "recycling_steps": ${boltzRecycling},
  "sampling_steps": ${boltzSampling},
  "diffusion_samples": ${boltzSamples},
  "seed": ${cfBoltzSeedJson},
  "step_scale": ${cfBoltzStepScaleJson},
  "bundle": "/cf_weights/af3am-boltz2",
  "work_dir": "\$PWD/.cf_boltz2_serve_work"
}
CF_BOLTZ_MANIFEST
            python3 ${params.code_root}/scripts/lib/cf_serve_batch.py \\
                --manifest cf_boltz2_serve_manifest.json \\
                --receipt-out cf_boltz2_serve_receipt.json \\
                2>&1 | tee -a boltz_batch.log
        else
            echo "[BatchBoltzValidation] Running \${cf_yaml_count} target(s) via colabfold-cuda Boltz-2 adapter (gpus=${boltzGpuCount})..." | tee boltz_batch.log
            python3 ${params.code_root}/scripts/run_cf_boltz2_adapter.py \\
                --input-dir yamls \\
                --output-dir boltz_results_yamls/predictions \\
                --output-format pdb \\
                --diffusion-samples ${boltzSamples} \\
                --recycling-steps ${boltzRecycling} \\
                --sampling-steps ${boltzSampling} \\
                ${params.boltz_seed != null ? '--seed ' + params.boltz_seed : ''} \\
                ${params.boltz_step_scale != null ? '--step-scale ' + params.boltz_step_scale : ''} \\
                --gpu-count ${boltzGpuCount} \\
                --bundle /cf_weights/af3am-boltz2 \\
                2>&1 | tee -a boltz_batch.log
        fi
    else
        # This loads the model ONCE and processes all sequences.
        # Keep heavyweight Boltz checkpoints in the shared BMS model/cache path;
        # never let Boltz repopulate HOME/.boltz inside each Nextflow task work dir.
        # The shared model cache may be read-only in Apptainer; keep only HOME writable.
        BOLTZ_SHARED_CACHE=${boltzBatchCache}
        if [ -z "\$BOLTZ_SHARED_CACHE" ]; then
            BOLTZ_SHARED_CACHE=${boltzBatchCacheFallback}
        fi
        # The managed container binds the host Boltz model directory at /boltzcache.
        if [ -d /boltzcache ]; then
            BOLTZ_SHARED_CACHE=/boltzcache
        fi
        export BOLTZ_CACHE_DIR="\$BOLTZ_SHARED_CACHE"
        export BOLTZ_CACHE="\$BOLTZ_SHARED_CACHE"
        export XDG_CACHE_HOME="\$PWD/.cache_home"
        export HOME="\$BOLTZ_SHARED_CACHE/home"
        _bms_jit_py=\$(command -v python3 || command -v python || true)
        if [ -n "\${_bms_jit_py}" ] && [ -f "${params.code_root}/scripts/lib/jit_cache.py" ]; then
            _bms_jit_exports=\$("\${_bms_jit_py}" "${params.code_root}/scripts/lib/jit_cache.py" --private-root "\$PWD/.boltz_jit_cache" --keys NUMBA_CACHE_DIR,TRITON_CACHE_DIR,CUEQ_TRITON_CACHE_DIR --shell-exports || true)
            if [ -n "\${_bms_jit_exports}" ]; then eval "\${_bms_jit_exports}"; fi
        fi
        export NUMBA_CACHE_DIR="\${NUMBA_CACHE_DIR:-\$PWD/.numba_cache}"
        export TRITON_CACHE_DIR="\${TRITON_CACHE_DIR:-\$PWD/.triton_cache}"
        export CUEQ_TRITON_CACHE_DIR="\${CUEQ_TRITON_CACHE_DIR:-\$PWD/.cueq_triton_cache}"
        mkdir -p "\$BOLTZ_CACHE_DIR" "\$NUMBA_CACHE_DIR" "\$TRITON_CACHE_DIR" "\$CUEQ_TRITON_CACHE_DIR" "\$XDG_CACHE_HOME"
        if ! mkdir -p "\$HOME" 2>/dev/null; then
            BOLTZ_HOME_FALLBACK=${boltzHomeFallback}
            mkdir -p "\$BOLTZ_HOME_FALLBACK"
            export HOME="\$BOLTZ_HOME_FALLBACK"
        fi

        python3 ${params.code_root}/scripts/run_boltz_wrapper.py predict yamls/ \\
            --cache "\$BOLTZ_CACHE_DIR" \\
            --output_format pdb \\
            --write_full_pae \\
            --diffusion_samples ${boltzSamples} \\
            --recycling_steps ${boltzRecycling} \\
            --sampling_steps ${boltzSampling} \\
            ${params.boltz_seed != null ? '--seed ' + params.boltz_seed : ''} \\
            ${params.boltz_max_parallel_samples != null ? '--max_parallel_samples ' + params.boltz_max_parallel_samples : ''} \\
            ${params.boltz_step_scale != null ? '--step_scale ' + params.boltz_step_scale : ''} \\
            ${params.boltz_use_potentials ? '--use_potentials' : ''} \\
            ${params.boltz_method ? '--method ' + params.boltz_method : ''} \\
            --out_dir . \\
            ${params.boltz_extra_config ?: ''} \\
            2>&1 | tee boltz_batch.log
    fi

    python3 ${params.code_root}/scripts/publish_boltz_samples.py \\
        --native-root boltz_results_yamls/predictions --inputs yamls --output .

    boltz_pdb_count=\$(find . -maxdepth 1 -name '*_boltzpred.pdb' | wc -l)
    if [ "\$boltz_pdb_count" -eq 0 ]; then
        echo "[BatchBoltzValidation] ERROR: No Boltz PDB predictions were copied for RMSD alignment" >&2
        exit 1
    fi
    if [ "${useColabfoldCuda}" = "true" ]; then
        boltz_conf_count=\$(find . -maxdepth 1 -name '*_boltzpred_confidences.json' | wc -l)
        if [ "\$boltz_conf_count" -eq 0 ] || [ "\$boltz_conf_count" -lt "\$boltz_pdb_count" ]; then
            echo "[BatchBoltzValidation] ERROR: Missing colabfold-cuda Boltz-2 confidence JSON sidecars" >&2
            exit 1
        fi
    else
        boltz_npz_count=\$(find . -maxdepth 1 -name '*_boltzpred.pae.npz' | wc -l)
        if [ "\$boltz_npz_count" -eq 0 ] || [ "\$boltz_npz_count" -lt "\$boltz_pdb_count" ]; then
            echo "[BatchBoltzValidation] ERROR: Missing Boltz PAE NPZ sidecars" >&2
            exit 1
        fi
    fi

    # We need access to the original un-repacked templates to calculate RMSD
    # The originals are in 'pdbs' (the input chunk).
    mkdir -p original_designs
    cp ${pdbs} original_designs/
    original_design_count=\$(find original_designs -maxdepth 1 -name '*.pdb' | wc -l)
    if [ "\$original_design_count" -eq 0 ]; then
        echo "[BatchBoltzValidation] ERROR: No original design PDBs were staged for RMSD alignment" >&2
        exit 1
    fi
    """
}

process AlignBoltzValidation {
    label 'pyrosetta_tools'

    publishDir "${params.out_dir}/pdb_files", mode: 'copy', pattern: "predictions/*.pdb"
    publishDir "${params.out_dir}/pdb_files", mode: 'copy', pattern: "predictions/*.json"
    publishDir "${params.out_dir}/pdb_files", mode: 'copy', pattern: "predictions/*.npz"
    publishDir "${params.out_dir}/pdb_files", mode: 'copy', pattern: "predictions/aligned_error/*.json"
    publishDir "${params.out_dir}/run/boltz", mode: 'copy', pattern: "alignment_batch.log"

    input:
    path raw_pdbs
    path raw_scores
    path raw_aligned_error
    path original_designs

    output:
    path "predictions/*.pdb", emit: pdbs
    path "predictions/*.json", emit: scores
    path "predictions/{*.npz,aligned_error/*.json}", emit: aligned_error
    path "alignment_batch.log"

    script:
    def revision = params.get('core_protein_scientific_contract')
    if (revision != null && (revision instanceof Boolean || revision.toString() != '1')) {
        throw new IllegalArgumentException('core_protein_scientific_contract must be exactly 1')
    }
    def scientificArgs = revision == null ? '' : '--core_protein_scientific_contract 1'
    def quoteRole = { value -> "'" + value.toString().replace("'", "'\"'\"'") + "'" }
    def resolvedBinderChains = params.antibody_chains ?: params.binder_chains ?: 'H,L'
    def resolvedTargetChains = params.antigen_chains ?: params.target_chains ?: 'T'
    def anchor_target = (params.boltz_anchor_target == true || params.boltz_anchor_target == 'true')
    def geometryMode = params.boltz_target_geometry_mode ?: (anchor_target ? 'conditioned' : 'flexible')
    def anchor_strict = (params.boltz_anchor_strict == true || params.boltz_anchor_strict == 'true')
    def anchor_target_rmsd = params.boltz_anchor_target_max_rmsd ?: 1.5
    def boltzStrictArgs = (anchor_target && anchor_strict) ? "--strict_target_rmsd ${anchor_target_rmsd}" : ""
    """
    set -euo pipefail

    mkdir -p original_designs predictions
    cp ${original_designs} original_designs/

    python3 ${params.code_root}/scripts/align_boltz.py \\
        --design_dir ./original_designs \\
        --boltz_dir ./ \\
        --output_dir predictions \\
        --design_type binder \\
        --binder_chains ${quoteRole(revision == null ? resolvedBinderChains : (params.antibody_chains ?: params.binder_chains ?: ''))} \\
        --target_chains ${quoteRole(revision == null ? resolvedTargetChains : (params.antigen_chains ?: params.target_chains ?: ''))} ${scientificArgs} \\
        --geometry_mode "${geometryMode}" ${boltzStrictArgs} \\
        --ncpus ${task.cpus} \\
        2>&1 | tee alignment_batch.log

    aligned_pdb_count=\$(find predictions -maxdepth 1 -name '*.pdb' | wc -l)
    aligned_json_count=\$(find predictions -maxdepth 1 -name '*.json' | wc -l)
    aligned_npz_count=\$(find predictions -maxdepth 1 -name '*.npz' | wc -l)
    aligned_cf_pae_count=\$(find predictions/aligned_error -maxdepth 1 -name '*_confidences.json' 2>/dev/null | wc -l)
    aligned_pae_count=\$((aligned_npz_count + aligned_cf_pae_count))
    echo "[AlignBoltzValidation] Alignment outputs: pdb=\$aligned_pdb_count json=\$aligned_json_count pae=\$aligned_pae_count"
    if [ "\$aligned_pdb_count" -eq 0 ] || [ "\$aligned_json_count" -eq 0 ] || [ "\$aligned_pae_count" -eq 0 ]; then
        echo "[AlignBoltzValidation] ERROR: alignment produced incomplete PDB/JSON/PAE outputs" >&2
        exit 1
    fi
    """
}

process BatchProtenixValidation {
    label 'Protenix'
    label 'gpu'
    container { resolveCfCudaForModel(params, 'protenix') ? (params.colabfold_cuda_container_path ?: "${params.container_dir}/colabfold_cuda.sif") : (params.protenix_container_path ?: "${params.container_dir}/protenix.sif") }

    publishDir "${params.out_dir}/pdb_files", mode: 'copy', pattern: "predictions/*.pdb"
    publishDir "${params.out_dir}/pdb_files", mode: 'copy', pattern: "predictions/*.cif"
    publishDir "${params.out_dir}/pdb_files", mode: 'copy', pattern: "predictions/*.json"
    publishDir "${params.out_dir}/pdb_files", mode: 'copy', pattern: "predictions/aligned_error/*.json"
    publishDir "${params.out_dir}/run/protenix", mode: 'copy', pattern: "*.log"

    input:
    path pdbs
    path msa

    output:
    path "predictions/*.pdb", emit: pdbs
    path "predictions/*.json", emit: scores
    path "predictions/*.cif", emit: cifs, optional: true
    path "predictions/aligned_error/*.json", emit: aligned_error, optional: true
    path "protenix_batch.log"

    script:
    def revision = params.get('core_protein_scientific_contract')
    if (revision != null && (revision instanceof Boolean || revision.toString() != '1')) {
        throw new IllegalArgumentException('core_protein_scientific_contract must be exactly 1')
    }
    def scientificArgs = revision == null ? '' : '--core_protein_scientific_contract 1'
    def model_name = params.protenix_model_weights ?: 'protenix-v2'
    def seeds = params.protenix_seeds ?: '42'
    def n_sample = params.protenix_n_sample ?: 5
    def n_step = params.protenix_n_step ?: 200
    def n_cycle = params.protenix_n_cycle ?: 10
    def requested_template = (params.protenix_use_template == true || params.protenix_use_template == 'true')
    def anchor_target = (params.protenix_anchor_target == true || params.protenix_anchor_target == 'true')
    def geometryMode = params.protenix_target_geometry_mode ?: (anchor_target ? 'conditioned' : 'flexible')
    def anchor_strict = (params.protenix_anchor_strict == true || params.protenix_anchor_strict == 'true')
    def anchor_target_rmsd = params.protenix_anchor_target_max_rmsd ?: 1.5
    def protenixStrictArgs = (anchor_target && anchor_strict) ? "--strict_target_rmsd ${anchor_target_rmsd}" : ""
    def use_template = requested_template || anchor_target
    def enable_cache = (params.protenix_enable_cache == true || params.protenix_enable_cache == 'true' || params.protenix_enable_cache == null)
    def enable_fusion = (params.protenix_enable_fusion == true || params.protenix_enable_fusion == 'true' || params.protenix_enable_fusion == null)
    def use_msa = (params.protenix_use_msa == true || params.protenix_use_msa == 'true' || params.protenix_use_msa == null)
    def msa_backend = params.protenix_msa_backend ?: 'auto'
    def enableAutoPocket = (params.protenix_auto_pocket_if_missing == true || params.protenix_auto_pocket_if_missing == 'true')
    def externalTargetAsTarget = (
        params.protenix_external_target_as_target == true ||
        params.protenix_external_target_as_target == 'true' ||
        (params.protenix_external_target_as_target == null && params.target_pdb)
    )
    def explicitBinderSourceChains = params.protenix_binder_source_chains ?: ''
    def defaultBinderChains = params.antibody_chains ?: params.binder_chains ?: ''
    def fallbackAlignmentBinderChains = externalTargetAsTarget ? (defaultBinderChains ?: explicitBinderSourceChains ?: 'A') : (defaultBinderChains ?: 'H,L')
    def fallbackAlignmentTargetChains = params.antigen_chains ?: params.target_chains ?: 'T'
    def msa_cache_only_flag = (params.msa_cache_only == true || params.msa_cache_only == 'true') ? '--cache-only' : ''
    if (model_name != 'protenix-v2') {
        throw new IllegalArgumentException("Protenix is pinned to V2 weights; received ${model_name}")
    }
    def effective_model = 'protenix-v2'
    def protenix_gpu_count = (params.protenix_gpu_count ?: 1) as Integer
    def use_cf_cuda = (
        resolveCfCudaForModel(params, 'protenix') &&
        !use_template &&
        !anchor_target &&
        msa_backend.toString().trim().toLowerCase() != 'esm'
    )

    """
    #!/bin/bash
    set -euo pipefail
    shopt -s nullglob

    mkdir -p validation_designs raw_predictions predictions

    SHARED_PROTENIX_ROOT="/protenix_weights"
    if [ "${requested_template}" = "true" ] && [ "${anchor_target}" = "true" ]; then
        export BMS_PROTENIX_GENERIC_MMCIF_DIR="\$SHARED_PROTENIX_ROOT/mmcif"
    fi
    if [ "${anchor_target}" = "true" ]; then
        export PROTENIX_ROOT_DIR="\$PWD/.protenix_anchor_root"
        mkdir -p "\$PROTENIX_ROOT_DIR"
        if [ -d "\$SHARED_PROTENIX_ROOT/checkpoint" ] && [ ! -e "\$PROTENIX_ROOT_DIR/checkpoint" ]; then
            ln -s "\$SHARED_PROTENIX_ROOT/checkpoint" "\$PROTENIX_ROOT_DIR/checkpoint"
        fi
        for shared_data in common search_database; do
            if [ -d "\$SHARED_PROTENIX_ROOT/\$shared_data" ] && [ ! -e "\$PROTENIX_ROOT_DIR/\$shared_data" ]; then
                ln -s "\$SHARED_PROTENIX_ROOT/\$shared_data" "\$PROTENIX_ROOT_DIR/\$shared_data"
            fi
        done
    else
        export PROTENIX_ROOT_DIR="\$SHARED_PROTENIX_ROOT"
    fi
    # Installed weights/common data are immutable; persistent JIT caches resolve via jit_cache.py.
    export XDG_CACHE_HOME="\$PWD/.protenix_cache"
    export MPLCONFIGDIR="\$XDG_CACHE_HOME/matplotlib"
    export PYTHONNOUSERSITE=1
    export PIP_NO_USER=1
    _bms_jit_py=\$(command -v python3 || command -v python || true)
    if [ -n "\${_bms_jit_py}" ] && [ -f "${params.code_root}/scripts/lib/jit_cache.py" ]; then
        _bms_jit_exports=\$("\${_bms_jit_py}" "${params.code_root}/scripts/lib/jit_cache.py" --private-root "\$PWD/.protenix_cache" --keys TRITON_CACHE_DIR,TORCH_EXTENSIONS_DIR,TORCHINDUCTOR_CACHE_DIR,CUEQ_TRITON_CACHE_DIR --shell-exports || true)
        if [ -n "\${_bms_jit_exports}" ]; then eval "\${_bms_jit_exports}"; fi
    fi
    export TRITON_CACHE_DIR="\${TRITON_CACHE_DIR:-\$XDG_CACHE_HOME/triton}"
    export TORCH_EXTENSIONS_DIR="\${TORCH_EXTENSIONS_DIR:-\$XDG_CACHE_HOME/torch_extensions}"
    export TORCHINDUCTOR_CACHE_DIR="\${TORCHINDUCTOR_CACHE_DIR:-\$XDG_CACHE_HOME/inductor}"
    mkdir -p "\$XDG_CACHE_HOME" "\$TRITON_CACHE_DIR" "\$TORCH_EXTENSIONS_DIR" "\$TORCHINDUCTOR_CACHE_DIR" "\$MPLCONFIGDIR"

    if ! command -v python3 &> /dev/null; then
        echo "[BatchProtenixValidation] ERROR: python3 not found in container image" >&2
        exit 127
    fi

    python3 ${params.code_root}/scripts/prep_protenix_batch.py \\
        --pdb_files ${pdbs} \\
        --out_json input.json \\
        --chain_roles_json chain_roles.json \\
        --out_pdb_dir validation_designs \\
        --seeds "${seeds}" \\
        --target_pdb "${params.target_pdb}" \\
        --target_chains "${params.antigen_chains ?: params.target_chains ?: ''}" \\
        ${params.epitope_residues ? '--epitope_residues "' + params.epitope_residues + '"' : ''} \\
        ${enableAutoPocket ? '--auto_pocket_if_missing' : ''} \\
        --auto_pocket_max_residues ${params.protenix_auto_pocket_residue_count ?: 24} \\
        --pocket_max_distance ${params.protenix_pocket_max_distance ?: 8.0} \\
        ${externalTargetAsTarget ? '--external-target-as-target' : ''} \\
        ${explicitBinderSourceChains ? '--binder_source_chains "' + explicitBinderSourceChains + '"' : ''} \\
        ${defaultBinderChains ? '--default_binder_chains "' + defaultBinderChains + '"' : ''} \\
        ${params.target_model_number ? '--target_model_number ' + params.target_model_number : ''}

    if [ ! -s chain_roles.json ]; then
        echo "[BatchProtenixValidation] ERROR: prep_protenix_batch.py did not emit chain role metadata" >&2
        exit 1
    fi

    PROTENIX_BINDER_CHAINS="\$(python3 - <<'PY'
import json
from pathlib import Path
payload = json.loads(Path('chain_roles.json').read_text())
print(",".join(payload.get('all_binder_chain_ids') or []))
PY
)"
    PROTENIX_TARGET_CHAINS="\$(python3 - <<'PY'
import json
from pathlib import Path
payload = json.loads(Path('chain_roles.json').read_text())
print(",".join(payload.get('all_target_chain_ids') or []))
PY
)"
    if [ "${revision == null}" = "true" ] && [ -z "\$PROTENIX_BINDER_CHAINS" ]; then
        PROTENIX_BINDER_CHAINS="${fallbackAlignmentBinderChains}"
    fi
    if [ "${revision == null}" = "true" ] && [ -z "\$PROTENIX_TARGET_CHAINS" ]; then
        PROTENIX_TARGET_CHAINS="${fallbackAlignmentTargetChains}"
    fi

    if [ "${anchor_target}" = "true" ]; then
        if [ -z "\$PROTENIX_TARGET_CHAINS" ]; then
            echo "[BatchProtenixValidation] ERROR: no resolved target chains available for anchored template extraction" >&2
            exit 1
        fi
        python3 ${params.code_root}/scripts/extract_target_templates.py \\
            --pdb_files validation_designs/*.pdb \\
            --target_chains "\$PROTENIX_TARGET_CHAINS" \\
            --out_dir "\$PROTENIX_ROOT_DIR/mmcif" \\
            --native-template-ids \\
            --manifest target_template_manifest.json
        echo "[BatchProtenixValidation] Antibody validator mode: target-anchored co-fold. A task-local Protenix template DB was staged from the experimental target chains." | tee -a protenix_batch.log
    else
        if [ "${externalTargetAsTarget}" = "true" ]; then
            echo "[BatchProtenixValidation] Antibody validator mode: flexible co-fold using binder chains from source PDBs plus experimental target chains from ${params.target_pdb}." | tee -a protenix_batch.log
        else
            echo "[BatchProtenixValidation] Antibody validator mode: sequence-only complex co-fold with original chain IDs preserved in input.json." | tee -a protenix_batch.log
        fi
    fi
    if [ "${requested_template}" = "true" ] && [ "${anchor_target}" != "true" ]; then
        echo "[BatchProtenixValidation] Generic template DB conditioning enabled for this run; no explicit target anchoring is applied." | tee -a protenix_batch.log
    fi

    PROTENIX_INPUT_JSON="input.json"
    if [ "${use_msa}" = "true" ]; then
        PROTENIX_MSA_CACHE_DIR="${params.msa_cache_dir}"
        if [ -z "\$PROTENIX_MSA_CACHE_DIR" ] || ! mkdir -p "\$PROTENIX_MSA_CACHE_DIR/.locks" 2>/dev/null; then
            PROTENIX_MSA_CACHE_DIR="\$PWD/msa_prepared/cache"
            mkdir -p "\$PROTENIX_MSA_CACHE_DIR"
            echo "[BatchProtenixValidation] Shared MSA cache unavailable; using task-local cache at \$PROTENIX_MSA_CACHE_DIR"
        else
            echo "[BatchProtenixValidation] Using shared MSA cache at \$PROTENIX_MSA_CACHE_DIR"
        fi
        python3 ${params.code_root}/scripts/prepare_protenix_msa.py \\
            --generated-service protenix:generated_msa \\
            --input_json input.json \\
            --output_json prepared_input.json \\
            --out_dir msa_prepared \\
            --backend "${msa_backend}" \\
            --binder-chain-ids "\$PROTENIX_BINDER_CHAINS" \\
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
            --manifest target_template_manifest.json \\
            ${requested_template ? '--generic-templates' : ''} \\
            --target_chains "\$PROTENIX_TARGET_CHAINS" \\
            --out_dir exact_target_templates
        PROTENIX_INPUT_JSON="prepared_input_exact_templates.json"
        ALLOW_EXACT_DUPLICATE_TEMPLATE_PDB_IDS="\$(python3 -c 'import json; print(",".join(dict.fromkeys(r["template_id"] for r in json.load(open("target_template_manifest.json")).values())))')"
    fi

    if [ "${use_cf_cuda}" = "true" ]; then
        cf_task_count="\$(python3 - "\$PROTENIX_INPUT_JSON" <<'PY'
import json, sys
from pathlib import Path
raw = json.loads(Path(sys.argv[1]).read_text(encoding='utf-8'))
print(len(raw) if isinstance(raw, list) else 1)
PY
)"
        if [ "${protenix_gpu_count}" -eq 1 ] && [ "\$cf_task_count" -ge 2 ]; then
            echo "[BatchProtenixValidation] Running \${cf_task_count} targets via single-container colabfold-cuda --serve batch driver (cf-af3 protenix2)..." | tee -a protenix_batch.log
            python3 - "\$PROTENIX_INPUT_JSON" <<'CF_PX_MANIFEST'
import json, sys
from pathlib import Path
manifest = {
    "schema_name": "bms.cf_serve_batch.manifest.v1",
    "schema_version": 1,
    "family": "protenix2",
    "gpus": 1,
    "input_json": str(Path(sys.argv[1]).resolve()),
    "out_dir": str(Path("raw_predictions").resolve()),
    "work_dir": str((Path.cwd() / ".cf_protenix_work").resolve()),
    "cf_weights_dir": "/cf_weights",
    "model_name": "${effective_model}",
    "seeds": "${seeds}",
    "sample": ${n_sample},
    "step": ${n_step},
    "cycle": ${n_cycle},
    "use_msa": ${use_msa ? 'True' : 'False'},
    "manifest_out": str(Path("protenix_cf_run_manifest.json").resolve()),
}
Path("cf_protenix_serve_manifest.json").write_text(json.dumps(manifest, indent=2) + "\\n", encoding="utf-8")
CF_PX_MANIFEST
            python3 ${params.code_root}/scripts/lib/cf_serve_batch.py \\
                --manifest cf_protenix_serve_manifest.json \\
                --receipt-out cf_protenix_serve_receipt.json \\
                2>&1 | tee -a protenix_batch.log
        else
            echo "[BatchProtenixValidation] Running \${cf_task_count} target(s) via colabfold-cuda Protenix adapter (gpus=${protenix_gpu_count})..." | tee -a protenix_batch.log
            python3 ${params.code_root}/scripts/run_cf_protenix_adapter.py \\
                --input "\$PROTENIX_INPUT_JSON" \\
                --out-dir raw_predictions/ \\
                --work-dir "\$PWD/.cf_protenix_work" \\
                --cf-weights-dir /cf_weights \\
                --model-name ${effective_model} \\
                --seeds "${seeds}" \\
                --sample ${n_sample} \\
                --step ${n_step} \\
                --cycle ${n_cycle} \\
                --use-msa ${use_msa} \\
                --gpus ${protenix_gpu_count} \\
                --manifest-out protenix_cf_run_manifest.json \\
                2>&1 | tee -a protenix_batch.log
        fi

        raw_cif_count=\$(find raw_predictions -type f -name '*.cif' | wc -l)
        raw_summary_json_count=\$(find raw_predictions -type f -name '*_summary_confidences.json' | wc -l)
        raw_full_json_count=\$(find raw_predictions -type f -name '*_confidences.json' ! -name '*_summary_confidences.json' | wc -l)
        if [ "\$raw_cif_count" -eq 0 ] || [ "\$raw_summary_json_count" -eq 0 ] || [ "\$raw_full_json_count" -eq 0 ]; then
            echo "[BatchProtenixValidation] ERROR: colabfold-cuda Protenix produced no CIF/summary/confidence outputs; strict ipSAE requires raw aligned-error artifacts" >&2
            exit 1
        fi
    else
        python3 ${params.code_root}/scripts/run_protenix_inference.py \\
            --input "\$PROTENIX_INPUT_JSON" \\
            --out_dir raw_predictions/ \\
            --allow_exact_duplicate_template_pdb_ids "\$ALLOW_EXACT_DUPLICATE_TEMPLATE_PDB_IDS" \\
            --model_name ${effective_model} \\
            --seeds "${seeds}" \\
            --sample ${n_sample} \\
            --step ${n_step} \\
            --cycle ${n_cycle} \\
            --use_msa ${use_msa} \\
            --use_template ${use_template} \\
            --enable_cache ${enable_cache} \\
            --enable_fusion ${enable_fusion} \\
            2>&1 | tee -a protenix_batch.log

        raw_cif_count=\$(find raw_predictions -type f -name '*.cif' | wc -l)
        raw_summary_json_count=\$(find raw_predictions -type f -name '*_summary_confidence_sample_*.json' | wc -l)
        raw_full_json_count=\$(find raw_predictions -type f -name '*full_data*.json' | wc -l)
        if [ "\$raw_cif_count" -eq 0 ] || [ "\$raw_summary_json_count" -eq 0 ] || [ "\$raw_full_json_count" -eq 0 ]; then
            echo "[BatchProtenixValidation] ERROR: Protenix produced no CIF/summary/full-data outputs; strict ipSAE requires raw aligned-error artifacts" >&2
            exit 1
        fi
    fi
    python3 ${params.code_root}/scripts/align_protenix.py \\
        --design_dir ./validation_designs \\
        --protenix_dir ./raw_predictions \\
        --output_dir predictions \\
        --design_type binder \\
        --binder_chains "\$PROTENIX_BINDER_CHAINS" \\
        --target_chains "\$PROTENIX_TARGET_CHAINS" \\
        --chain_roles_json chain_roles.json ${scientificArgs} \\
        --geometry_mode "${geometryMode}" ${protenixStrictArgs} \\
        --ncpus ${task.cpus} \\
        2>&1 | tee alignment_protenix.log

    aligned_pdb_count=\$(find predictions -maxdepth 1 -name '*.pdb' | wc -l)
    aligned_json_count=\$(find predictions -maxdepth 1 -name '*.json' | wc -l)
    if [ "\$aligned_pdb_count" -eq 0 ] || [ "\$aligned_json_count" -eq 0 ]; then
        echo "[BatchProtenixValidation] ERROR: alignment produced no usable PDB/JSON outputs" >&2
        exit 1
    fi
    """
}

process BatchESMFold2Validation {
    label 'ESMFold2'
    container { resolveCfCudaForModel(params, 'esmfold2') ? (params.colabfold_cuda_container_path ?: "${params.container_dir}/colabfold_cuda.sif") : "${params.container_dir}/esmfold2.sif" }
    publishDir "${params.out_dir}/structure_validation/esmfold2", mode: 'copy', overwrite: true

    input:
    path pdbs
    path msa_files

    output:
    path "predictions/*_esmfold2.pdb", emit: pdbs
    path "predictions/*_esmfold2.cif", optional: true, emit: cifs
    path "predictions/*_esmfold2.metrics.json", emit: metrics
    path "predictions/*.confidence.npz", optional: true, emit: native_confidence
    path "raw_predictions/*/effective_settings.json", emit: effective_settings
    path "predictions/esmfold2_validation_summary.json", emit: summary
    path "esmfold2_batch.log", emit: log

    script:
    def codeRoot = params.code_root ?: workflow.projectDir
    def pdbList = pdbs instanceof Collection ? pdbs : [pdbs]
    def msaList = msa_files instanceof Collection ? msa_files : [msa_files]
    def useColabfoldCuda = resolveCfCudaForModel(params, 'esmfold2')
    def esmfold2GpuCount = (params.get('esmfold2_gpu_count') ?: 1) as Integer
    def payload = groovy.json.JsonOutput.toJson([pdbs: pdbList.collect { it.toString() }, msa_files: msaList.collect { it.toString() }, settings: params.findAll { k, v -> k.toString().startsWith('esmf_') || k.toString().startsWith('esmfold2_') || ['model_variant', 'model_id_or_path', 'local_files_only', 'num_loops', 'num_sampling_steps', 'num_diffusion_samples', 'seed', 'device', 'msa_path', 'msa_format', 'msa_max_sequences', 'msa_remove_insertions', 'complex_components', 'complex_components_json', 'complex_components_file', 'covalent_bonds', 'distogram_conditioning', 'pdb_chain_ids', 'pdb_include_dna_rna', 'dna_sequence', 'dna_chain_id', 'rna_sequence', 'rna_chain_id', 'ligand_smiles', 'ligand_ccd', 'ligand_chain_id'].contains(k) }]).bytes.encodeBase64().toString()
    """
    set -euo pipefail
    mkdir -p validation_designs raw_predictions predictions
    cp ${pdbs} validation_designs/
    : > esmfold2_batch.log

    python3 - <<'ESM_BATCH_INPUTS'
import base64
from pathlib import Path
Path('esmfold2_batch_inputs.json').write_bytes(base64.b64decode('${payload}'))
ESM_BATCH_INPUTS

    if [ "${useColabfoldCuda}" = "true" ]; then
        cf_ef2_mode="\$(python3 - "${codeRoot}" "${esmfold2GpuCount}" <<'CF_EF2_PREP'
import json, sys
from pathlib import Path
code_root = Path(sys.argv[1])
gpu_count = int(sys.argv[2])
sys.path.insert(0, str(code_root / "scripts"))
import run_cf_esmfold2_adapter as ef2

payload = json.loads(Path("esmfold2_batch_inputs.json").read_text(encoding="utf-8"))
requests = ef2.build_ef2_validation_requests(
    payload["pdbs"],
    payload["msa_files"],
    payload["settings"],
    Path("raw_predictions"),
)
Path("cf_ef2_requests.json").write_text(json.dumps(requests, indent=2) + "\\n", encoding="utf-8")
total_folds = 0
for req in requests:
    args_ns, _ = ef2.parse_and_validate_ef2_invocation(req["argv"], receipt_path=req["receipt"])
    total_folds += int(args_ns.num_diffusion_samples)
if gpu_count == 1 and total_folds >= 2:
    manifest = {
        "schema_name": "bms.cf_serve_batch.manifest.v1",
        "schema_version": 1,
        "family": "ef2",
        "gpus": 1,
        "requests": requests,
        "weights_dir": "/cf_weights",
        "raw_root": str(Path("raw_predictions").resolve()),
        "work_dir": str((Path.cwd() / ".cf_ef2_serve_work").resolve()),
    }
    Path("cf_ef2_serve_manifest.json").write_text(json.dumps(manifest, indent=2) + "\\n", encoding="utf-8")
    print("serve")
else:
    print("single")
CF_EF2_PREP
)"
        if [ "\$cf_ef2_mode" = "serve" ]; then
            echo "[BatchESMFold2Validation] Running designs via single-container colabfold-cuda --serve batch driver (cf-ef2)..." | tee -a esmfold2_batch.log
            python3 ${codeRoot}/scripts/lib/cf_serve_batch.py \\
                --manifest cf_ef2_serve_manifest.json \\
                --receipt-out cf_ef2_serve_receipt.json \\
                2>&1 | tee -a esmfold2_batch.log
        else
            echo "[BatchESMFold2Validation] Running designs via colabfold-cuda ESMFold2 adapter (gpus=${esmfold2GpuCount})..." | tee -a esmfold2_batch.log
            python3 - "${codeRoot}" "${esmfold2GpuCount}" <<'CF_EF2_SINGLE' 2>&1 | tee -a esmfold2_batch.log
import json, os, subprocess, sys
from pathlib import Path
code_root = Path(sys.argv[1])
gpu_count = str(sys.argv[2])
requests = json.loads(Path("cf_ef2_requests.json").read_text(encoding="utf-8"))
for item in requests:
    env = os.environ.copy()
    env["BMS_ESMFOLD2_EFFECTIVE_SETTINGS"] = item["receipt"]
    env["BMS_CF_ESMFOLD2_GPU_COUNT"] = gpu_count
    env["BMS_CF_WEIGHTS_DIR"] = "/cf_weights"
    subprocess.run([sys.executable, str(code_root / "scripts" / "run_cf_esmfold2_adapter.py"), *item["argv"]], check=True, env=env)
CF_EF2_SINGLE
        fi

        if python3 -c "import Bio.PDB" 2>/dev/null; then
            python3 ${codeRoot}/scripts/normalize_esmfold2_validation.py \\
                --design-dir validation_designs \\
                --raw-root raw_predictions \\
                --output-dir predictions \\
                2>&1 | tee -a esmfold2_batch.log
        else
            python3 - "${codeRoot}" <<'CF_EF2_NORM' 2>&1 | tee -a esmfold2_batch.log
import sys
from pathlib import Path
sys.path.insert(0, str(Path(sys.argv[1]) / "scripts"))
import run_cf_esmfold2_adapter as ef2
ef2.normalize_cf_ef2_validation_outputs(Path("validation_designs"), Path("raw_predictions"), Path("predictions"))
CF_EF2_NORM
        fi
    else
        _bms_jit_py=\$(command -v python3 || command -v python || true)
        if [ -n "\${_bms_jit_py}" ] && [ -f "${codeRoot}/scripts/lib/jit_cache.py" ]; then
            _bms_jit_exports=\$("\${_bms_jit_py}" "${codeRoot}/scripts/lib/jit_cache.py" --private-root "\$PWD/.esmfold2_jit_cache" --keys TORCH_EXTENSIONS_DIR,TRITON_CACHE_DIR,TORCHINDUCTOR_CACHE_DIR,CUEQ_TRITON_CACHE_DIR --shell-exports || true)
            if [ -n "\${_bms_jit_exports}" ]; then eval "\${_bms_jit_exports}"; fi
        fi
        python3 ${codeRoot}/scripts/run_esmfold2_batch.py --validation-inputs esmfold2_batch_inputs.json --raw-root raw_predictions 2>&1 | tee -a esmfold2_batch.log

        python3 ${codeRoot}/scripts/normalize_esmfold2_validation.py \\
            --design-dir validation_designs \\
            --raw-root raw_predictions \\
            --output-dir predictions \\
            2>&1 | tee -a esmfold2_batch.log
    fi

    test -n "\$(find predictions -maxdepth 1 -name '*_esmfold2.pdb' -print -quit)" || {
        echo "[BatchESMFold2Validation] ERROR: no normalized PDB predictions produced" >&2
        exit 1
    }
    """
}

process BatchOpenDDEValidation {
    label 'OpenDDE'
    label 'gpu'

    publishDir "${params.out_dir}/pdb_files", mode: 'copy', pattern: "predictions/*.pdb"
    publishDir "${params.out_dir}/pdb_files", mode: 'copy', pattern: "predictions/*.cif"
    publishDir "${params.out_dir}/pdb_files", mode: 'copy', pattern: "predictions/*.json"
    publishDir "${params.out_dir}/pdb_files", mode: 'copy', pattern: "predictions/aligned_error/*.json"
    publishDir "${params.out_dir}/run/opendde", mode: 'copy', pattern: "*.log"
    publishDir "${params.out_dir}/run/opendde", mode: 'copy', pattern: "opendde_run_manifest.json"
    publishDir "${params.out_dir}/run/opendde/original", mode: 'copy', pattern: "original/**", saveAs: { filename -> filename.substring('original/'.length()) }

    input:
    path pdbs
    path msa

    output:
    path "predictions/*.pdb", emit: pdbs
    path "predictions/*.json", emit: scores
    path "predictions/*.cif", emit: cifs, optional: true
    path "predictions/aligned_error/*.json", emit: aligned_error, optional: true
    path "original/**", emit: original_outputs, optional: true
    path "opendde_run_manifest.json", emit: run_manifest
    path "opendde_batch.log", emit: log

    script:
    def revision = params.get('core_protein_scientific_contract')
    if (revision != null && (revision instanceof Boolean || revision.toString() != '1')) {
        throw new IllegalArgumentException('core_protein_scientific_contract must be exactly 1')
    }
    def scientificArgs = revision == null ? '' : '--core_protein_scientific_contract 1'
    def rawCkpt = (params.get('opendde_checkpoint', 'opendde_v2') ?: 'opendde_v2').toString().trim().toLowerCase()
    if (rawCkpt in ['opendde_v1', 'opendde', 'opendde_abag', 'opendde.pt', 'opendde_abag.pt'] || rawCkpt.contains('v1')) {
        throw new IllegalArgumentException("OpenDDE v1 (${params.opendde_checkpoint}) is forbidden in BioModStack (v2-only); use opendde_v2 or opendde_v2_co")
    }
    if (!(rawCkpt in ['opendde_v2', 'opendde_v2_co'])) {
        throw new IllegalArgumentException("Unsupported OpenDDE v2 checkpoint: ${params.opendde_checkpoint}; expected opendde_v2 or opendde_v2_co")
    }
    def checkpoint = rawCkpt
    def parseBoolParam = { String key, boolean defaultVal ->
        if (!params.containsKey(key) || params[key] == null) return defaultVal
        def v = params[key]
        if (v instanceof Boolean) return v
        return v.toString().trim().toLowerCase() in ['true', '1', 'yes', 'on']
    }
    if (parseBoolParam('opendde_use_template', false)) {
        throw new IllegalArgumentException('OpenDDE v2 local template search (opendde_use_template=true) is disabled in BioModStack')
    }
    if (parseBoolParam('opendde_use_rna_msa', false)) {
        throw new IllegalArgumentException('OpenDDE v2 local RNA MSA search (opendde_use_rna_msa=true) is disabled in BioModStack')
    }
    def msa_backend = (params.get('opendde_msa_backend', 'auto') ?: 'auto').toString().trim().toLowerCase()
    if (msa_backend == 'local') {
        throw new IllegalArgumentException('OpenDDE local MSA search is disabled; use Neurosnap or ColabFold API controller preparation')
    }
    def use_msa = parseBoolParam('opendde_use_msa', true) && msa_backend != 'none'
    def seeds = (params.get('opendde_seeds', null) != null ? params.opendde_seeds : '101').toString()
    def n_sample = params.get('opendde_n_sample', 5) ?: 5
    def n_step = params.get('opendde_n_step', 200) ?: 200
    def n_cycle = params.get('opendde_n_cycle', 10) ?: 10
    def dtype = (params.get('opendde_dtype', 'bf16') ?: 'bf16').toString()
    def enable_cache = parseBoolParam('opendde_enable_cache', true)
    def enable_fusion = parseBoolParam('opendde_enable_fusion', true)
    def enable_tf32 = parseBoolParam('opendde_enable_tf32', true)
    def deterministic = parseBoolParam('opendde_deterministic', false)
    def raw_kernel_mode = params.get('opendde_kernel_mode', null)
    def kernel_mode = (raw_kernel_mode != null && raw_kernel_mode.toString().trim()) ? raw_kernel_mode.toString().trim() : 'auto'
    def low_memory = parseBoolParam('opendde_low_memory', false)
    def numeric_mode = (params.get('opendde_numeric_mode', 'default') ?: 'default').toString()
    def triatt_kernel = (params.get('opendde_triatt_kernel', 'auto') ?: 'auto').toString()
    def trimul_kernel = (params.get('opendde_trimul_kernel', 'auto') ?: 'auto').toString()
    def requested_need_atom_conf = parseBoolParam('opendde_need_atom_confidence', true)
    def need_atom_conf_override_msg = requested_need_atom_conf ? '' : 'echo "[BatchOpenDDEValidation] WARNING: opendde_need_atom_confidence=false overridden to true; strict ipSAE requires full_data token_pair_pae" | tee -a opendde_batch.log'
    // BatchOpenDDEValidation and scripts/align_opendde.py strictly require *_full_data*.json (token_pair_pae) for ipSAE.
    def need_atom_conf = true
    def layernorm_type = (params.get('opendde_layernorm_type', 'torch') ?: 'torch').toString().trim().toLowerCase()
    if (!(layernorm_type in ['torch', 'fast_layernorm'])) {
        throw new IllegalArgumentException("Unsupported opendde_layernorm_type: ${params.opendde_layernorm_type}; expected torch or fast_layernorm")
    }
    def use_tfg = parseBoolParam('opendde_use_tfg_guidance', false)
    def cp_size = params.get('opendde_cp_size', 1) ?: 1
    def rawTfgRigid = params.get('opendde_tfg_rigid', null)
    def tfgFlags = []
    if (rawTfgRigid != null) {
        def items = rawTfgRigid instanceof Collection ? (rawTfgRigid as List) : rawTfgRigid.toString().split(',') as List
        items.each { entry ->
            def token = entry?.toString()?.trim()
            if (token) {
                if (!token.contains('=')) {
                    throw new IllegalArgumentException("Invalid opendde_tfg_rigid entry '${token}'; expected KEY=VALUE")
                }
                def escaped = token.replace("'", "'\"'\"'")
                tfgFlags << "--tfg-rigid '${escaped}'"
            }
        }
    }
    def tfg_rigid_flags = tfgFlags.join(' ')
    def enableEpitopeConstraint = parseBoolParam('opendde_enable_epitope_constraint', false)
    def epitopeMaxDist = params.get('opendde_epitope_max_distance', 8.0) ?: 8.0
    def jsonArg = { value ->
        if (value == null) return null
        if (value instanceof Map && value.isEmpty()) return null
        def text = (value instanceof String) ? value.trim() : groovy.json.JsonOutput.toJson(value)
        if (!text || text == 'null') return null
        return shellQuote(text)
    }
    def rawDistConstraint = params.get('opendde_distance_constraint') != null ? params.get('opendde_distance_constraint') : params.get('distance_constraint')
    def distConstraintFile = (params.get('opendde_distance_constraint_file') ?: '').toString().trim()
    def rawTfgConstraint = params.get('opendde_tfg_constraint') != null ? params.get('opendde_tfg_constraint') : params.get('constraint')
    def tfgConstraintFile = (params.get('opendde_tfg_constraint_file') ?: '').toString().trim()
    def distConstraintJsonArg = jsonArg(rawDistConstraint)
    def tfgConstraintJsonArg = jsonArg(rawTfgConstraint)
    def distConstraintFlag = distConstraintJsonArg ? "--distance-constraint-json ${distConstraintJsonArg}" : (distConstraintFile ? "--distance-constraint-file ${shellQuote(distConstraintFile)}" : '')
    def tfgConstraintFlag = tfgConstraintJsonArg ? "--tfg-constraint-json ${tfgConstraintJsonArg}" : (tfgConstraintFile ? "--tfg-constraint-file ${shellQuote(tfgConstraintFile)}" : '')
    def externalTargetAsTarget = (
        params.get('opendde_external_target_as_target') == true ||
        params.get('opendde_external_target_as_target') == 'true' ||
        (params.get('opendde_external_target_as_target') == null && params.get('target_pdb'))
    )
    def explicitBinderSourceChains = (params.get('opendde_binder_source_chains') ?: '').toString()
    def defaultBinderChains = (params.get('antibody_chains') ?: params.get('binder_chains') ?: '').toString()
    def fallbackAlignmentBinderChains = externalTargetAsTarget ? (defaultBinderChains ?: explicitBinderSourceChains ?: 'A') : (defaultBinderChains ?: 'H,L')
    def fallbackAlignmentTargetChains = (params.get('antigen_chains') ?: params.get('target_chains') ?: 'T').toString()
    def targetPdbVal = (params.get('target_pdb') ?: '').toString()
    def targetChainsVal = (params.get('antigen_chains') ?: params.get('target_chains') ?: '').toString()
    def designType = (params.get('design_type') ?: (targetPdbVal || targetChainsVal ? 'binder' : 'monomer')).toString()
    if (!(designType in ['binder', 'monomer'])) designType = 'binder'
    def preparedMsaDir = (params.get('opendde_prepared_msa_dir') ?: '').toString()
    def preparedSha = (params.get('opendde_prepared_msa_sha256') ?: '').toString()
    def msa_cache_only_flag = parseBoolParam('msa_cache_only', false) ? '--cache-only' : ''
    def msaAuthFlags = preparedMsaDir
        ? "--prepared-inputs \"${preparedMsaDir}\" --prepared-sha256 \"${preparedSha}\""
        : '--generated-service opendde:generated_msa'
    def use_cf_cuda = (
        resolveCfCudaForModel(params, 'opendde') &&
        ((cp_size ?: 1) as Integer) <= 1 &&
        checkpoint == 'opendde_v2' &&
        !use_tfg &&
        !tfg_rigid_flags &&
        !enableEpitopeConstraint &&
        !distConstraintFlag &&
        !tfgConstraintFlag
    )

    """
    #!/bin/bash
    set -euo pipefail
    shopt -s nullglob

    mkdir -p validation_designs raw_predictions predictions

    export PYTHONNOUSERSITE=1
    export PIP_NO_USER=1

    if ! command -v python3 &> /dev/null; then
        echo "[BatchOpenDDEValidation] ERROR: python3 not found in container image" >&2
        exit 127
    fi

    echo "[BatchOpenDDEValidation] Checkpoint: ${checkpoint} (v2-only) | Seeds: ${seeds} | Samples: ${n_sample} | Steps: ${n_step} | Cycles: ${n_cycle}" | tee opendde_batch.log
    echo "[BatchOpenDDEValidation] Dtype: ${dtype} | MSA: ${use_msa} (${msa_backend}) | Kernel: ${kernel_mode} | LowMem: ${low_memory} | CP: ${cp_size}" | tee -a opendde_batch.log
    ${need_atom_conf_override_msg}

    python3 ${params.code_root}/scripts/prep_opendde_batch.py \\
        --pdb_files ${pdbs} \\
        --out_json input.json \\
        --chain_roles_json chain_roles.json \\
        --out_pdb_dir validation_designs \\
        --checkpoint "${checkpoint}" \\
        --seeds "${seeds}" \\
        --use_template false \\
        --use_rna_msa false \\
        ${targetPdbVal ? '--target_pdb "' + targetPdbVal + '"' : ''} \\
        --target_chains "${targetChainsVal}" \\
        ${params.epitope_residues ? '--epitope_residues "' + params.epitope_residues + '"' : ''} \\
        ${enableEpitopeConstraint ? '--enable_epitope_constraint --epitope_max_distance ' + epitopeMaxDist : ''} \\
        ${distConstraintFlag} \\
        ${tfgConstraintFlag} \\
        --use-tfg-guidance ${use_tfg} \\
        ${externalTargetAsTarget ? '--external-target-as-target' : ''} \\
        ${explicitBinderSourceChains ? '--binder_source_chains "' + explicitBinderSourceChains + '"' : ''} \\
        ${defaultBinderChains ? '--default_binder_chains "' + defaultBinderChains + '"' : ''} \\
        ${params.target_model_number ? '--target_model_number ' + params.target_model_number : ''} \\
        2>&1 | tee -a opendde_batch.log

    if [ ! -s chain_roles.json ]; then
        echo "[BatchOpenDDEValidation] ERROR: prep_opendde_batch.py did not emit chain role metadata" >&2
        exit 1
    fi

    OPENDDE_BINDER_CHAINS="\$(python3 - <<'PY'
import json
from pathlib import Path
payload = json.loads(Path('chain_roles.json').read_text())
print(','.join(payload.get('all_binder_chain_ids') or []))
PY
)"
    OPENDDE_TARGET_CHAINS="\$(python3 - <<'PY'
import json
from pathlib import Path
payload = json.loads(Path('chain_roles.json').read_text())
print(','.join(payload.get('all_target_chain_ids') or []))
PY
)"
    if [ "${revision == null}" = "true" ] && [ -z "\$OPENDDE_BINDER_CHAINS" ]; then
        OPENDDE_BINDER_CHAINS="${fallbackAlignmentBinderChains}"
    fi
    if [ "${revision == null}" = "true" ] && [ -z "\$OPENDDE_TARGET_CHAINS" ]; then
        OPENDDE_TARGET_CHAINS="${fallbackAlignmentTargetChains}"
    fi

    OPENDDE_INPUT_JSON="input.json"
    if [ "${use_msa}" = "true" ]; then
        OPENDDE_MSA_CACHE_DIR="${params.msa_cache_dir}"
        if [ -z "\$OPENDDE_MSA_CACHE_DIR" ] || ! mkdir -p "\$OPENDDE_MSA_CACHE_DIR/.locks" 2>/dev/null; then
            OPENDDE_MSA_CACHE_DIR="\$PWD/msa_prepared/cache"
            mkdir -p "\$OPENDDE_MSA_CACHE_DIR"
            echo "[BatchOpenDDEValidation] Shared MSA cache unavailable; using task-local cache at \$OPENDDE_MSA_CACHE_DIR" | tee -a opendde_batch.log
        else
            echo "[BatchOpenDDEValidation] Using shared MSA cache at \$OPENDDE_MSA_CACHE_DIR" | tee -a opendde_batch.log
        fi
        python3 ${params.code_root}/scripts/prepare_opendde_msa.py \\
            ${msaAuthFlags} \\
            --input_json input.json \\
            --output_json prepared_input.json \\
            --out_dir msa_prepared \\
            --report_json msa_prepared/msa_report.json \\
            --backend "${msa_backend}" \\
            --colabfold-api-host "${params.colabfold_api_host ?: 'https://api.colabfold.com'}" \\
            --cache-dir "\$OPENDDE_MSA_CACHE_DIR" \\
            ${msa_cache_only_flag} \\
            2>&1 | tee opendde_msa_prep.log
        OPENDDE_INPUT_JSON="prepared_input.json"
    fi

    if [ "${use_cf_cuda}" = "true" ]; then
        cf_task_count="\$(python3 - "\$OPENDDE_INPUT_JSON" <<'PY'
import json, sys
from pathlib import Path
raw = json.loads(Path(sys.argv[1]).read_text(encoding='utf-8'))
print(len(raw) if isinstance(raw, list) else 1)
PY
)"
        if [ "\$cf_task_count" -ge 2 ]; then
            echo "[BatchOpenDDEValidation] Running \${cf_task_count} targets via single-container colabfold-cuda --serve batch driver (cf-af3 opendde_v2)..." | tee -a opendde_batch.log
            python3 - "\$OPENDDE_INPUT_JSON" <<'CF_OD_MANIFEST'
import json, sys
from pathlib import Path
manifest = {
    "schema_name": "bms.cf_serve_batch.manifest.v1",
    "schema_version": 1,
    "family": "opendde_v2",
    "gpus": 1,
    "cp_size": 1,
    "input_json": str(Path(sys.argv[1]).resolve()),
    "out_dir": str(Path("raw_predictions").resolve()),
    "work_dir": str((Path.cwd() / ".cf_opendde_work").resolve()),
    "cf_weights_dir": "/cf_weights",
    "checkpoint": "${checkpoint}",
    "seeds": "${seeds}",
    "sample": ${n_sample},
    "step": ${n_step},
    "cycle": ${n_cycle},
    "dtype": "${dtype}",
    "use_msa": ${use_msa ? 'True' : 'False'},
    "use_template": False,
    "use_rna_msa": False,
    "manifest_out": str(Path("opendde_run_manifest.json").resolve()),
}
Path("cf_opendde_serve_manifest.json").write_text(json.dumps(manifest, indent=2) + "\\n", encoding="utf-8")
CF_OD_MANIFEST
            python3 ${params.code_root}/scripts/lib/cf_serve_batch.py \\
                --manifest cf_opendde_serve_manifest.json \\
                --receipt-out cf_opendde_serve_receipt.json \\
                2>&1 | tee -a opendde_batch.log
        else
            echo "[BatchOpenDDEValidation] Running \${cf_task_count} target via colabfold-cuda OpenDDE v2 adapter..." | tee -a opendde_batch.log
            python3 ${params.code_root}/scripts/run_cf_opendde_adapter.py \\
                --cf-weights-dir /cf_weights \\
                --work-dir "\$PWD/.cf_opendde_work" \\
                --checkpoint "${checkpoint}" \\
                --input "\$OPENDDE_INPUT_JSON" \\
                --out-dir raw_predictions/ \\
                --seeds "${seeds}" \\
                --sample ${n_sample} \\
                --step ${n_step} \\
                --cycle ${n_cycle} \\
                --dtype "${dtype}" \\
                --use-msa ${use_msa} \\
                --use-template false \\
                --use-rna-msa false \\
                --cp-size ${cp_size} \\
                --manifest-out opendde_run_manifest.json \\
                2>&1 | tee -a opendde_batch.log
        fi

        raw_cif_count=\$(find raw_predictions -type f -name '*.cif' | wc -l)
        raw_summary_json_count=\$(find raw_predictions -type f -name '*_summary_confidences.json' | wc -l)
        raw_full_json_count=\$(find raw_predictions -type f -name '*_confidences.json' ! -name '*_summary_confidences.json' | wc -l)
        if [ "\$raw_cif_count" -eq 0 ] || [ "\$raw_summary_json_count" -eq 0 ] || [ "\$raw_full_json_count" -eq 0 ]; then
            echo "[BatchOpenDDEValidation] ERROR: colabfold-cuda OpenDDE v2 produced no CIF/summary/confidence outputs; strict ipSAE requires raw aligned-error artifacts" >&2
            exit 1
        fi
    else
        python3 ${params.code_root}/scripts/run_opendde_inference.py \\
            --weights-dir /opendde_weights \\
            --work-cache "\$PWD/.opendde_cache" \\
            --checkpoint "${checkpoint}" \\
            --input "\$OPENDDE_INPUT_JSON" \\
            --out-dir raw_predictions/ \\
            --seeds "${seeds}" \\
            --sample ${n_sample} \\
            --step ${n_step} \\
            --cycle ${n_cycle} \\
            --dtype "${dtype}" \\
            --use-msa ${use_msa} \\
            --layernorm-type "${layernorm_type}" \\
            --trimul-kernel "${trimul_kernel}" \\
            --triatt-kernel "${triatt_kernel}" \\
            --enable-cache ${enable_cache} \\
            --enable-fusion ${enable_fusion} \\
            --enable-tf32 ${enable_tf32} \\
            --deterministic ${deterministic} \\
            --need-atom-confidence true \\
            --use-tfg-guidance ${use_tfg} \\
            ${tfg_rigid_flags} \\
            --kernel-mode "${kernel_mode}" \\
            --low-memory ${low_memory} \\
            --numeric-mode "${numeric_mode}" \\
            --cp-size ${cp_size} \\
            --manifest-out opendde_run_manifest.json \\
            2>&1 | tee -a opendde_batch.log

        raw_cif_count=\$(find raw_predictions -type f -name '*.cif' | wc -l)
        raw_summary_json_count=\$(find raw_predictions -type f -name '*_summary_confidence_sample_*.json' | wc -l)
        raw_full_json_count=\$(find raw_predictions -type f -name '*full_data*.json' | wc -l)
        if [ "\$raw_cif_count" -eq 0 ] || [ "\$raw_summary_json_count" -eq 0 ] || [ "\$raw_full_json_count" -eq 0 ]; then
            echo "[BatchOpenDDEValidation] ERROR: OpenDDE v2 produced no CIF/summary/full-data outputs; strict ipSAE requires raw aligned-error artifacts" >&2
            exit 1
        fi
    fi

    mkdir -p original
    cp -a raw_predictions/. original/
    cp -a "\$OPENDDE_INPUT_JSON" original/opendde_input.json
    cp -a opendde_run_manifest.json original/opendde_run_manifest.json

    python3 ${params.code_root}/scripts/align_opendde.py \\
        --design_dir ./validation_designs \\
        --opendde_dir ./raw_predictions \\
        --output_dir predictions \\
        --design_type "${designType}" \\
        --binder_chains "\$OPENDDE_BINDER_CHAINS" \\
        --target_chains "\$OPENDDE_TARGET_CHAINS" \\
        --chain_roles_json chain_roles.json ${scientificArgs} \\
        --checkpoint "${checkpoint}" \\
        --ncpus ${task.cpus} \\
        2>&1 | tee alignment_opendde.log

    aligned_pdb_count=\$(find predictions -maxdepth 1 -name '*.pdb' | wc -l)
    aligned_json_count=\$(find predictions -maxdepth 1 -name '*.json' | wc -l)
    if [ "\$aligned_pdb_count" -eq 0 ] || [ "\$aligned_json_count" -eq 0 ]; then
        echo "[BatchOpenDDEValidation] ERROR: alignment produced no usable PDB/JSON outputs" >&2
        exit 1
    fi
    """
}

process BatchImmunogenicity {
    label 'Antiberty'
    container "${params.container_dir}/antibody_tools.sif"

    input:
    path pdbs

    output:
    path "immunogenicity_scores.csv", emit: scores

    script:
    """
    # Run AntiBERTy on all PDBs at once
    python3 ${params.code_root}/scripts/batch_antiberty.py \\
        --pdb_files ${pdbs} \\
        ${((params.antibody_chains ?: params.binder_chains) ? '--chain_ids "' + (params.antibody_chains ?: params.binder_chains) + '"' : '')} \\
        --out_csv immunogenicity_scores.csv
    """
}
