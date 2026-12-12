nextflow.enable.dsl = 2

process RunPyTorchFrustratometer {
    tag 'pytorch-frustratometer'
    label 'gpu'
    stageInMode 'copy'
    errorStrategy 'terminate'
    maxRetries 0
    publishDir "${params.out_dir}", mode: 'copy', pattern: 'pytorch_frustratometer'

    input:
    path request, stageAs: 'prepared_request.json'
    path source, stageAs: 'source/*'

    output:
    path 'pytorch_frustratometer', emit: native_outputs

    script:
    def image = System.getenv('BMS_SELECTED_IMAGE_PYTORCH_FRUSTRATOMETER_SIF') ?: params.pytorch_frustratometer_container_path ?: System.getenv('BMS_RUNTIME_IMAGE_PYTORCH_FRUSTRATOMETER_SIF') ?: "${params.container_dir}/pytorch_frustratometer.sif"
    def launcher = System.getenv('BMS_CONTAINER_EXECUTABLE') ?: 'apptainer'
    def gpuId = params.gpu_id != null ? params.gpu_id.toString() : '0'
    def runner = "${params.code_root}/scripts/run_frustratometer.py"
    def library = "${params.code_root}/scripts/lib"
    def jitCacheRoot = params.jit_cache_root ?: "${params.cache_root}/jit"
    """
    set -euo pipefail
    mkdir -p '${jitCacheRoot}/nv_compute_cache'
    '${launcher}' exec --no-home --nv       --env CUDA_DEVICE_ORDER=PCI_BUS_ID       --env CUDA_VISIBLE_DEVICES=${gpuId}       --env BMS_JIT_CACHE_ROOT=/cache/jit       --env CUDA_CACHE_PATH=/cache/jit/nv_compute_cache       --env CUDA_CACHE_MAXSIZE=2147483648       --env CUDA_MODULE_LOADING=LAZY       --bind '${jitCacheRoot}:/cache/jit:rw'       --bind "\$PWD:\$PWD"       --bind '${runner}:/probe/run_frustratometer.py:ro'       --bind '${library}:/probe/lib:ro'       '${image}' /opt/venv/bin/python /probe/run_frustratometer.py       --request ${request} --input ${source} --out .       --accelerator gpu --devices 1 --num-workers 0
    """
}

process RunPyTorchFrustratometerCandidate {
    tag "pytorch-frustratometer:${candidate_meta.candidate_id}"
    label 'gpu'
    stageInMode 'copy'
    errorStrategy 'terminate'
    maxRetries 0
    publishDir "${params.out_dir}/frustratometer_candidates/${candidate_meta.candidate_id}", mode: 'copy', pattern: 'pytorch_frustratometer'

    input:
    tuple val(candidate_meta), path(request, stageAs: 'prepared_request.json'), path(source, stageAs: 'source/*')

    output:
    tuple val(candidate_meta), path('pytorch_frustratometer'), path('candidate_receipt.json'), emit: candidate_outputs

    script:
    def image = System.getenv('BMS_SELECTED_IMAGE_PYTORCH_FRUSTRATOMETER_SIF') ?: params.pytorch_frustratometer_container_path ?: System.getenv('BMS_RUNTIME_IMAGE_PYTORCH_FRUSTRATOMETER_SIF') ?: "${params.container_dir}/pytorch_frustratometer.sif"
    def launcher = System.getenv('BMS_CONTAINER_EXECUTABLE') ?: System.getenv('BMS_APPTAINER_BIN') ?: 'apptainer'
    def runner = "${params.code_root}/scripts/run_frustratometer.py"
    def library = "${params.code_root}/scripts/lib"
    def gpuId = params.gpu_id != null ? params.gpu_id.toString() : '0'
    def metaBase64 = groovy.json.JsonOutput.toJson(candidate_meta).getBytes('UTF-8').encodeBase64().toString()
    def jitCacheRoot = params.jit_cache_root ?: "${params.cache_root}/jit"
    """
    set -euo pipefail
    mkdir -p '${jitCacheRoot}/nv_compute_cache'
    '${launcher}' exec --no-home --nv --env CUDA_DEVICE_ORDER=PCI_BUS_ID --env CUDA_VISIBLE_DEVICES=${gpuId} --env BMS_JIT_CACHE_ROOT=/cache/jit --env CUDA_CACHE_PATH=/cache/jit/nv_compute_cache --env CUDA_CACHE_MAXSIZE=2147483648 --env CUDA_MODULE_LOADING=LAZY --bind '${jitCacheRoot}:/cache/jit:rw' --bind "\$PWD:\$PWD" --bind '${runner}:/probe/run_frustratometer.py:ro' --bind '${library}:/probe/lib:ro' '${image}' /opt/venv/bin/python /probe/run_frustratometer.py --request ${request} --input ${source} --out . --accelerator gpu --devices 1 --num-workers 0
    '${params.api_python}' '${params.code_root}/scripts/run_frustratometer_parent_fanout.py' --mode candidate-receipt --meta-base64 '${metaBase64}' --output-dir pytorch_frustratometer --receipt-out candidate_receipt.json
    """
}

process RunPyTorchFrustratometerBatch {
    tag 'pytorch-frustratometer-batch'
    label 'gpu'
    stageInMode 'copy'
    errorStrategy 'terminate'
    maxRetries 0
    publishDir "${params.out_dir}", mode: 'copy', pattern: 'frustratometer_candidates/*'

    input:
    tuple path(batch_manifest, stageAs: 'batch_manifest.json'), path(items_dir, stageAs: 'items')

    output:
    path 'frustratometer_candidates/*', emit: candidate_outputs
    path 'candidate_receipts/*.json', emit: candidate_receipts
    path 'batch_receipt.json', emit: batch_receipt

    script:
    def image = System.getenv('BMS_SELECTED_IMAGE_PYTORCH_FRUSTRATOMETER_SIF') ?: params.pytorch_frustratometer_container_path ?: System.getenv('BMS_RUNTIME_IMAGE_PYTORCH_FRUSTRATOMETER_SIF') ?: "${params.container_dir}/pytorch_frustratometer.sif"
    def launcher = System.getenv('BMS_CONTAINER_EXECUTABLE') ?: System.getenv('BMS_APPTAINER_BIN') ?: 'apptainer'
    def gpuId = params.gpu_id != null ? params.gpu_id.toString() : '0'
    def runner = "${params.code_root}/scripts/run_frustratometer.py"
    def library = "${params.code_root}/scripts/lib"
    def jitCacheRoot = params.jit_cache_root ?: "${params.cache_root}/jit"
    """
    set -euo pipefail
    mkdir -p '${jitCacheRoot}/nv_compute_cache'
    '${launcher}' exec --no-home --nv --env CUDA_DEVICE_ORDER=PCI_BUS_ID --env CUDA_VISIBLE_DEVICES=${gpuId} --env BMS_JIT_CACHE_ROOT=/cache/jit --env CUDA_CACHE_PATH=/cache/jit/nv_compute_cache --env CUDA_CACHE_MAXSIZE=2147483648 --env CUDA_MODULE_LOADING=LAZY --bind '${jitCacheRoot}:/cache/jit:rw' --bind "\$PWD:\$PWD" --bind '${runner}:/probe/run_frustratometer.py:ro' --bind '${library}:/probe/lib:ro' '${image}' /opt/venv/bin/python /probe/run_frustratometer.py --batch-manifest batch_manifest.json --batch-receipt-out batch_receipt.json --accelerator gpu --devices 1 --num-workers 0
    """
}
