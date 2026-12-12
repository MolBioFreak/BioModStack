nextflow.enable.dsl = 2

// Ordinary redesign only; interface_context keeps its separate diagnostic leaf.
process RunLigandMPNNDesign {
    tag 'ligandmpnn-design'
    label 'gpu'
    stageInMode 'copy'
    errorStrategy 'terminate'
    maxRetries 0
    publishDir "${params.out_dir}", mode: 'copy', pattern: 'ligandmpnn_design'

    input:
    path request, stageAs: 'prepared_request.json'
    path source, stageAs: 'source/*'

    output:
    path 'ligandmpnn_design', emit: native_outputs

    script:
    def launcher = System.getenv('BMS_CONTAINER_EXECUTABLE') ?: 'apptainer'
    def image = System.getenv('BMS_SELECTED_IMAGE_FOUNDRY_SIF') ?: "${params.container_dir}/foundry.sif"
    def runner = "${params.code_root}/scripts/run_ligandmpnn_design.py"
    def jitHelper = "${params.code_root}/scripts/lib/jit_cache.py"
    def jitCacheRoot = params.jit_cache_root ?: "${params.cache_root}/jit"
    """
    set -euo pipefail
    mkdir -p '${jitCacheRoot}/nv_compute_cache'
    '${launcher}' exec --nv --no-home --env CUDA_VISIBLE_DEVICES=${params.gpu_id} \
      --env BMS_JIT_CACHE_ROOT=/cache/jit \
      --env CUDA_CACHE_PATH=/cache/jit/nv_compute_cache \
      --env CUDA_CACHE_MAXSIZE=2147483648 \
      --env CUDA_MODULE_LOADING=LAZY \
      --bind '${jitCacheRoot}:/cache/jit:rw' \
      --bind "\$PWD:\$PWD" \
      --bind '${jitHelper}:/probe/jit_cache.py:ro' \
      --bind '${runner}:/probe/run_ligandmpnn_design.py' \
      '${image}' python /probe/run_ligandmpnn_design.py \
      --request '${request}' --input '${source}' --output ligandmpnn_design
    """
}
