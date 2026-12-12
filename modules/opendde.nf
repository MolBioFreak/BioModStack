/*
 * ===============================================================================
 * OPENDDE v2 — All-Atom Structure Prediction Module (v2-only)
 * ===============================================================================
 *
 * Aureka Research OpenDDE v2 (1B parameters): protein, DNA, RNA, ligand, and ion
 * all-atom co-folding, native trunk distance_constraint (site/pair <= 32 A), and
 * Training-Free Guidance (TFG) constraint (movable_chains/contact/epitope).
 *
 * Strictly v2-only: accepts opendde_v2 (default) or opendde_v2_co; rejects v1.
 * Dual Vast (Apptainer) + Colab (udocker) compatible: controller-prepared
 * Neurosnap/ColabFold MSAs only, --use_template false, --use_rna_msa false,
 * read-only /opendde_weights.
 */

def validateOpenDDECheckpoint(raw) {
    def ckpt = (raw ?: 'opendde_v2').toString().trim().toLowerCase()
    if (ckpt in ['opendde_v1', 'opendde', 'opendde_abag', 'opendde.pt', 'opendde_abag.pt'] || ckpt.contains('v1')) {
        throw new IllegalArgumentException("OpenDDE v1 (${raw}) is forbidden in BioModStack (v2-only); use opendde_v2 or opendde_v2_co")
    }
    if (!(ckpt in ['opendde_v2', 'opendde_v2_co'])) {
        throw new IllegalArgumentException("Unsupported OpenDDE v2 checkpoint: ${raw}; expected opendde_v2 or opendde_v2_co")
    }
    return ckpt
}

def formatOpenDDETfgRigidFlags(raw) {
    if (raw == null) return ''
    def items = raw instanceof Collection ? (raw as List) : raw.toString().split(',') as List
    def flags = []
    items.each { entry ->
        def token = entry?.toString()?.trim()
        if (token) {
            if (!token.contains('=')) {
                throw new IllegalArgumentException("Invalid opendde_tfg_rigid entry '${token}'; expected KEY=VALUE")
            }
            def escaped = token.replace("'", "'\"'\"'")
            flags << "--tfg-rigid '${escaped}'"
        }
    }
    return flags.join(' ')
}

def resolveOpenDDEBool(config, key, defaultVal) {
    if (!config.containsKey(key) || config[key] == null) return defaultVal
    def v = config[key]
    if (v instanceof Boolean) return v
    return v.toString().trim().toLowerCase() in ['true', '1', 'yes', 'on']
}

def useColabfoldCudaForOpenDDE(config) {
    def raw = config.containsKey('use_colabfold_cuda_opendde') && config.use_colabfold_cuda_opendde != null
        ? config.use_colabfold_cuda_opendde
        : (config.containsKey('use_colabfold_cuda') ? config.use_colabfold_cuda : false)
    if (!(raw == true || raw.toString().trim().equalsIgnoreCase('true'))) return false
    def cp_size = config.get('opendde_cp_size', 1)
    if (!(((cp_size ?: 1) as Integer) <= 1)) return false
    def ckpt = (config.get('opendde_checkpoint', 'opendde_v2') ?: 'opendde_v2').toString().trim().toLowerCase()
    if (ckpt != 'opendde_v2') return false
    def useTfg = resolveOpenDDEBool(config, 'opendde_use_tfg_guidance', false)
    def tfgRigid = config.get('opendde_tfg_rigid', null)
    def hasTfgRigid = tfgRigid != null && tfgRigid.toString().trim() != ''
    return !useTfg && !hasTfgRigid
}

// -----------------------------------------------------------------------------
// OPENDDE PREDICT — Single-chain protein structure prediction
// -----------------------------------------------------------------------------

