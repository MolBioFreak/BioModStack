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
    """
    set -euo pipefail
    '${launcher}' exec --no-home --nv       --env CUDA_DEVICE_ORDER=PCI_BUS_ID       --env CUDA_VISIBLE_DEVICES=${gpuId}       --bind "\$PWD:\$PWD"       --bind '${runner}:/probe/run_frustratometer.py:ro'       --bind '${library}:/probe/lib:ro'       '${image}' /opt/venv/bin/python /probe/run_frustratometer.py       --request ${request} --input ${source} --out .       --accelerator gpu --devices 1 --num-workers 0
    """
}
