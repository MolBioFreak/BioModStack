nextflow.enable.dsl=2

process MD_GROMACS_REPLICA {
    tag "gromacs-replica:${replica_index}"
    label 'MolecularDynamicsGromacs'
    // Native output already belongs to the durable attempt. Publish metadata only;
    // the artifacts channel is a task-local reference, never another payload tree.
    publishDir "${params.out_dir}/replicas/replica_${replica_index}", mode: 'copy', overwrite: true, pattern: '*_manifest.json'
    stageInMode 'symlink'

    input:
    tuple val(replica_index), path(normalized_config), path(preparation_bundle)

    output:
    path "gromacs_replica_${replica_index}_manifest.json", emit: manifest
    path "replica_${replica_index}", emit: artifacts

    script:
    def run_output = params.md_resume_output_dir ?: "${params.out_dir}/native"
    def resume_checkpoint = params.md_resume_checkpoint ?: ""
    def resume_sha256 = params.md_resume_checkpoint_sha256 ?: ""
    def resume_arg = resume_checkpoint ? "--resume-checkpoint '${resume_checkpoint}'" : ""
    """
    export BMS_FEATURE_MOLECULAR_DYNAMICS="\${BMS_FEATURE_MOLECULAR_DYNAMICS:-0}"
    export CUDA_VISIBLE_DEVICES="${params.gpu_id}"
    export PYTHONPATH="${params.code_root}:\${PYTHONPATH:-}"
    runtime_gpu_offload="\$(python3 - '${normalized_config}' '${preparation_bundle}' <<'PY'
import json
import sys
from pathlib import Path
config = json.loads(Path(sys.argv[1]).read_text())
requested = config['execution']['gpu_offload']
manifest_path = Path(sys.argv[2]) / 'preparation_manifest.json'
if manifest_path.is_file() and requested == 'full':
    manifest = json.loads(manifest_path.read_text())
    print(manifest.get('preparation', {}).get('gromacs_gpu_offload') or 'full_forces')
else:
    print(requested)
PY
    )"
    python3 -m scripts.bms_md.cli validate \
      --config ${normalized_config} \
      --gpu-id 0 \
      --scheduler-gpu-id "${params.gpu_id}" \
      --gpu-offload "\${runtime_gpu_offload}" \
      --output runtime_config.json
    engine_runtime_sha256="\$(python3 -c 'import json,sys; print(json.load(open(sys.argv[1]))["engine_runtime"]["sif_sha256"])' runtime_config.json)"
    printf '%s  %s\n' "\${engine_runtime_sha256}" '/opt/bms-md-engine-runtime.sif' | sha256sum --check --strict
    if [ -n "${resume_checkpoint}" ]; then
      printf '%s  %s\n' "${resume_sha256}" "${resume_checkpoint}" | sha256sum --check --strict
    fi
    set +e
    rm -f '${run_output}/md-checkpoint-receipt.json' '${run_output}/.bms-pause-boundary.json'
    runner_pid=""
    stop_for_pause() {
      trap - TERM INT
      if [ -n "\${runner_pid}" ]; then
        kill -TERM "\${runner_pid}" 2>/dev/null || true
        wait "\${runner_pid}" || true
      fi
      exit 143
    }
    trap stop_for_pause TERM INT
    python3 -m scripts.bms_md.checkpointing_runner \
      --config runtime_config.json \
      --output-dir '${run_output}' \
      -- \
      python3 -m scripts.bms_md.cli run \
      --config runtime_config.json \
      --output-dir '${run_output}' \
      --replica-index ${replica_index} \
      --preparation-bundle ${preparation_bundle} \
      ${resume_arg} &
    runner_pid="\$!"
    wait "\${runner_pid}"
    run_status="\$?"
    trap - TERM INT
    if [ "\${run_status}" -ne 0 ]; then
      exit "\${run_status}"
    fi
    retained_output="\$(python3 -c 'from pathlib import Path; import sys; from scripts.bms_md.aggregate_children import durable_run_output; print(durable_run_output(Path(sys.argv[1]), Path(sys.argv[2])))' '${run_output}' '${params.out_dir}')"
    if [ ! -e replica_${replica_index} ]; then
      ln -s "\${retained_output}" replica_${replica_index}
    fi
    cp replica_${replica_index}/manifest.json gromacs_replica_${replica_index}_manifest.json
    """
}