process OpenDDEPredict {
    label 'OpenDDE'
    label 'gpu'
    publishDir "${params.out_dir}/run/opendde", mode: 'copy', pattern: "*.log"
    publishDir "${params.out_dir}/run/opendde", mode: 'copy', pattern: "opendde_run_manifest.json"
    publishDir "${params.out_dir}/run/opendde/tasks/${sequence_name.toString().replaceAll(/[^A-Za-z0-9._-]+/, '_')}", mode: 'copy', pattern: "opendde_run_manifest.json"
    publishDir "${params.out_dir}/run/opendde/original", mode: 'copy', pattern: "original/**", saveAs: { filename -> filename.substring('original/'.length()) }
    publishDir "${params.out_dir}/run/opendde/producer", mode: 'copy', pattern: "producer_publication/**/*.json", saveAs: { filename -> filename.substring('producer_publication/'.length()) }
    publishDir "${params.out_dir}/msa", mode: 'copy', pattern: "msa_prepared/msa_report.json", saveAs: { ignoredFilename -> "opendde_msa_report.json" }
    publishDir "${params.out_dir}/msa/opendde_tasks", mode: 'copy', pattern: "msa_prepared/msa_report.json", saveAs: { ignoredFilename -> "${sequence_name.toString().replaceAll(/[^A-Za-z0-9._-]+/, '_')}_msa_report.json" }
    publishDir "${params.out_dir}/pdb_files/predictions", mode: 'copy', pattern: "structure_publication/**", saveAs: { filename -> filename.substring('structure_publication/'.length()) }

    input:
    tuple val(producer_meta), val(sequence), val(sequence_name), path(prepared_msa)

    output:
    tuple val(producer_meta), path("producer_candidates.json"), path("predictions/**/*.cif"), emit: typed_cifs
    path "producer_publication/**/*.json", emit: producer_publication
    path "structure_publication/**/*.{cif,pdb,json}", emit: publication_files
    path "original/**", emit: original_outputs, optional: true
    path "opendde_run_manifest.json", emit: run_manifest
    path "predictions/**/*confidence*.json", emit: confidence, optional: true
    path "predictions/**/*full_data*.json", emit: full_confidence, optional: true
    path "msa_prepared/msa_report.json", emit: msa_report, optional: true
    path "*.log", emit: logs, optional: true

    script:
    def checkpoint = validateOpenDDECheckpoint(params.get('opendde_checkpoint', 'opendde_v2'))
    def seeds = (params.get('opendde_seeds', null) != null ? params.opendde_seeds : '101').toString()
    def n_sample = params.get('opendde_n_sample', 5) ?: 5
    def n_step = params.get('opendde_n_step', 200) ?: 200
    def n_cycle = params.get('opendde_n_cycle', 10) ?: 10
    def dtype = (params.get('opendde_dtype', 'bf16') ?: 'bf16').toString()
    def enable_cache = resolveOpenDDEBool(params, 'opendde_enable_cache', true)
    def enable_fusion = resolveOpenDDEBool(params, 'opendde_enable_fusion', true)
    def enable_tf32 = resolveOpenDDEBool(params, 'opendde_enable_tf32', true)
    def deterministic = resolveOpenDDEBool(params, 'opendde_deterministic', false)
    def raw_kernel_mode = params.get('opendde_kernel_mode', null)
    def kernel_mode = (raw_kernel_mode != null && raw_kernel_mode.toString().trim()) ? raw_kernel_mode.toString().trim() : 'auto'
    def low_memory = resolveOpenDDEBool(params, 'opendde_low_memory', false)
    def numeric_mode = (params.get('opendde_numeric_mode', 'default') ?: 'default').toString()
    def triatt_kernel = (params.get('opendde_triatt_kernel', 'auto') ?: 'auto').toString()
    def trimul_kernel = (params.get('opendde_trimul_kernel', 'auto') ?: 'auto').toString()
    def need_atom_conf = resolveOpenDDEBool(params, 'opendde_need_atom_confidence', true)
    def use_tfg = resolveOpenDDEBool(params, 'opendde_use_tfg_guidance', false)
    def tfg_rigid_flags = formatOpenDDETfgRigidFlags(params.get('opendde_tfg_rigid', null))
    def cp_size = params.get('opendde_cp_size', 1) ?: 1
    def msa_backend = (params.get('opendde_msa_backend', 'auto') ?: 'auto').toString().trim().toLowerCase()
    if (msa_backend == 'local') {
        throw new IllegalArgumentException('OpenDDE local MSA search is disabled; use Neurosnap or ColabFold API controller preparation')
    }
    def use_msa = resolveOpenDDEBool(params, 'opendde_use_msa', true) && msa_backend != 'none'
    def use_template = resolveOpenDDEBool(params, 'opendde_use_template', false)
    def use_rna_msa = resolveOpenDDEBool(params, 'opendde_use_rna_msa', false)
    def layernorm_type = (params.get('opendde_layernorm_type', 'torch') ?: 'torch').toString().trim().toLowerCase()
    def msa_cache_only_flag = resolveOpenDDEBool(params, 'msa_cache_only', false) ? '--cache-only' : ''
    def producerMetadataBase64 = groovy.json.JsonOutput.toJson(producer_meta).getBytes('UTF-8').encodeBase64().toString()
    def preparedSha = (params.get('opendde_prepared_msa_sha256', '') ?: '').toString()
    def use_cf_cuda = useColabfoldCudaForOpenDDE(params)
    def cf_pub_flags = use_cf_cuda ? '--producer-dialect colabfold_cuda_af3_v1 --producer-runtime-commit b3b5187eb624132aa8ab1593cad1dd4793c9d7d9 --runtime-backend colabfold_cuda --fp8-enabled true' : ''

    """
    #!/bin/bash
    set -euo pipefail

    export PYTHONNOUSERSITE=1
    export PIP_NO_USER=1

    if ! command -v python3 &> /dev/null; then
        echo "[OPENDDE] ERROR: python3 not found in container image"
        exit 127
    fi

    echo "[OPENDDE] Checkpoint: ${checkpoint} (v2-only) | Seeds: ${seeds} | Samples: ${n_sample} | Steps: ${n_step} | Cycles: ${n_cycle}"
    echo "[OPENDDE] Dtype: ${dtype} | MSA: ${use_msa} (${msa_backend}) | TFG: ${use_tfg} | Kernel: ${kernel_mode} | CP: ${cp_size}"

    python3 - << 'PY'
import json
import sys
from pathlib import Path
sys.path.insert(0, "${params.code_root}/scripts")
from prepare_opendde_msa import build_native_opendde_input, parse_seeds
payload = build_native_opendde_input(
    seeds=parse_seeds("${seeds}"),
    sequences=[("${sequence_name}", "${sequence}")],
)
Path("input.json").write_text(json.dumps(payload, indent=2), encoding="utf-8")
PY

    OPENDDE_INPUT_JSON="input.json"
    if [ "${use_msa}" = "true" ] || [ "${use_template}" = "true" ] || [ "${use_rna_msa}" = "true" ]; then
        OPENDDE_MSA_CACHE_DIR="${params.msa_cache_dir}"
        if [ -z "\$OPENDDE_MSA_CACHE_DIR" ] || ! mkdir -p "\$OPENDDE_MSA_CACHE_DIR/.locks" 2>/dev/null; then
            OPENDDE_MSA_CACHE_DIR="\$PWD/msa_prepared/cache"
            mkdir -p "\$OPENDDE_MSA_CACHE_DIR"
        fi
        python3 "${params.code_root}/scripts/prepare_opendde_msa.py" \\
            ${use_msa && prepared_msa ? '--prepared-inputs ' + '"' + prepared_msa + '" --prepared-sha256 "' + preparedSha + '"' : ''} \\
            --input_json "\$OPENDDE_INPUT_JSON" \\
            --output_json prepared_input.json \\
            --out_dir msa_prepared \\
            --report_json msa_prepared/msa_report.json \\
            --backend "${use_msa ? msa_backend : 'none'}" \\
            --use-template ${use_template} \\
            --use-rna-msa ${use_rna_msa} \\
            --colabfold-api-host "${params.colabfold_api_host ?: 'https://api.colabfold.com'}" \\
            --cache-dir "\$OPENDDE_MSA_CACHE_DIR" \\
            ${msa_cache_only_flag} \\
            2>&1 | tee opendde_msa_prep.log
        OPENDDE_INPUT_JSON="prepared_input.json"
    fi

    if [ "${use_cf_cuda}" = "true" ]; then
        echo "[OPENDDE] Running OpenDDE v2 structure prediction via colabfold-cuda (cf-af3 single-GPU)..."
        python3 "${params.code_root}/scripts/run_cf_opendde_adapter.py" \\
            --cf-weights-dir /cf_weights \\
            --ccd /opendde_weights/common/components.cif \\
            --work-dir "\$PWD/.cf_opendde_work" \\
            --checkpoint "${checkpoint}" \\
            --input "\$OPENDDE_INPUT_JSON" \\
            --out-dir predictions/ \\
            --seeds "${seeds}" \\
            --sample ${n_sample} \\
            --step ${n_step} \\
            --cycle ${n_cycle} \\
            --dtype "${dtype}" \\
            --use-msa ${use_msa} \\
            --use-template ${use_template} \\
            --use-rna-msa ${use_rna_msa} \\
            --cp-size ${cp_size} \\
            --manifest-out opendde_run_manifest.json \\
            2>&1 | tee opendde_predict.log
    else
        echo "[OPENDDE] Running OpenDDE v2 structure prediction..."
        python3 "${params.code_root}/scripts/run_opendde_inference.py" \\
            --weights-dir /opendde_weights \\
            --work-cache "\$PWD/.opendde_cache" \\
            --checkpoint "${checkpoint}" \\
            --input "\$OPENDDE_INPUT_JSON" \\
            --out-dir predictions/ \\
            --seeds "${seeds}" \\
            --sample ${n_sample} \\
            --step ${n_step} \\
            --cycle ${n_cycle} \\
            --dtype "${dtype}" \\
            --use-msa ${use_msa} \\
            --use-template ${use_template} \\
            --use-rna-msa ${use_rna_msa} \\
            --layernorm-type "${layernorm_type}" \\
            --trimul-kernel "${trimul_kernel}" \\
            --triatt-kernel "${triatt_kernel}" \\
            --enable-cache ${enable_cache} \\
            --enable-fusion ${enable_fusion} \\
            --enable-tf32 ${enable_tf32} \\
            --deterministic ${deterministic} \\
            --need-atom-confidence ${need_atom_conf} \\
            --use-tfg-guidance ${use_tfg} \\
            ${tfg_rigid_flags} \\
            --kernel-mode "${kernel_mode}" \\
            --low-memory ${low_memory} \\
            --numeric-mode "${numeric_mode}" \\
            --cp-size ${cp_size} \\
            --manifest-out opendde_run_manifest.json \\
            2>&1 | tee opendde_predict.log
    fi

    first_cif="\$(find predictions/ -type f -name '*.cif' | head -n 1 || true)"
    if [ -z "\$first_cif" ]; then
        echo "[OPENDDE] ERROR: OpenDDE v2 returned without producing any CIF output" | tee -a opendde_predict.log
        if [ -d predictions/ERR ]; then
            find predictions/ERR -type f | head -20 | tee -a opendde_predict.log || true
        fi
        exit 86
    fi

    python3 "${params.code_root}/scripts/lib/cf_af3_common.py" \\
        --inspect-roles predictions/ \\
        --dialect "${use_cf_cuda ? 'colabfold_cuda_af3_v1' : 'pytorch_af3'}" \\
        --require-coordinates \\
        --label OPENDDE \\
        2>&1 | tee -a opendde_predict.log

    mkdir -p original
    cp -a predictions/. original/
    cp -a "\$OPENDDE_INPUT_JSON" original/opendde_input.json
    cp -a opendde_run_manifest.json original/opendde_run_manifest.json

    python3 "${params.code_root}/scripts/prepare_opendde_msa.py" \\
        --write-publication \\
        --predictions-root predictions \\
        --sequence-metadata-base64 '${producerMetadataBase64}' \\
        --publication-dir producer_publication \\
        --published-structure-root pdb_files/predictions \\
        --run-manifest opendde_run_manifest.json \\
        ${cf_pub_flags} \\
        --output producer_candidates.json
    find predictions/ -type f \\( -name "*.cif" -o -name "*confidence*.json" \\) | head -20 || true
    """
}

