nextflow.enable.dsl = 2

def shellQuote(value) {
    String text = value == null ? '' : value.toString()
    return "'${text.replace("'", "'\"'\"'")}'"
}

// Closed outputs retain independent names; cache hits republish too.
def boltzcpexperimentalPublishMode(workDir, outputDir) {
    def destination = file(outputDir).toAbsolutePath()
    while (!java.nio.file.Files.exists(destination)) destination = destination.parent
    java.nio.file.Files.getFileStore(workDir) == java.nio.file.Files.getFileStore(destination) ? 'link' : 'copy'
}

process RunBoltzCPExperimental {
    maxForks 1  // Each invocation owns the entire reserved GPU group.
    label 'BoltzCP'
    label 'gpu'

    publishDir "${params.out_dir}/run/boltz_cp_experimental${variant ? "/${variant}" : ''}", mode: 'copy', pattern: '*.log'
    publishDir "${params.out_dir}/inputs/boltz_cp${variant ? "/${variant}" : ''}", mode: "${boltzcpexperimentalPublishMode(workflow.workDir, params.out_dir)}", pattern: 'staged_input/**', saveAs: { filename -> filename.replace('staged_input/', '') }
    publishDir "${params.out_dir}/processed/boltz_cp${variant ? "/${variant}" : ''}", mode: 'copy', pattern: 'cp_results/processed/**', saveAs: { filename -> filename.replace('cp_results/processed/', '') }

    input:
    tuple val(variant), path(input_config)

    output:
    tuple val(variant), path('cp_results'), emit: results_dir, optional: true
    path 'cp_results/processed', emit: processed_dir, optional: true
    path '*.log'

    script:
    def gpuIdsParam = params.get('bcp_gpu_ids', null)
    if (gpuIdsParam == null || gpuIdsParam.toString().trim() == '') {
        gpuIdsParam = params.get('gpu_id', '')
    }
    def gpuIds = (gpuIdsParam == null ? '' : gpuIdsParam.toString()).split(',').collect { it.trim() }.findAll { it }
    def nproc = gpuIds ? gpuIds.size() : 1
    def cpTopology = params.get('bcp_cp_topology', '2d').toString()
    def rawSizeCp = params.get('bcp_size_cp', 4)
    if (cpTopology == '1d' && (!(rawSizeCp.toString() ==~ /[1-9][0-9]*/) || new BigInteger(rawSizeCp.toString()) > 16)) {
        error("bcp_size_cp must be a positive integer up to 16 for 1d topology")
    }
    def sizeCp = (rawSizeCp ?: 4) as Integer
    def sizeDp = Math.max((int) (nproc / sizeCp), 1)
    def inputFormat = (params.bcp_input_format ?: 'config_files').toString()
    def outputFormat = (params.bcp_output_format ?: 'mmcif').toString()
    def writeFullPaeFlag = (params.bcp_write_full_pae?.toString()?.toLowerCase() in ['true', '1', 'yes', 'y', 'on']) ? '--write_full_pae' : ''
    def seedFlag = params.bcp_seed != null && params.bcp_seed.toString() != '' ? "--seed ${params.bcp_seed}" : ''
    def useMsa = params.boltz_use_msa?.toString()?.toLowerCase() in ['true', '1', 'yes', 'y', 'on']
    def msaProvider = (params.msa_provider ?: 'local').toString()
    def msaPreset = (params.msa_preset ?: 'fast').toString()
    def msaLocalDb = (params.msa_local_db ?: '').toString()
    def msaCacheDir = (params.msa_cache_dir ?: '').toString()
    def taskCpus = Math.max(1, (task.cpus ?: 32) as int)
    def msaThreads = Math.min((params.msa_threads ?: 32) as int, taskCpus)
    def msaUseGpu = !(params.msa_use_gpu?.toString()?.toLowerCase() in ['false', '0', 'no', 'off'])
    def colabfoldApiHost = (params.colabfold_api_host ?: 'https://api.colabfold.com').toString()
    def colabfoldApiMinInterval = params.colabfold_api_min_interval ?: 6
    def colabfoldApiPollInterval = params.colabfold_api_poll_interval ?: 6
    def msaMinDepthWarning = params.msa_min_depth_warning ?: 100
    def msaMinDepthFail = params.msa_min_depth_fail ?: 0
    def msaForceRefresh = params.msa_force_refresh?.toString()?.toLowerCase() in ['true', '1', 'yes', 'y', 'on']
    def msaCacheOnly = params.msa_cache_only?.toString()?.toLowerCase() in ['true', '1', 'yes', 'y', 'on']
    def inputConfigPath = shellQuote(input_config.toString())
    def repoPath = shellQuote(params.bcp_repo_path ?: '/opt/fold-cp')
    def quotedInputFormat = shellQuote(inputFormat)
    def quotedUseMsa = shellQuote(useMsa ? 'true' : 'false')
    def codeRoot = shellQuote(params.code_root ?: '')
    def quotedMsaProvider = shellQuote(msaProvider)
    def quotedMsaPreset = shellQuote(msaPreset)
    def quotedMsaLocalDb = shellQuote(msaLocalDb)
    def quotedMsaCacheDir = shellQuote(msaCacheDir)
    def quotedMsaUseGpu = shellQuote(msaUseGpu ? 'true' : 'false')
    def quotedColabfoldApiHost = shellQuote(colabfoldApiHost)
    def quotedMsaForceRefresh = shellQuote(msaForceRefresh ? 'true' : 'false')
    def quotedMsaCacheOnly = shellQuote(msaCacheOnly ? 'true' : 'false')
    def quotedMsaUseExpand = shellQuote(params.msa_use_expand != null ? params.msa_use_expand.toString() : '')
    def quotedMsaUseEnv = shellQuote(params.msa_use_env != null ? params.msa_use_env.toString() : '')
    def quotedMsaNumIterations = shellQuote(params.msa_num_iterations ?: '')
    def quotedMsaMinSeqId = shellQuote(params.msa_min_seq_id ?: '')
    def quotedMsaMinCoverage = shellQuote(params.msa_min_coverage ?: '')
    def quotedMsaTaxonList = shellQuote(params.msa_taxon_list ?: '')
    def quotedOutputFormat = shellQuote(outputFormat)
    """
    set -euo pipefail

    TASK_ROOT="\$PWD"
    REPO_PATH=${repoPath}
    SIZE_CP=${sizeCp}
    CP_TOPOLOGY=${shellQuote(cpTopology)}
    NPROC=${nproc}
    SIZE_DP=${sizeDp}
    INPUT_FORMAT=${quotedInputFormat}
    USE_MSA=${quotedUseMsa}
    CODE_ROOT=${codeRoot}
    MSA_PROVIDER=${quotedMsaProvider}
    MSA_PRESET=${quotedMsaPreset}
    MSA_LOCAL_DB=${quotedMsaLocalDb}
    MSA_CACHE_DIR=${quotedMsaCacheDir}
    MSA_THREADS=${msaThreads}
    MSA_USE_GPU=${quotedMsaUseGpu}
    COLABFOLD_API_HOST=${quotedColabfoldApiHost}
    COLABFOLD_API_MIN_INTERVAL=${colabfoldApiMinInterval}
    COLABFOLD_API_POLL_INTERVAL=${colabfoldApiPollInterval}
    MSA_MIN_DEPTH_WARNING=${msaMinDepthWarning}
    MSA_MIN_DEPTH_FAIL=${msaMinDepthFail}
    MSA_FORCE_REFRESH=${quotedMsaForceRefresh}
    MSA_CACHE_ONLY=${quotedMsaCacheOnly}
    MSA_USE_EXPAND=${quotedMsaUseExpand}
    MSA_USE_ENV=${quotedMsaUseEnv}
    MSA_NUM_ITERATIONS=${quotedMsaNumIterations}
    MSA_MIN_SEQ_ID=${quotedMsaMinSeqId}
    MSA_MIN_COVERAGE=${quotedMsaMinCoverage}
    MSA_TAXON_LIST=${quotedMsaTaxonList}
    OUTPUT_FORMAT=${quotedOutputFormat}

    if [ ! -d "\$REPO_PATH" ]; then
        echo "Boltz-CP repo not found: \$REPO_PATH" >&2
        exit 1
    fi

    if [ \$((SIZE_CP)) -le 0 ]; then
        echo "bcp_size_cp must be a positive integer" >&2
        exit 1
    fi

    size_cp_axis=\$(python3 - <<'PY'
import math
print(math.isqrt(int("${sizeCp}")))
PY
)
    if [ "\$CP_TOPOLOGY" != "2d" ] && [ "\$CP_TOPOLOGY" != "1d" ]; then
        echo "bcp_cp_topology must be one of: 2d, 1d" >&2
        exit 1
    fi
    if [ "\$CP_TOPOLOGY" = "1d" ] && [ \$SIZE_CP -gt 16 ]; then
        echo "bcp_size_cp must be at most 16" >&2
        exit 1
    fi
    if [ "\$CP_TOPOLOGY" = "2d" ] && [ \$((size_cp_axis * size_cp_axis)) -ne \$SIZE_CP ]; then
        echo "bcp_size_cp must be a perfect square" >&2
        exit 1
    fi

    if [ \$((NPROC % SIZE_CP)) -ne 0 ]; then
        echo "bcp_size_cp must divide the number of selected GPUs" >&2
        exit 1
    fi

    mkdir -p staged_input
    if [ -d ${inputConfigPath} ]; then
        python3 - ${inputConfigPath} ${shellQuote(params.get('boltz_prepared_msa_sha256') ?: '')} ${shellQuote(variant)} <<'PY'
import errno
import json
import os
import shutil
import sys
from pathlib import Path
source = Path(sys.argv[1]).resolve(strict=True)
leaves = set()
selected = set()
variant_file = Path(sys.argv[3] + '.yaml') if sys.argv[3] else None
if variant_file:
    selected.add(variant_file)
manifest = source / 'msa-inputs.json'
if sys.argv[2] and manifest.is_file():
    selected.add(Path('msa-inputs.json'))
    for config in json.loads(manifest.read_text())['configs']:
        if variant_file and Path(config['path']) != variant_file:
            continue
        selected.add(Path(config['path']))
        for chain in config['chains']:
            alignment = chain['alignment']
            if alignment['mode'] != 'empty':
                leaves.add((source / alignment['path']).resolve(strict=True))
                selected.add(Path(alignment['path']))
def stage(src, dst):
    # YAML is rewritten twice below. Legacy/unbound inputs and metadata stay private.
    if Path(src).resolve() not in leaves:
        return shutil.copyfile(src, dst)
    try:
        os.link(Path(src).resolve(strict=True), dst)
    except OSError as exc:
        if exc.errno != errno.EXDEV:
            raise
        shutil.copyfile(src, dst)
    return dst
destination = Path('staged_input/input_bundle')
if selected:
    # Provider operation history remains at its durable input owner; native
    # Fold-CP consumes only the declared config/alignment closure and receipt.
    destination.mkdir()
    for relative in sorted(selected):
        target = destination / relative
        target.parent.mkdir(parents=True, exist_ok=True)
        stage(source / relative, target)
else:
    shutil.copytree(source, destination, copy_function=stage)
PY
        # The Fold-CP application refuses any directory entry that is not a
        # .fasta/.yaml file, and a prepared bundle also carries its alignments
        # and operation records beside the config. Hand the application the
        # single native config file instead; the config's relative MSA paths
        # still resolve next to it. A bundle without a config, or with several,
        # keeps the directory the application can only refuse, so fail early and
        # name the reason.
        DATA_ARG="\$TASK_ROOT/staged_input/input_bundle"
        if [ "\$INPUT_FORMAT" = "config_files" ]; then
            config_count=0
            for candidate in "staged_input/input_bundle"/*.yaml "staged_input/input_bundle"/*.yml; do
                [ -f "\$candidate" ] || continue
                config_count=\$((config_count + 1))
                staged_config="\$candidate"
            done
            if [ "\$config_count" -ne 1 ]; then
                echo "Boltz-CP input bundle requires exactly one native .yaml config" >&2
                exit 1
            fi
            DATA_ARG="\$TASK_ROOT/\$staged_config"
        fi
    else
        staged_file="\$(basename ${inputConfigPath})"
        cp ${inputConfigPath} "staged_input/\$staged_file"
        DATA_ARG="\$TASK_ROOT/staged_input/\$staged_file"
    fi

    # Only the invocation-private copy is adapted. Original configs stay sealed.
    if [ "\$INPUT_FORMAT" = "config_files" ]; then
        python3 - "\$CODE_ROOT" "\$DATA_ARG" ${inputConfigPath} <<'PY'
import sys
from pathlib import Path
import yaml
sys.path.insert(0, str(Path(sys.argv[1]) / 'scripts'))
import os
from lib.portable_inputs import bind_native_document
from fold_cp_input import normalize_ligand_files
root, original = Path(sys.argv[2]), Path(sys.argv[3]).resolve()
files = sorted(root.rglob('*.yaml')) + sorted(root.rglob('*.yml')) if root.is_dir() else [root]
for path in files:
    if path.suffix.lower() not in {'.yaml', '.yml'}:
        continue  # native FASTA input has no ligand document to normalize
    owner = original / (path.relative_to(root) if root.is_dir() else path.name) if original.is_dir() else original
    document = yaml.safe_load(path.read_text())
    bound = bind_native_document(document, 'boltz-yaml', owner=owner) if os.environ.get('BMS_PORTABLE_INPUT_BINDINGS') else document
    bound = normalize_ligand_files(bound, owner.parent)
    path.write_text(yaml.safe_dump(bound, sort_keys=False))
PY
    fi

    mkdir -p "\$TASK_ROOT/tmp_home" "\$TASK_ROOT/tmp_cache"
    export HOME="\$TASK_ROOT/tmp_home"
    export XDG_CACHE_HOME="\$TASK_ROOT/tmp_cache"
    export MPLCONFIGDIR="\$TASK_ROOT/tmp_cache/matplotlib"
    _bms_jit_py=\$(command -v python3 || command -v python || true)
    if [ -n "\${_bms_jit_py}" ] && [ -f "\$CODE_ROOT/scripts/lib/jit_cache.py" ]; then
        _bms_jit_exports=\$("\${_bms_jit_py}" "\$CODE_ROOT/scripts/lib/jit_cache.py" --private-root "\$TASK_ROOT/tmp_cache" --keys NUMBA_CACHE_DIR,TRITON_CACHE_DIR --ignore-existing-values /tmp/fold-cp-numba,/tmp/fold-cp-triton --shell-exports || true)
        if [ -n "\${_bms_jit_exports}" ]; then eval "\${_bms_jit_exports}"; fi
    fi
    if [ "\${NUMBA_CACHE_DIR:-}" = "/tmp/fold-cp-numba" ] || [ -z "\${NUMBA_CACHE_DIR:-}" ]; then export NUMBA_CACHE_DIR="\$TASK_ROOT/tmp_cache/numba"; fi
    if [ "\${TRITON_CACHE_DIR:-}" = "/tmp/fold-cp-triton" ] || [ -z "\${TRITON_CACHE_DIR:-}" ]; then export TRITON_CACHE_DIR="\$TASK_ROOT/tmp_cache/triton"; fi
    mkdir -p "\${NUMBA_CACHE_DIR}" "\${TRITON_CACHE_DIR}" "\${MPLCONFIGDIR}"
    export BOLTZ_CACHE=/boltzcache
    export PYTHONPATH="\$REPO_PATH/src\${PYTHONPATH:+:\$PYTHONPATH}"

    if [ "\$USE_MSA" = "true" ] && [ "\$INPUT_FORMAT" = "config_files" ]; then
        python3 - "\$CODE_ROOT" "\$DATA_ARG" <<'PY'
import sys
import hashlib
import shutil
from pathlib import Path
import yaml
sys.path.insert(0, sys.argv[1])
from biomodstack_boltz_msa import resolve_boltz_config
root = Path(sys.argv[2])
files = sorted(root.rglob('*.yaml')) + sorted(root.rglob('*.yml')) if root.is_dir() else [root]
package_root = root if root.is_dir() else root.parent
for path in files:
    # External typed bindings were verified above. Give the existing native
    # validator a contained task-private alignment, not an emulated host root.
    document = yaml.safe_load(path.read_text())
    for entry in document.get('sequences', []):
        protein = entry.get('protein', {})
        value = protein.get('msa')
        if value and value != 'empty':
            source = Path(value)
            source = (source if source.is_absolute() else path.parent / source).resolve()
            if not source.is_relative_to(package_root.resolve()):
                data = source.read_bytes()
                target = package_root / '.portable-msa' / (hashlib.sha256(data).hexdigest() + source.suffix)
                target.parent.mkdir(exist_ok=True)
                # A portable binding names the retained immutable input version.
                # The generated config remains private; only its closed MSA is shared.
                import errno
                import os
                if not target.exists():
                    try:
                        if not ${params.get('boltz_prepared_msa_sha256') ? 'True' : 'False'}:
                            target.write_bytes(data)  # legacy mutable source snapshot
                        else:
                            os.link(source, target)
                    except OSError as exc:
                        if exc.errno != errno.EXDEV:
                            raise
                        target.write_bytes(data)
                protein['msa'] = str(target.resolve())
    path.write_text(yaml.safe_dump(document, sort_keys=False))
    bound = resolve_boltz_config(path, root=package_root)
    path.write_text(yaml.safe_dump(bound, sort_keys=False))
PY
    fi

    cd "\$REPO_PATH"
    python3 -m torch.distributed.run --standalone --nnodes 1 --nproc_per_node \$NPROC \
        src/boltz/distributed/main.py predict "\$DATA_ARG" \
        --out_dir "\$TASK_ROOT" \
        --cache /boltzcache \
        --size_dp \$SIZE_DP \
        --size_cp \$SIZE_CP \
        --cp_topology "\$CP_TOPOLOGY" \
        --input_format "\$INPUT_FORMAT" \
        --output_format "\$OUTPUT_FORMAT" \
        --recycling_steps ${params.bcp_recycling_steps ?: 3} \
        --sampling_steps ${params.bcp_sampling_steps ?: 200} \
        --diffusion_samples ${params.bcp_diffusion_samples ?: 1} \
        ${writeFullPaeFlag} \
        ${seedFlag} \
        2>&1 | tee "\$TASK_ROOT/boltz_cp_experimental.log"

    result_dir="\$(find "\$TASK_ROOT" -maxdepth 1 -type d -name 'boltz_results_*' | head -n 1)"
    if [ -z "\$result_dir" ]; then
        echo "Boltz-CP run did not produce a boltz_results_* directory" >&2
        exit 1
    fi
    mv "\$result_dir" "\$TASK_ROOT/cp_results"
    """

    stub:
    """
    mkdir -p cp_results/predictions_dp0_cp0/sample_0001 cp_results/processed
    cat > cp_results/predictions_dp0_cp0/sample_0001/sample_0001_model_0.cif <<'EOF'
data_sample_0001
#
EOF
    cat > cp_results/predictions_dp0_cp0/sample_0001/sample_0001_model_0.pdb <<'EOF'
ATOM      1  N   GLY A   1      11.104  13.207   9.447  1.00 20.00           N
END
EOF
    cat > cp_results/predictions_dp0_cp0/confidence_sample_0001_model_0.json <<'EOF'
{"design_id":"sample_0001_model_0","source_model":"boltz_cp_experimental","confidence":0.91}
EOF
    cat > cp_results/processed/manifest.json <<'EOF'
{"inputs":["sample_0001"]}
EOF
    echo "Boltz-CP stub run" > boltz_cp_experimental.log
    """
}

