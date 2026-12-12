#!/usr/bin/env nextflow
nextflow.enable.dsl = 2

// =============================================================================
// Predict Target Complex - Boltz-2 protein-DNA/RNA complex prediction
// =============================================================================
// Optional upstream step for antibody design when only sequence data available.
// Predicts the target protein in complex with its cognate DNA/RNA.
// =============================================================================

process PredictTargetComplex {
    /*
     * Predict protein-DNA/RNA complex structure with Boltz-2.
     * 
     * Use case: When designing antibodies against proteins that form optimal
     * structures when bound to their cognate nucleic acid (e.g., transcription
     * factors like PAX6).
     * 
     * This is an OPTIONAL upstream step - if user provides a pre-computed
     * target PDB, this process is skipped entirely.
     */
    tag "${meta.id}"
    label 'Boltz'
    label 'gpu'
    
    publishDir "${params.out_dir}/target_complex", mode: 'copy', pattern: "*.pdb"
    publishDir "${params.out_dir}/target_complex", mode: 'copy', pattern: "*.json"
    publishDir "${params.out_dir}/target_complex", mode: 'copy', pattern: "*.log"
    
    input:
    tuple val(meta), val(protein_seq), val(dna_seq)
    
    output:
    tuple val(meta), path("target_complex.pdb"), emit: complex
    path "confidence.json", emit: confidence
    path "predict_complex.log", emit: log
    
    script:
    def dna_arg = dna_seq ? "--dna-seq '${dna_seq}'" : ""
    def msa_arg = params.target_msa_path ? "--msa-path '${params.target_msa_path}'" : (params.target_use_msa ? "--use-msa" : "")
    def cfRawFlag = (params.containsKey('use_colabfold_cuda_boltz2') && params.use_colabfold_cuda_boltz2 != null)
        ? params.use_colabfold_cuda_boltz2
        : params.use_colabfold_cuda
    def useColabfoldCuda = (cfRawFlag == true || cfRawFlag?.toString()?.trim()?.toLowerCase() in ['true', '1', 'yes', 'on'])
    def boltzGpuCount = (params.get('boltz_gpu_count') ?: 1) as Integer
    def recyclingSteps = (params.target_complex_recycling != null ? params.target_complex_recycling : 3)
    def samplingSteps = (params.target_complex_sampling != null ? params.target_complex_sampling : 50)
    
    """
    set -euo pipefail
    
    echo "=== Predicting Target Complex ===" | tee predict_complex.log
    echo "Protein sequence length: ${protein_seq.length()}" | tee -a predict_complex.log
    ${dna_seq ? "echo 'DNA sequence length: ${dna_seq.length()}' | tee -a predict_complex.log" : "echo 'No DNA sequence provided' | tee -a predict_complex.log"}
    
    # Generate YAML for Boltz-2
    python3 ${params.code_root}/scripts/prep_complex_yaml.py \\
        --protein-seq "${protein_seq}" \\
        ${dna_arg} \\
        ${msa_arg} \\
        --protein-id A \\
        --dna-id B \\
        --output complex.yaml \\
        2>&1 | tee -a predict_complex.log
    
    echo "YAML generated:" | tee -a predict_complex.log
    cat complex.yaml | tee -a predict_complex.log
    
    # Set up tmp directories
    mkdir -p tmp/cache tmp/config tmp/triton tmp/cueq_triton tmp/numba
    export XDG_CONFIG_HOME="\$PWD/tmp/config"
    export XDG_CACHE_HOME="\$PWD/tmp/cache"
    export CUEQ_TRITON_CACHE_DIR="\$PWD/tmp/cueq_triton"
    export HOME="\$PWD/tmp"
    _bms_jit_py=\$(command -v python3 || command -v python || true)
    if [ -n "\${_bms_jit_py}" ] && [ -f "${params.code_root}/scripts/lib/jit_cache.py" ]; then
        _bms_jit_exports=\$("\${_bms_jit_py}" "${params.code_root}/scripts/lib/jit_cache.py" --private-root "\$PWD/tmp" --keys TRITON_CACHE_DIR,NUMBA_CACHE_DIR,CUEQ_TRITON_CACHE_DIR --shell-exports || true)
        if [ -n "\${_bms_jit_exports}" ]; then eval "\${_bms_jit_exports}"; fi
    fi
    export NUMBA_CACHE_DIR="\${NUMBA_CACHE_DIR:-\$PWD/tmp/numba}"
    export TRITON_CACHE_DIR="\${TRITON_CACHE_DIR:-\$PWD/tmp/triton}"
    
    # Run Boltz-2 prediction
    if [ "${useColabfoldCuda}" = "true" ]; then
        echo "[PredictTargetComplex] Running via colabfold-cuda Boltz-2 adapter (gpus=${boltzGpuCount})..." | tee -a predict_complex.log
        python3 ${params.code_root}/scripts/run_cf_boltz2_adapter.py \\
            --yaml complex.yaml \\
            --output-dir boltz_results_complex/predictions \\
            --output_format pdb \\
            --recycling_steps ${recyclingSteps} \\
            --sampling_steps ${samplingSteps} \\
            --diffusion_samples 1 \\
            ${params.boltz_seed != null ? "--seed " + params.boltz_seed : ""} \\
            --gpu-count ${boltzGpuCount} \\
            --bundle /cf_weights/af3am-boltz2 \\
            --ccd /protenix_weights/common/components.cif \\
            2>&1 | tee -a predict_complex.log
    else
        python3 ${params.code_root}/scripts/run_boltz_wrapper.py predict \\
            ${params.boltz_seed != null ? "--seed " + params.boltz_seed : ""} \\
            complex.yaml \\
            --output_format pdb \\
            --recycling_steps ${recyclingSteps} \\
            --sampling_steps ${samplingSteps} \\
            --diffusion_samples 1 \\
            ${params.boltz_max_parallel_samples != null ? '--max_parallel_samples ' + params.boltz_max_parallel_samples : ''} \\
            --cache /boltzcache \\
            2>&1 | tee -a predict_complex.log
    fi
    
    # Extract output files
    if [ -f boltz_results_complex/predictions/complex/complex_model_0.pdb ]; then
        mv boltz_results_complex/predictions/complex/complex_model_0.pdb target_complex.pdb
        echo "Complex structure saved to target_complex.pdb" | tee -a predict_complex.log
    else
        echo "ERROR: Boltz output not found" | tee -a predict_complex.log
        exit 1
    fi
    
    # Extract confidence JSON
    if [ -f boltz_results_complex/predictions/complex/confidence_complex_model_0.json ]; then
        mv boltz_results_complex/predictions/complex/confidence_complex_model_0.json confidence.json
    elif [ -f boltz_results_complex/predictions/complex/complex_model_0_summary_confidences.json ]; then
        cp boltz_results_complex/predictions/complex/complex_model_0_summary_confidences.json confidence.json
    else
        echo "{}" > confidence.json
    fi
    
    echo "=== Complex Prediction Complete ===" | tee -a predict_complex.log
    """
}