// -----------------------------------------------------------------------------
// PREP OPENDDE COMPLEX — Convert BMS complex JSON -> OpenDDE v2 JSON
// -----------------------------------------------------------------------------

process PrepOpenDDEComplex {
    label 'CPU'

    input:
    tuple val(name), path(complex_json), path(msa_file), path(prepared_msa)

    output:
    tuple val(name), path("opendde_input.json"), path(prepared_msa), emit: opendde_json

    script:
    def checkpoint = validateOpenDDECheckpoint(params.get('opendde_checkpoint', 'opendde_v2'))
    def seeds = (params.get('opendde_seeds', null) != null ? params.opendde_seeds : '101').toString()
    def distFile = (params.get('opendde_distance_constraint_file', '') ?: '').toString()
    def tfgFile = (params.get('opendde_tfg_constraint_file', '') ?: '').toString()
    """
    #!${params.api_python}
    import json, sys
    from pathlib import Path

    input_path = Path("${complex_json}")
    sys.path.insert(0, "${params.code_root}/scripts")
    from prepare_opendde_msa import load_native_opendde_input

    load_params = {
        "complex_json_path": str(input_path),
        "opendde_seeds": "${seeds}",
        "opendde_checkpoint": "${checkpoint}",
    }
    if "${distFile}":
        load_params["opendde_distance_constraint_file"] = "${distFile}"
    if "${tfgFile}":
        load_params["opendde_tfg_constraint_file"] = "${tfgFile}"

    opendde_input = load_native_opendde_input(load_params)
    Path("opendde_input.json").write_text(json.dumps(opendde_input, indent=2), encoding="utf-8")
    print(f"[PrepOpenDDEComplex] Prepared {len(opendde_input)} OpenDDE v2 tasks from {input_path}")
    """
}

// -----------------------------------------------------------------------------
// OPENDDE FROM COMPLEX — All-atom co-folding complex prediction
// -----------------------------------------------------------------------------

