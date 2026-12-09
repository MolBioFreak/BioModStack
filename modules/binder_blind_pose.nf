// Optional, selected-candidate blind pose leaf. Candidate PDBs are sequence
// sources only; the native runner receives components.json, never the PDBs.
// Closed outputs retain independent names; cache hits republish too.
def binderblindposePublishMode(workDir, outputDir) {
    def destination = file(outputDir).toAbsolutePath()
    while (!java.nio.file.Files.exists(destination)) destination = destination.parent
    java.nio.file.Files.getFileStore(workDir) == java.nio.file.Files.getFileStore(destination) ? 'link' : 'copy'
}

process BinderBlindPoseESMFold2 {
    label 'ESMFold2'
    label 'gpu'
    stageInMode 'symlink'
    publishDir "${params.out_dir}", mode: "${binderblindposePublishMode(workflow.workDir, params.out_dir)}", pattern: 'blind_pose_results'

    input:
    path selection_manifest
    path candidate_pdbs
    path target_pdb

    output:
    path 'blind_pose_results', emit: results

    script:
    def codeRoot = params.code_root ?: workflow.projectDir
    def variant = params.esmfold2_validation_variant ?: params.esmf_model_variant ?: 'fast'
    def modelId = params.esmf_model_id_or_path ?: ''
    def loops = params.esmfold2_validation_num_loops ?: params.esmf_num_loops ?: 1
    def steps = params.esmfold2_validation_num_sampling_steps ?: params.esmf_num_sampling_steps ?: 25
    def samples = params.esmfold2_validation_num_diffusion_samples ?: params.esmf_num_diffusion_samples ?: 1
    def seedArg = params.containsKey('esmf_seed') && params.esmf_seed != null ? "--seed ${params.esmf_seed}" : ''
    def cfRawFlag = (params.containsKey('use_colabfold_cuda_esmfold2') && params.use_colabfold_cuda_esmfold2 != null)
        ? params.use_colabfold_cuda_esmfold2
        : params.use_colabfold_cuda
    def useColabfoldCuda = (cfRawFlag == true || cfRawFlag?.toString()?.trim()?.toLowerCase() in ['true', '1', 'yes', 'on'])
    def esmfold2GpuCount = (params.get('esmfold2_gpu_count') ?: 1) as Integer
    def cfArgs = useColabfoldCuda
        ? "--use-colabfold-cuda --cf-weights-dir /cf_weights --cf-ccd /protenix_weights/common/components.cif --gpu-count ${esmfold2GpuCount}"
        : ''
    """
    set -euo pipefail
    mkdir -p staged_candidates
    python3 - ${candidate_pdbs} <<'PY'
import errno
import os
import shutil
import sys
from pathlib import Path
root = Path('staged_candidates')
root.mkdir(exist_ok=True)
for value in sys.argv[1:]:
    source = Path(value).resolve(strict=True)
    target = root / Path(value).name
    try:
        os.link(source, target)
    except OSError as exc:
        if exc.errno != errno.EXDEV:
            raise
        shutil.copyfile(source, target)
PY

    python3 ${codeRoot}/scripts/run_binder_blind_pose.py \\
        --selection-manifest ${selection_manifest} \\
        --candidate-dir staged_candidates \\
        --target-pdb ${target_pdb} \\
        --output-dir blind_pose_results \\
        --model-variant '${variant}' \\
        --model-id-or-path '${modelId}' \\
        --num-loops ${loops} \\
        --num-sampling-steps ${steps} \\
        --num-diffusion-samples ${samples} \\
        ${seedArg} ${cfArgs} --device cuda
    """
}