process FinalizeBoltzCPExperimental {
    label 'process_low'

    // Keep the native prediction subtree: DP shards can emit identical basenames.
    publishDir "${params.out_dir}/pdb_files/predictions", mode: 'copy', pattern: 'published/**/*.pdb', saveAs: { filename -> filename.replaceFirst('^published/', '') }
    publishDir "${params.out_dir}/cif_files/predictions", mode: 'copy', pattern: 'published/**/*.cif', saveAs: { filename -> filename.replaceFirst('^published/', '') }
    publishDir "${params.out_dir}/json_files/predictions", mode: 'copy', pattern: 'published/**/*.json', saveAs: { filename -> filename.replaceFirst('^published/', '') }
    publishDir "${params.out_dir}/npz_files/predictions", mode: 'copy', pattern: 'published/**/*.npz', saveAs: { filename -> filename.replaceFirst('^published/', '') }

    input:
    tuple val(variant), path(results_dir)

    output:
    path 'published/**/*.pdb', emit: pdbs, optional: true
    path 'published/**/*.cif', emit: cifs, optional: true
    path 'published/**/*.json', emit: jsons, optional: true
    path 'published/**/*.npz', emit: npzs, optional: true

    script:
    """
    set -euo pipefail
    mkdir -p published
    python3 - <<'PY'
from pathlib import Path
import shutil

root = Path('${results_dir}')
published = Path('published') / '${variant}'
for pattern in ('*.pdb', '*.cif', '*.json', '*.npz'):
    for src in sorted(root.rglob(pattern)):
        target = published / src.relative_to(root)
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(src, target)
PY
    """
}