process OpenDDEFromComplex {
    label 'OpenDDE'
    label 'gpu'
    errorStrategy { params.containsKey('plr_validator_suite_active') && params.plr_validator_suite_active == true ? 'ignore' : 'terminate' }
    publishDir "${params.out_dir}/run/opendde_complex", mode: 'copy', pattern: "*.log"
    publishDir "${params.out_dir}/run/opendde_complex", mode: 'copy', pattern: "opendde_run_manifest.json"
    publishDir "${params.out_dir}/run/opendde_complex/tasks/${(input_sample instanceof Map ? input_sample.candidate_id : input_sample).toString().replaceAll(/[^A-Za-z0-9._-]+/, '_')}", mode: 'copy', pattern: "opendde_run_manifest.json"
    publishDir "${params.out_dir}/run/opendde_complex/original", mode: 'copy', pattern: "original/**", saveAs: { filename -> filename.substring('original/'.length()) }
    publishDir "${params.out_dir}/run/opendde/producer", mode: 'copy', pattern: "producer_publication/**/*.json", saveAs: { filename -> filename.substring('producer_publication/'.length()) }
    publishDir "${params.out_dir}/${params.containsKey('plr_validator_suite_active') && params.plr_validator_suite_active == true ? 'validation/opendde_v2/' + input_sample.candidate_id : 'msa'}", mode: 'copy', pattern: "msa_prepared/msa_report.json", saveAs: { ignoredFilename -> params.containsKey('plr_validator_suite_active') && params.plr_validator_suite_active == true ? 'msa_report.json' : 'opendde_complex_msa_report.json' }
    publishDir "${params.out_dir}/msa/opendde_complex_tasks", mode: 'copy', pattern: "msa_prepared/msa_report.json", saveAs: { ignoredFilename -> "${(input_sample instanceof Map ? input_sample.candidate_id : input_sample).toString().replaceAll(/[^A-Za-z0-9._-]+/, '_')}_msa_report.json" }, enabled: !(params.containsKey('plr_validator_suite_active') && params.plr_validator_suite_active == true)
    publishDir "${params.out_dir}/${params.containsKey('plr_validator_suite_active') && params.plr_validator_suite_active == true ? 'validation/opendde_v2/' + input_sample.candidate_id : 'pdb_files/predictions'}", mode: 'copy', pattern: "structure_publication/**", saveAs: { filename -> filename.substring('structure_publication/'.length()) }

    input:
    tuple val(input_sample), path(complex_json), path(prepared_msa)

    output:
    tuple val(input_sample), path("producer_candidates.json"), path("predictions/**/*.cif"), emit: canonical_structures
    path "producer_publication/**/*.json", emit: producer_publication
    path "structure_publication/**/*.{cif,pdb,json}", emit: publication_files
    path "original/**", emit: original_outputs, optional: true
    path "opendde_run_manifest.json", emit: run_manifest
    path "predictions/**/*.cif", emit: raw_structures
    path "predictions/**/*confidence*.json", emit: confidence, optional: true
    path "predictions/**/*full_data*.json", emit: full_confidence, optional: true
    path "msa_prepared/msa_report.json", emit: msa_report, optional: true
    path "*.log", emit: logs, optional: true

    script:
    def checkpoint = validateOpenDDECheckpoint(params.get('opendde_checkpoint', 'opendde_v2'))
    def seeds = (params.get('opendde_seeds', null) != null ? params.opendde_seeds : '101').toString()
    def n_sample = params.get('opendde_n_sample', 5) ?: 5
    def n_step = params.get('opendde_n_step', 200) ?: 200
    def n_cycle = params.get('opendde_n_cycle', 10) ?: 10
    def dtype = (params.get('opendde_dtype', 'bf16') ?: 'bf16').toString()
    def enable_cache = resolveOpenDDEBool(params, 'opendde_enable_cache', true)
    def enable_fusion = resolveOpenDDEBool(params, 'opendde_enable_fusion', true)
    def enable_tf32 = resolveOpenDDEBool(params, 'opendde_enable_tf32', true)
    def deterministic = resolveOpenDDEBool(params, 'opendde_deterministic', false)
    def raw_kernel_mode = params.get('opendde_kernel_mode', null)
    def kernel_mode = (raw_kernel_mode != null && raw_kernel_mode.toString().trim()) ? raw_kernel_mode.toString().trim() : 'auto'
    def low_memory = resolveOpenDDEBool(params, 'opendde_low_memory', false)
    def numeric_mode = (params.get('opendde_numeric_mode', 'default') ?: 'default').toString()
    def triatt_kernel = (params.get('opendde_triatt_kernel', 'auto') ?: 'auto').toString()
    def trimul_kernel = (params.get('opendde_trimul_kernel', 'auto') ?: 'auto').toString()
    def need_atom_conf = resolveOpenDDEBool(params, 'opendde_need_atom_confidence', true)
    def use_tfg = resolveOpenDDEBool(params, 'opendde_use_tfg_guidance', false)
    def tfg_rigid_flags = formatOpenDDETfgRigidFlags(params.get('opendde_tfg_rigid', null))
    def cp_size = params.get('opendde_cp_size', 1) ?: 1
    def msa_backend = (params.get('opendde_msa_backend', 'auto') ?: 'auto').toString().trim().toLowerCase()
    if (msa_backend == 'local') {
        throw new IllegalArgumentException('OpenDDE local MSA search is disabled; use Neurosnap or ColabFold API controller preparation')
    }
    def use_msa = resolveOpenDDEBool(params, 'opendde_use_msa', true) && msa_backend != 'none'
    def use_template = resolveOpenDDEBool(params, 'opendde_use_template', false)
    def use_rna_msa = resolveOpenDDEBool(params, 'opendde_use_rna_msa', false)
    def layernorm_type = (params.get('opendde_layernorm_type', 'torch') ?: 'torch').toString().trim().toLowerCase()
    def msa_cache_only_flag = resolveOpenDDEBool(params, 'msa_cache_only', false) ? '--cache-only' : ''
    def producerSampleBase64 = input_sample.toString().getBytes('UTF-8').encodeBase64().toString()
    def preparedSha = (params.get('opendde_prepared_msa_sha256', '') ?: '').toString()
    def use_cf_cuda = useColabfoldCudaForOpenDDE(params)
    def cf_pub_flags = use_cf_cuda ? '--producer-dialect colabfold_cuda_af3_v1 --producer-runtime-commit b3b5187eb624132aa8ab1593cad1dd4793c9d7d9 --runtime-backend colabfold_cuda --fp8-enabled true' : ''

    """
    #!/bin/bash
    set -euo pipefail

    export PYTHONNOUSERSITE=1
    export PIP_NO_USER=1

    if ! command -v python3 &> /dev/null; then
        echo "[OPENDDE-COMPLEX] ERROR: python3 not found in container image"
        exit 127
    fi

    echo "[OPENDDE-COMPLEX] Checkpoint: ${checkpoint} (v2-only) | Seeds: ${seeds} | Samples: ${n_sample} | Steps: ${n_step} | Cycles: ${n_cycle}"
    echo "[OPENDDE-COMPLEX] Dtype: ${dtype} | MSA: ${use_msa} (${msa_backend}) | TFG: ${use_tfg} | Kernel: ${kernel_mode} | CP: ${cp_size}"
    echo "[OPENDDE-COMPLEX] Input JSON: ${complex_json}"

    OPENDDE_INPUT_JSON="${complex_json}"
    if [ "${use_msa}" = "true" ] || [ "${use_template}" = "true" ] || [ "${use_rna_msa}" = "true" ]; then
        OPENDDE_MSA_CACHE_DIR="${params.msa_cache_dir}"
        if [ -z "\$OPENDDE_MSA_CACHE_DIR" ] || ! mkdir -p "\$OPENDDE_MSA_CACHE_DIR/.locks" 2>/dev/null; then
            OPENDDE_MSA_CACHE_DIR="\$PWD/msa_prepared/cache"
            mkdir -p "\$OPENDDE_MSA_CACHE_DIR"
        fi
        python3 "${params.code_root}/scripts/prepare_opendde_msa.py" \\
            ${!prepared_msa && params.containsKey('plr_validator_suite_active') && (params.plr_validator_suite_active == true || params.plr_validator_suite_active == 'true') ? '--generated-service opendde:generated_msa' : ''} \\
            ${use_msa && prepared_msa ? '--prepared-inputs ' + '"' + prepared_msa + '" --prepared-sha256 "' + preparedSha + '"' : ''} \\
            --input_json "\$OPENDDE_INPUT_JSON" \\
            --output_json prepared_input.json \\
            --out_dir msa_prepared \\
            --report_json msa_prepared/msa_report.json \\
            --backend "${use_msa ? msa_backend : 'none'}" \\
            --use-template ${use_template} \\
            --use-rna-msa ${use_rna_msa} \\
            --colabfold-api-host "${params.colabfold_api_host ?: 'https://api.colabfold.com'}" \\
            --cache-dir "\$OPENDDE_MSA_CACHE_DIR" \\
            ${msa_cache_only_flag} \\
            2>&1 | tee opendde_msa_prep.log
        OPENDDE_INPUT_JSON="prepared_input.json"
    fi

    if [ "${use_cf_cuda}" = "true" ]; then
        echo "[OPENDDE-COMPLEX] Running OpenDDE v2 complex prediction via colabfold-cuda (cf-af3 single-GPU)..."
        python3 "${params.code_root}/scripts/run_cf_opendde_adapter.py" \\
            --cf-weights-dir /cf_weights \\
            --ccd /opendde_weights/common/components.cif \\
            --work-dir "\$PWD/.cf_opendde_work" \\
            --checkpoint "${checkpoint}" \\
            --input "\$OPENDDE_INPUT_JSON" \\
            --out-dir predictions/ \\
            --seeds "${seeds}" \\
            --sample ${n_sample} \\
            --step ${n_step} \\
            --cycle ${n_cycle} \\
            --dtype "${dtype}" \\
            --use-msa ${use_msa} \\
            --use-template ${use_template} \\
            --use-rna-msa ${use_rna_msa} \\
            --cp-size ${cp_size} \\
            --manifest-out opendde_run_manifest.json \\
            2>&1 | tee opendde_complex.log
    else
        echo "[OPENDDE-COMPLEX] Running OpenDDE v2 complex prediction..."
        python3 "${params.code_root}/scripts/run_opendde_inference.py" \\
            --weights-dir /opendde_weights \\
            --work-cache "\$PWD/.opendde_cache" \\
            --checkpoint "${checkpoint}" \\
            --input "\$OPENDDE_INPUT_JSON" \\
            --out-dir predictions/ \\
            --seeds "${seeds}" \\
            --sample ${n_sample} \\
            --step ${n_step} \\
            --cycle ${n_cycle} \\
            --dtype "${dtype}" \\
            --use-msa ${use_msa} \\
            --use-template ${use_template} \\
            --use-rna-msa ${use_rna_msa} \\
            --layernorm-type "${layernorm_type}" \\
            --trimul-kernel "${trimul_kernel}" \\
            --triatt-kernel "${triatt_kernel}" \\
            --enable-cache ${enable_cache} \\
            --enable-fusion ${enable_fusion} \\
            --enable-tf32 ${enable_tf32} \\
            --deterministic ${deterministic} \\
            --need-atom-confidence ${need_atom_conf} \\
            --use-tfg-guidance ${use_tfg} \\
            ${tfg_rigid_flags} \\
            --kernel-mode "${kernel_mode}" \\
            --low-memory ${low_memory} \\
            --numeric-mode "${numeric_mode}" \\
            --cp-size ${cp_size} \\
            --manifest-out opendde_run_manifest.json \\
            2>&1 | tee opendde_complex.log
    fi

    first_cif="\$(find predictions/ -type f -name '*.cif' | head -n 1 || true)"
    if [ -z "\$first_cif" ]; then
        echo "[OPENDDE-COMPLEX] ERROR: OpenDDE v2 returned without producing any CIF output" | tee -a opendde_complex.log
        if [ -d predictions/ERR ]; then
            find predictions/ERR -type f | head -20 | tee -a opendde_complex.log || true
        fi
        exit 86
    fi

    python3 "${params.code_root}/scripts/lib/cf_af3_common.py" \\
        --inspect-roles predictions/ \\
        --dialect "${use_cf_cuda ? 'colabfold_cuda_af3_v1' : 'pytorch_af3'}" \\
        --require-coordinates \\
        --label OPENDDE-COMPLEX \\
        2>&1 | tee -a opendde_complex.log

    mkdir -p original
    cp -a predictions/. original/
    cp -a "\$OPENDDE_INPUT_JSON" original/opendde_input.json
    cp -a opendde_run_manifest.json original/opendde_run_manifest.json

    python3 "${params.code_root}/scripts/prepare_opendde_msa.py" \\
        --write-publication \\
        --predictions-root predictions \\
        --producer-sample-base64 '${producerSampleBase64}' \\
        --publication-dir producer_publication \\
        --published-structure-root '${params.containsKey('plr_validator_suite_active') && params.plr_validator_suite_active == true ? 'validation/opendde_v2/' + input_sample.candidate_id : 'pdb_files/predictions'}' \\
        --run-manifest opendde_run_manifest.json \\
        ${cf_pub_flags} \\
        --output producer_candidates.json
    find predictions/ -type f \\( -name "*.cif" -o -name "*confidence*.json" \\) | head -20 || true
    """
}
// -----------------------------------------------------------------------------
// OPENDDE PREDICT BATCH — Single-container cf-af3 --serve multi-entry folding
// -----------------------------------------------------------------------------

process OpenDDEPredictBatch {
    label 'OpenDDE'
    label 'gpu'
    publishDir "${params.out_dir}/run/opendde", mode: 'copy', pattern: "*.log"
    publishDir "${params.out_dir}/run/opendde", mode: 'copy', pattern: "opendde_run_manifest.json"
    publishDir "${params.out_dir}/run/opendde/tasks", mode: 'copy', pattern: "task_manifests/*/opendde_run_manifest.json", saveAs: { filename -> filename.substring('task_manifests/'.length()) }
    publishDir "${params.out_dir}/run/opendde/original", mode: 'copy', pattern: "original/**", saveAs: { filename -> filename.substring('original/'.length()) }
    publishDir "${params.out_dir}/run/opendde/producer", mode: 'copy', pattern: "producer_publication/**/*.json", saveAs: { filename -> filename.substring('producer_publication/'.length()) }
    publishDir "${params.out_dir}/msa", mode: 'copy', pattern: "msa_prepared/msa_report.json", saveAs: { ignoredFilename -> "opendde_msa_report.json" }
    publishDir "${params.out_dir}/msa/opendde_tasks", mode: 'copy', pattern: "task_msa_reports/*_msa_report.json", saveAs: { filename -> filename.substring('task_msa_reports/'.length()) }
    publishDir "${params.out_dir}/pdb_files/predictions", mode: 'copy', pattern: "structure_publication/**", saveAs: { filename -> filename.substring('structure_publication/'.length()) }

    input:
    tuple val(batch_entries), path(prepared_msa)

    output:
    tuple val(batch_entries), path("entries"), emit: batch_entries_out
    path "producer_publication/**/*.json", emit: producer_publication
    path "structure_publication/**/*.{cif,pdb,json}", emit: publication_files
    path "original/**", emit: original_outputs, optional: true
    path "opendde_run_manifest.json", emit: run_manifest
    path "predictions/**/*confidence*.json", emit: confidence, optional: true
    path "predictions/**/*full_data*.json", emit: full_confidence, optional: true
    path "msa_prepared/msa_report.json", emit: msa_report, optional: true
    path "task_manifests/*/opendde_run_manifest.json", emit: task_manifests, optional: true
    path "task_msa_reports/*_msa_report.json", emit: task_msa_reports, optional: true
    path "*.log", emit: logs, optional: true

    script:
    def checkpoint = validateOpenDDECheckpoint(params.get('opendde_checkpoint', 'opendde_v2'))
    def seeds = (params.get('opendde_seeds', null) != null ? params.opendde_seeds : '101').toString()
    def n_sample = params.get('opendde_n_sample', 5) ?: 5
    def n_step = params.get('opendde_n_step', 200) ?: 200
    def n_cycle = params.get('opendde_n_cycle', 10) ?: 10
    def dtype = (params.get('opendde_dtype', 'bf16') ?: 'bf16').toString()
    def need_atom_conf = resolveOpenDDEBool(params, 'opendde_need_atom_confidence', true)
    def msa_backend = (params.get('opendde_msa_backend', 'auto') ?: 'auto').toString().trim().toLowerCase()
    if (msa_backend == 'local') {
        throw new IllegalArgumentException('OpenDDE local MSA search is disabled; use Neurosnap or ColabFold API controller preparation')
    }
    def use_msa = resolveOpenDDEBool(params, 'opendde_use_msa', true) && msa_backend != 'none'
    def use_template = resolveOpenDDEBool(params, 'opendde_use_template', false)
    def use_rna_msa = resolveOpenDDEBool(params, 'opendde_use_rna_msa', false)
    def msa_cache_only_flag = resolveOpenDDEBool(params, 'msa_cache_only', false) ? '--cache-only' : ''
    def preparedSha = (params.get('opendde_prepared_msa_sha256', '') ?: '').toString()
    def batchEntriesBase64 = groovy.json.JsonOutput.toJson(batch_entries).getBytes('UTF-8').encodeBase64().toString()
    def cf_pub_flags = '--producer-dialect colabfold_cuda_af3_v1 --producer-runtime-commit b3b5187eb624132aa8ab1593cad1dd4793c9d7d9 --runtime-backend colabfold_cuda --fp8-enabled true'

    """
    #!/bin/bash
    set -euo pipefail

    export PYTHONNOUSERSITE=1
    export PIP_NO_USER=1
    mkdir -p predictions entries producer_publication structure_publication original task_manifests task_msa_reports

    if ! command -v python3 &> /dev/null; then
        echo "[OPENDDE-BATCH] ERROR: python3 not found in container image"
        exit 127
    fi

    python3 - << 'PY'
import base64
import json
import sys
from pathlib import Path

sys.path.insert(0, "${params.code_root}/scripts")
from prepare_opendde_msa import build_native_opendde_input, parse_seeds

entries = json.loads(base64.b64decode("${batchEntriesBase64}").decode("utf-8"))
Path("batch_entries.json").write_text(json.dumps(entries, indent=2), encoding="utf-8")
payload = build_native_opendde_input(
    seeds=parse_seeds("${seeds}"),
    sequences=[(row["sequence_name"], row["sequence"]) for row in entries],
)
Path("input.json").write_text(json.dumps(payload, indent=2), encoding="utf-8")
print(f"[OPENDDE-BATCH] Prepared single-container batch with {len(entries)} sequence(s)")
PY

    OPENDDE_INPUT_JSON="input.json"
    if [ "${use_msa}" = "true" ] || [ "${use_template}" = "true" ] || [ "${use_rna_msa}" = "true" ]; then
        OPENDDE_MSA_CACHE_DIR="${params.msa_cache_dir}"
        if [ -z "\$OPENDDE_MSA_CACHE_DIR" ] || ! mkdir -p "\$OPENDDE_MSA_CACHE_DIR/.locks" 2>/dev/null; then
            OPENDDE_MSA_CACHE_DIR="\$PWD/msa_prepared/cache"
            mkdir -p "\$OPENDDE_MSA_CACHE_DIR"
        fi
        python3 "${params.code_root}/scripts/prepare_opendde_msa.py" \\
            ${use_msa && prepared_msa ? '--prepared-inputs ' + '"' + prepared_msa + '" --prepared-sha256 "' + preparedSha + '"' : ''} \\
            --input_json "\$OPENDDE_INPUT_JSON" \\
            --output_json prepared_input.json \\
            --out_dir msa_prepared \\
            --report_json msa_prepared/msa_report.json \\
            --backend "${use_msa ? msa_backend : 'none'}" \\
            --use-template ${use_template} \\
            --use-rna-msa ${use_rna_msa} \\
            --colabfold-api-host "${params.colabfold_api_host ?: 'https://api.colabfold.com'}" \\
            --cache-dir "\$OPENDDE_MSA_CACHE_DIR" \\
            ${msa_cache_only_flag} \\
            2>&1 | tee opendde_msa_prep_batch.log
        OPENDDE_INPUT_JSON="prepared_input.json"
    fi

    echo "[OPENDDE-BATCH] Running batched OpenDDE v2 prediction via colabfold-cuda (cf-af3 --serve single-GPU)..."
    python3 "${params.code_root}/scripts/run_cf_opendde_adapter.py" \\
        --cf-weights-dir /cf_weights \\
        --ccd /opendde_weights/common/components.cif \\
        --work-dir "\$PWD/.cf_opendde_work" \\
        --checkpoint "${checkpoint}" \\
        --input "\$OPENDDE_INPUT_JSON" \\
        --out-dir predictions/ \\
        --seeds "${seeds}" \\
        --sample ${n_sample} \\
        --step ${n_step} \\
        --cycle ${n_cycle} \\
        --dtype "${dtype}" \\
        --use-msa ${use_msa} \\
        --use-template ${use_template} \\
        --use-rna-msa ${use_rna_msa} \\
        --cp-size 1 \\
        --manifest-out opendde_run_manifest.json \\
        2>&1 | tee opendde_predict_batch.log

    cp -a predictions/. original/
    cp -a "\$OPENDDE_INPUT_JSON" original/opendde_input.json
    cp -a opendde_run_manifest.json original/opendde_run_manifest.json

    python3 - << 'PY'
import base64
import json
import re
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
need_atom_conf = "${need_atom_conf}" == "true"
msa_report_path = Path("msa_prepared/msa_report.json")

for idx, entry in enumerate(entries):
    seq_name = str(entry["sequence_name"])
    safe_name = re.sub(r"[^A-Za-z0-9._-]+", "_", seq_name)
    src_dir = predictions_root / seq_name
    if not src_dir.is_dir():
        raise SystemExit(f"[OPENDDE-BATCH] Missing predictions directory for entry {seq_name}: {src_dir}")
    role_inv = inspect_af3_predictions_roles(src_dir, dialect=DIALECT_AF3)
    if not role_inv["coordinate_paths"]:
        raise SystemExit(f"[OPENDDE-BATCH] Entry {seq_name} produced no CIF output")
    if need_atom_conf and not role_inv["full_detail_paths"]:
        print(
            f"[OPENDDE-BATCH] WARNING: Entry {seq_name} produced no full-detail confidence JSON "
            f"(coordinates={role_inv['counts']['coordinates']}, summary={role_inv['counts']['summary']}, full_detail=0); "
            "continuing with available roles",
            flush=True,
        )

    task_manifest_dir = Path("task_manifests") / safe_name
    task_manifest_dir.mkdir(parents=True, exist_ok=True)
    shutil.copy2("opendde_run_manifest.json", task_manifest_dir / "opendde_run_manifest.json")
    if msa_report_path.is_file():
        shutil.copy2(msa_report_path, Path("task_msa_reports") / f"{safe_name}_msa_report.json")

    entry_dir = Path("entries") / f"entry_{idx}"
    entry_preds = entry_dir / "predictions" / seq_name
    shutil.copytree(src_dir, entry_preds, symlinks=False)

    meta_b64 = base64.b64encode(json.dumps(entry["producer_meta"]).encode("utf-8")).decode("ascii")
    cmd = [
        sys.executable,
        "${params.code_root}/scripts/prepare_opendde_msa.py",
        "--write-publication",
        "--predictions-root", str(entry_dir / "predictions"),
        "--sequence-metadata-base64", meta_b64,
        "--publication-dir", "producer_publication",
        "--published-structure-root", "pdb_files/predictions",
        "--run-manifest", "opendde_run_manifest.json",
        *pub_flags,
        "--output", str(entry_dir / "producer_candidates.json"),
    ]
    subprocess.run(cmd, check=True)
PY
    """
}


// -----------------------------------------------------------------------------
// OPENDDE FROM COMPLEX BATCH — Single-container cf-af3 --serve complex batch
// -----------------------------------------------------------------------------

process OpenDDEFromComplexBatch {
    label 'OpenDDE'
    label 'gpu'
    publishDir "${params.out_dir}/run/opendde_complex", mode: 'copy', pattern: "*.log"
    publishDir "${params.out_dir}/run/opendde_complex", mode: 'copy', pattern: "opendde_run_manifest.json"
    publishDir "${params.out_dir}/run/opendde_complex/tasks", mode: 'copy', pattern: "task_manifests/*/opendde_run_manifest.json", saveAs: { filename -> filename.substring('task_manifests/'.length()) }
    publishDir "${params.out_dir}/run/opendde_complex/original", mode: 'copy', pattern: "original/**", saveAs: { filename -> filename.substring('original/'.length()) }
    publishDir "${params.out_dir}/run/opendde/producer", mode: 'copy', pattern: "producer_publication/**/*.json", saveAs: { filename -> filename.substring('producer_publication/'.length()) }
    publishDir "${params.out_dir}/msa", mode: 'copy', pattern: "msa_prepared/msa_report.json", saveAs: { ignoredFilename -> 'opendde_complex_msa_report.json' }
    publishDir "${params.out_dir}/msa/opendde_complex_tasks", mode: 'copy', pattern: "task_msa_reports/*_msa_report.json", saveAs: { filename -> filename.substring('task_msa_reports/'.length()) }
    publishDir "${params.out_dir}/pdb_files/predictions", mode: 'copy', pattern: "structure_publication/**", saveAs: { filename -> filename.substring('structure_publication/'.length()) }

    input:
    tuple val(batch_samples), path(complex_jsons, stageAs: 'inputs/complex??.json'), path(prepared_msa)

    output:
    tuple val(batch_samples), path("entries"), emit: batch_entries_out
    path "producer_publication/**/*.json", emit: producer_publication
    path "structure_publication/**/*.{cif,pdb,json}", emit: publication_files
    path "original/**", emit: original_outputs, optional: true
    path "opendde_run_manifest.json", emit: run_manifest
    path "predictions/**/*.cif", emit: raw_structures
    path "predictions/**/*confidence*.json", emit: confidence, optional: true
    path "predictions/**/*full_data*.json", emit: full_confidence, optional: true
    path "msa_prepared/msa_report.json", emit: msa_report, optional: true
    path "task_manifests/*/opendde_run_manifest.json", emit: task_manifests, optional: true
    path "task_msa_reports/*_msa_report.json", emit: task_msa_reports, optional: true
    path "*.log", emit: logs, optional: true

    script:
    def checkpoint = validateOpenDDECheckpoint(params.get('opendde_checkpoint', 'opendde_v2'))
    def seeds = (params.get('opendde_seeds', null) != null ? params.opendde_seeds : '101').toString()
    def n_sample = params.get('opendde_n_sample', 5) ?: 5
    def n_step = params.get('opendde_n_step', 200) ?: 200
    def n_cycle = params.get('opendde_n_cycle', 10) ?: 10
    def dtype = (params.get('opendde_dtype', 'bf16') ?: 'bf16').toString()
    def need_atom_conf = resolveOpenDDEBool(params, 'opendde_need_atom_confidence', true)
    def msa_backend = (params.get('opendde_msa_backend', 'auto') ?: 'auto').toString().trim().toLowerCase()
    if (msa_backend == 'local') {
        throw new IllegalArgumentException('OpenDDE local MSA search is disabled; use Neurosnap or ColabFold API controller preparation')
    }
    def use_msa = resolveOpenDDEBool(params, 'opendde_use_msa', true) && msa_backend != 'none'
    def use_template = resolveOpenDDEBool(params, 'opendde_use_template', false)
    def use_rna_msa = resolveOpenDDEBool(params, 'opendde_use_rna_msa', false)
    def msa_cache_only_flag = resolveOpenDDEBool(params, 'msa_cache_only', false) ? '--cache-only' : ''
    def preparedSha = (params.get('opendde_prepared_msa_sha256', '') ?: '').toString()
    def jsonFiles = complex_jsons instanceof Collection ? complex_jsons as List : [complex_jsons]
    def batchPayload = (0..<batch_samples.size()).collect { idx ->
        [sample: batch_samples[idx].toString(), json_path: jsonFiles[idx].toString()]
    }
    def batchPayloadBase64 = groovy.json.JsonOutput.toJson(batchPayload).getBytes('UTF-8').encodeBase64().toString()
    def cf_pub_flags = '--producer-dialect colabfold_cuda_af3_v1 --producer-runtime-commit b3b5187eb624132aa8ab1593cad1dd4793c9d7d9 --runtime-backend colabfold_cuda --fp8-enabled true'

    """
    #!/bin/bash
    set -euo pipefail

    export PYTHONNOUSERSITE=1
    export PIP_NO_USER=1
    mkdir -p predictions entries producer_publication structure_publication original task_manifests task_msa_reports

    if ! command -v python3 &> /dev/null; then
        echo "[OPENDDE-COMPLEX-BATCH] ERROR: python3 not found in container image"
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
            raise SystemExit(f"[OPENDDE-COMPLEX-BATCH] Invalid or duplicate task name in complex batch: {tname!r}")
        seen_names.add(tname)
        task_names.append(tname)
        merged_tasks.append(task)
    manifest.append({"index": idx, "sample": item["sample"], "task_names": task_names})

Path("merged_input.json").write_text(json.dumps(merged_tasks, indent=2), encoding="utf-8")
Path("batch_manifest.json").write_text(json.dumps(manifest, indent=2), encoding="utf-8")
print(f"[OPENDDE-COMPLEX-BATCH] Merged {len(merged_tasks)} OpenDDE v2 complex tasks across {len(manifest)} sample(s)")
PY

    OPENDDE_INPUT_JSON="merged_input.json"
    if [ "${use_msa}" = "true" ] || [ "${use_template}" = "true" ] || [ "${use_rna_msa}" = "true" ]; then
        OPENDDE_MSA_CACHE_DIR="${params.msa_cache_dir}"
        if [ -z "\$OPENDDE_MSA_CACHE_DIR" ] || ! mkdir -p "\$OPENDDE_MSA_CACHE_DIR/.locks" 2>/dev/null; then
            OPENDDE_MSA_CACHE_DIR="\$PWD/msa_prepared/cache"
            mkdir -p "\$OPENDDE_MSA_CACHE_DIR"
        fi
        python3 "${params.code_root}/scripts/prepare_opendde_msa.py" \\
            ${use_msa && prepared_msa ? '--prepared-inputs ' + '"' + prepared_msa + '" --prepared-sha256 "' + preparedSha + '"' : ''} \\
            --input_json "\$OPENDDE_INPUT_JSON" \\
            --output_json prepared_input.json \\
            --out_dir msa_prepared \\
            --report_json msa_prepared/msa_report.json \\
            --backend "${use_msa ? msa_backend : 'none'}" \\
            --use-template ${use_template} \\
            --use-rna-msa ${use_rna_msa} \\
            --colabfold-api-host "${params.colabfold_api_host ?: 'https://api.colabfold.com'}" \\
            --cache-dir "\$OPENDDE_MSA_CACHE_DIR" \\
            ${msa_cache_only_flag} \\
            2>&1 | tee opendde_msa_prep_batch.log
        OPENDDE_INPUT_JSON="prepared_input.json"
    fi

    echo "[OPENDDE-COMPLEX-BATCH] Running batched OpenDDE v2 complex prediction via colabfold-cuda (cf-af3 --serve single-GPU)..."
    python3 "${params.code_root}/scripts/run_cf_opendde_adapter.py" \\
        --cf-weights-dir /cf_weights \\
        --ccd /opendde_weights/common/components.cif \\
        --work-dir "\$PWD/.cf_opendde_work" \\
        --checkpoint "${checkpoint}" \\
        --input "\$OPENDDE_INPUT_JSON" \\
        --out-dir predictions/ \\
        --seeds "${seeds}" \\
        --sample ${n_sample} \\
        --step ${n_step} \\
        --cycle ${n_cycle} \\
        --dtype "${dtype}" \\
        --use-msa ${use_msa} \\
        --use-template ${use_template} \\
        --use-rna-msa ${use_rna_msa} \\
        --cp-size 1 \\
        --manifest-out opendde_run_manifest.json \\
        2>&1 | tee opendde_complex_batch.log

    cp -a predictions/. original/
    cp -a "\$OPENDDE_INPUT_JSON" original/opendde_input.json
    cp -a opendde_run_manifest.json original/opendde_run_manifest.json

    python3 - << 'PY'
import base64
import json
import re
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
need_atom_conf = "${need_atom_conf}" == "true"
msa_report_path = Path("msa_prepared/msa_report.json")

for item in manifest:
    idx = item["index"]
    sample = str(item["sample"])
    safe_sample = re.sub(r"[^A-Za-z0-9._-]+", "_", sample)
    entry_dir = Path("entries") / f"entry_{idx}"
    entry_preds_root = entry_dir / "predictions"
    entry_preds_root.mkdir(parents=True, exist_ok=True)
    for tname in item["task_names"]:
        src_dir = predictions_root / tname
        if not src_dir.is_dir():
            raise SystemExit(f"[OPENDDE-COMPLEX-BATCH] Missing predictions directory for task {tname}: {src_dir}")
        shutil.copytree(src_dir, entry_preds_root / tname, symlinks=False)
    role_inv = inspect_af3_predictions_roles(entry_preds_root, dialect=DIALECT_AF3)
    if not role_inv["coordinate_paths"]:
        raise SystemExit(f"[OPENDDE-COMPLEX-BATCH] Sample {sample} produced no CIF output")
    if need_atom_conf and not role_inv["full_detail_paths"]:
        print(
            f"[OPENDDE-COMPLEX-BATCH] WARNING: Sample {sample} produced no full-detail confidence JSON "
            f"(coordinates={role_inv['counts']['coordinates']}, summary={role_inv['counts']['summary']}, full_detail=0); "
            "continuing with available roles",
            flush=True,
        )

    task_manifest_dir = Path("task_manifests") / safe_sample
    task_manifest_dir.mkdir(parents=True, exist_ok=True)
    shutil.copy2("opendde_run_manifest.json", task_manifest_dir / "opendde_run_manifest.json")
    if msa_report_path.is_file():
        shutil.copy2(msa_report_path, Path("task_msa_reports") / f"{safe_sample}_msa_report.json")

    sample_b64 = base64.b64encode(sample.encode("utf-8")).decode("ascii")
    cmd = [
        sys.executable,
        "${params.code_root}/scripts/prepare_opendde_msa.py",
        "--write-publication",
        "--predictions-root", str(entry_preds_root),
        "--producer-sample-base64", sample_b64,
        "--publication-dir", "producer_publication",
        "--published-structure-root", "pdb_files/predictions",
        "--run-manifest", "opendde_run_manifest.json",
        *pub_flags,
        "--output", str(entry_dir / "producer_candidates.json"),
    ]
    subprocess.run(cmd, check=True)
PY
    """
}
