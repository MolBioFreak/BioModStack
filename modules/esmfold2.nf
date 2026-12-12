nextflow.enable.dsl = 2


def shellQuote(value) {
    String text = value == null ? '' : value.toString()
    return "'${text.replace("'", "'\"'\"'")}'"
}


def boolString(value) {
    return value?.toString()?.toLowerCase() in ['true', '1', 'yes', 'y', 'on'] ? 'true' : 'false'
}

def resolveEsmfold2ModelSelection(config) {
    def cleanStr = { v -> v == null ? '' : v.toString().trim() }
    def resettable = [
        'biohub/esmfold2-fast', 'biohub/esmfold2',
        'biohub/esmfold2.1-fast', 'biohub/esmfold2.1',
        'ef2.1-fast', 'ef2.1',
    ] as Set
    def valId = cleanStr(config.get('esmfold2_validation_model_id_or_path'))
    def uiId = cleanStr(config.get('model_id_or_path'))
    def esmfId = cleanStr(config.get('esmf_model_id_or_path'))
    def valVar = cleanStr(config.get('esmfold2_validation_variant'))
    def uiVar = cleanStr(config.get('model_variant'))
    def esmfVar = cleanStr(config.get('esmf_model_variant'))
    def uiVarPresent = config.containsKey('model_variant') && !uiVar.isEmpty()
    def uiIdPresent = config.containsKey('model_id_or_path') && !uiId.isEmpty()

    String explicitId = ''
    if (!valId.isEmpty()) {
        explicitId = valId
    } else if (uiIdPresent) {
        explicitId = uiId
    } else if (!esmfId.isEmpty()) {
        if (uiVarPresent && !uiIdPresent && resettable.contains(esmfId.toLowerCase())) {
            explicitId = ''
        } else {
            explicitId = esmfId
        }
    }

    if (!explicitId.isEmpty()) {
        def lowId = explicitId.toLowerCase()
        if (lowId in ['biohub/esmfold2.1', 'ef2.1']) {
            return [variant: 'full', model_id: 'biohub/ESMFold2.1', is_custom: false]
        }
        if (lowId in ['biohub/esmfold2.1-fast', 'ef2.1-fast']) {
            return [variant: 'fast', model_id: 'biohub/ESMFold2.1-Fast', is_custom: false]
        }
        return [variant: (valVar ?: uiVar ?: esmfVar ?: 'fast'), model_id: explicitId, is_custom: true]
    }

    def rawVar = (valVar ?: uiVar ?: esmfVar ?: 'fast').toLowerCase()
    if (rawVar in ['full', 'ef2.1', 'biohub/esmfold2.1']) {
        return [variant: 'full', model_id: 'biohub/ESMFold2.1', is_custom: false]
    }
    if (rawVar in ['fast', 'ef2.1-fast', 'biohub/esmfold2.1-fast']) {
        return [variant: 'fast', model_id: 'biohub/ESMFold2.1-Fast', is_custom: false]
    }
    return [variant: rawVar, model_id: rawVar, is_custom: true]
}

def useColabfoldCudaForESMFold2(config) {
    def raw = config.containsKey('use_colabfold_cuda_esmfold2') && config.get('use_colabfold_cuda_esmfold2') != null
        ? config.get('use_colabfold_cuda_esmfold2')
        : config.get('use_colabfold_cuda')
    if (boolString(raw) != 'true') return false
    def device = (config.get('device') ?: config.get('esmf_device') ?: 'cuda').toString().trim().toLowerCase()
    if (device == 'cpu') return false
    def msaFmt = (config.get('msa_format') ?: config.get('esmf_msa_format') ?: 'auto').toString().trim().toLowerCase()
    if (msaFmt == 'stockholm') return false
    def remIns = config.containsKey('msa_remove_insertions') && config.get('msa_remove_insertions') != null
        ? config.get('msa_remove_insertions')
        : config.get('esmf_msa_remove_insertions')
    if (remIns != null && boolString(remIns) == 'false') return false
    def sel = resolveEsmfold2ModelSelection(config)
    if (sel.is_custom) return false
    return true
}


// Share native document parsing between producer identity and task input.
def esmfold2ComponentDocument(settings) {
    def candidates = ['esmf_complex_components', 'complex_components'].collect { settings.get(it) }.findAll { it }
    ['esmf_complex_components_json', 'complex_components_json'].each { key ->
        if (settings.get(key)) candidates << new groovy.json.JsonSlurper().parseText(settings.get(key).toString())
    }
    if (settings.get('esmf_complex_components_file')) {
        candidates << new groovy.json.JsonSlurper().parse(file(settings.get('esmf_complex_components_file'), checkIfExists: true).toFile())
    }
    def components = candidates ? candidates.first() : []
    if (candidates.any { it != components }) throw new IllegalArgumentException('conflicting component sources')
    return components
}


def esmfold2ContractInputs(inputs, settings) {
    def marker = settings.get('core_protein_scientific_contract')
    if (!(marker instanceof Integer) || marker != 1) {
        throw new IllegalArgumentException('core_protein_scientific_contract must be integer 1')
    }
    def defaultDocument = esmfold2ComponentDocument(settings)
    return inputs.map { meta, sequence, name ->
        def request = new LinkedHashMap(settings as Map)
        def components = meta.producer_components ?: defaultDocument
        ['esmf_complex_components_file', 'complex_components', 'complex_components_json', 'esmf_complex_components_json'].each { request.remove(it) }
        if (components) request.esmf_complex_components = components
        request.esmf_sequence = request.sequence = components ? '' : sequence.toString()
        request.esmf_sequence_name = request.sequence_name = name.toString()
        def sources = []
        ['msa_path', 'pdb_sequence_path'].each { key ->
            def a = request.get(key)
            def b = request.get('esmf_' + key)
            if (a != null && b != null && a != b) throw new IllegalArgumentException("conflicting aliases: ${key}")
            if (a ?: b) sources << (a ?: b).toString()
        }
        def componentRows = components instanceof Map ? (components.components ?: components.sequences) : components
        componentRows.each { component -> if (component.msa_path) sources << component.msa_path.toString() }
        sources = sources.unique()
        def files = sources.collect { source ->
            def resolved = source
            if (System.getenv('BMS_PORTABLE_INPUT_BINDINGS')) {
                def process = new ProcessBuilder('python3', "${params.code_root}/scripts/lib/portable_inputs.py",
                    'resolve', source).start()
                resolved = process.inputStream.text.trim()
                def error = process.errorStream.text
                if (process.waitFor() != 0) throw new IllegalArgumentException("ESMFold2 portable input binding failed: ${error}")
            }
            file(resolved, checkIfExists: true)
        }
        tuple(meta, request, sources, files)
    }
}


// Future-only contract lane; legacy callers retain their existing arity/defaults.
// Closed outputs retain independent names; cache hits republish too.
def esmfold2PublishMode(workDir, outputDir) {
    def destination = file(outputDir).toAbsolutePath()
    while (!java.nio.file.Files.exists(destination)) destination = destination.parent
    java.nio.file.Files.getFileStore(workDir) == java.nio.file.Files.getFileStore(destination) ? 'link' : 'copy'
}

process ESMFold2MSAPredict {
    tag "${request.esmf_sequence_name}"
    label 'ESMFold2'
    label 'gpu'
    stageInMode 'copy'
    publishDir "${params.out_dir}/final/esmfold2/${request.esmf_sequence_name}", mode: "${esmfold2PublishMode(workflow.workDir, params.out_dir)}", pattern: 'esmfold2_results/*'
    publishDir "${params.out_dir}/pdb_files", mode: "${esmfold2PublishMode(workflow.workDir, params.out_dir)}", pattern: 'esmfold2_results/*.{cif,pdb}'
    input:
    tuple val(producer_meta), val(request), val(source_paths), path(staged_files, stageAs: 'inputs/input??/*')
    output:
    tuple val(producer_meta), path('esmfold2_results/*.{cif,pdb}'), emit: typed_cifs
    path 'esmfold2_results/*.metrics.json', emit: metrics
    path 'esmfold2_results/*.confidence.npz', optional: true, emit: native_confidence
    path 'esmfold2_results/*.telemetry.json', emit: telemetry
    path 'esmfold2_results/manifest.json', emit: manifest
    path 'esmfold2_results/summary.tsv', emit: summary
    path 'esmfold2_results/effective_settings.json', emit: effective_settings
    script:
    def files = staged_files instanceof Collection ? staged_files : [staged_files]
    def mapping = [:]
    source_paths.eachWithIndex { source, index -> mapping[source] = files[index].toString() }
    def root = task.ext.scripts_root ?: '/scripts'
    def useColabfoldCuda = useColabfoldCudaForESMFold2(params)
    def esmfold2GpuCount = (params.esmfold2_gpu_count ?: 1) as Integer
    def runnerScript = useColabfoldCuda ? (root + '/run_cf_esmfold2_adapter.py') : (root + '/run_esmfold2_inference.py')
    def payload = groovy.json.JsonOutput.toJson([request: request, staged_paths: mapping]).bytes.encodeBase64().toString()
    """
    set -euo pipefail
    python3 - <<'WP06PY'
import base64, json, os, sys, subprocess
from pathlib import Path
sys.path.insert(0, ${groovy.json.JsonOutput.toJson(root)})
from run_esmfold2_inference import compile_workflow_request
payload = json.loads(base64.b64decode('${payload}'))
argv, receipt = compile_workflow_request(payload['request'], payload['staged_paths'])
Path('esmfold2_results').mkdir(exist_ok=True)
Path('esmfold2_results/effective_settings.json').write_text(json.dumps(receipt, allow_nan=False, sort_keys=True))
run_env = dict(os.environ, BMS_ESMFOLD2_EFFECTIVE_SETTINGS=str(Path('esmfold2_results/effective_settings.json').resolve()))
if ${useColabfoldCuda ? 'True' : 'False'}:
    run_env['BMS_CF_ESMFOLD2_GPU_COUNT'] = '${esmfold2GpuCount}'
    run_env.setdefault('BMS_CF_WEIGHTS_DIR', '/cf_weights')
subprocess.run(['python3', ${groovy.json.JsonOutput.toJson(root + '/bms_gpu_run_telemetry.py')},
    '--label', 'ESMFold2Predict', '--output-json', 'esmfold2_results/runtime.telemetry.json', '--',
    'python3', ${groovy.json.JsonOutput.toJson(runnerScript)}] + argv, check=True,
    env=run_env)
WP06PY
    """
}


// Internal channel-driven ESMFold2 predictor. The historical filename is retained
// only because active parent workflows import this implementation path.
process ESMFold2Predict {
    tag "${sequence_name}"
    label 'ESMFold2'
    label 'gpu'

    publishDir "${params.out_dir}/final/esmfold2/${sequence_name}", mode: "${esmfold2PublishMode(workflow.workDir, params.out_dir)}", pattern: 'esmfold2_results/*.{cif,pdb}'
    publishDir "${params.out_dir}/final/esmfold2/${sequence_name}", mode: "${esmfold2PublishMode(workflow.workDir, params.out_dir)}", pattern: 'esmfold2_results/*.json'
    publishDir "${params.out_dir}/final/esmfold2/${sequence_name}", mode: "${esmfold2PublishMode(workflow.workDir, params.out_dir)}", pattern: 'esmfold2_results/*.confidence.npz'
    publishDir "${params.out_dir}/final/esmfold2/${sequence_name}", mode: "${esmfold2PublishMode(workflow.workDir, params.out_dir)}", pattern: 'esmfold2_results/*.tsv'
    publishDir "${params.out_dir}/pdb_files", mode: "${esmfold2PublishMode(workflow.workDir, params.out_dir)}", pattern: 'esmfold2_results/*.{cif,pdb}'

    input:
    tuple val(producer_meta), val(sequence), val(sequence_name)

    output:
    tuple val(producer_meta), path('esmfold2_results/*.{cif,pdb}'), emit: typed_cifs
    path "esmfold2_results/*.metrics.json", emit: metrics
    path 'esmfold2_results/*.confidence.npz', optional: true, emit: native_confidence
    path "esmfold2_results/*.telemetry.json", emit: telemetry
    path "esmfold2_results/manifest.json", emit: manifest
    path "esmfold2_results/summary.tsv", emit: summary

    script:
    def boolString = { value, fallback ->
        def normalized = value == null ? fallback : value
        def enabled = normalized instanceof Boolean ? normalized : normalized.toString().trim().toBoolean()
        return enabled ? 'true' : 'false'
    }
    def shellQuote = { value ->
        return "'" + (value == null ? '' : value.toString()).replace("'", "'\"'\"'") + "'"
    }
    def ef2Sel = resolveEsmfold2ModelSelection(params)
    def modelVariant = ef2Sel.variant
    def modelIdOrPath = ef2Sel.model_id
    def localFilesOnly = boolString(params.get('esmf_local_files_only') != null ? params.get('esmf_local_files_only') : params.get('local_files_only'), true)
    def numLoops = params.get('esmf_num_loops') ?: params.get('num_loops') ?: 1
    def numSamplingSteps = params.get('esmf_num_sampling_steps') ?: params.get('sampling_steps') ?: 5
    def numDiffusionSamples = params.get('esmf_num_diffusion_samples') ?: params.get('num_diffusion_samples') ?: 1
    def seed = params.get('esmf_seed') != null ? params.get('esmf_seed') : params.get('seed')
    def device = params.get('esmf_device') ?: params.get('device') ?: 'cuda'
    def complexComponents = producer_meta.producer_components ?: esmfold2ComponentDocument(params)
    def normalizedName = (sequence_name ?: 'esmfold2_prediction').toString().replaceAll(/[^A-Za-z0-9._-]+/, '_')
    def componentRows = complexComponents instanceof Map ? (complexComponents.components ?: complexComponents.sequences) : complexComponents
    def hasComplexComponents = componentRows instanceof Collection && !componentRows.isEmpty()
    def sequenceArg = shellQuote(hasComplexComponents ? '' : (sequence?.toString()?.trim() ?: ''))
    def complexArg = hasComplexComponents ? shellQuote(groovy.json.JsonOutput.toJson(complexComponents)) : "''"
    def seedArg = seed == null || seed.toString().trim().isEmpty() ? '' : "--seed ${seed}"
    def telemetryPath = shellQuote("esmfold2_results/${normalizedName}.telemetry.json")
    def useColabfoldCuda = useColabfoldCudaForESMFold2(params)
    def esmfold2GpuCount = (params.get('esmfold2_gpu_count') ?: 1) as Integer
    def runnerScript = useColabfoldCuda ? '/scripts/run_cf_esmfold2_adapter.py' : '/scripts/run_esmfold2_inference.py'
    def cfEnvPrefix = useColabfoldCuda ? "BMS_CF_ESMFOLD2_GPU_COUNT=${esmfold2GpuCount} BMS_CF_WEIGHTS_DIR=/cf_weights " : ""

    """
    set -euo pipefail
    ${cfEnvPrefix}python3 /scripts/bms_gpu_run_telemetry.py \
        --label ESMFold2Predict \
        --output-json ${telemetryPath} \
        -- python3 ${runnerScript} \
        --sequence ${sequenceArg} \
        --sequence-name ${shellQuote(normalizedName)} \
        --chain-id 'A' \
        --complex-components-json ${complexArg} \
        --model-variant ${shellQuote(modelVariant)} \
        --model-id-or-path ${shellQuote(modelIdOrPath)} \
        --local-files-only ${localFilesOnly} \
        --num-loops ${numLoops} \
        --num-sampling-steps ${numSamplingSteps} \
        --num-diffusion-samples ${numDiffusionSamples} \
        ${seedArg} \
        --device ${shellQuote(device)} \
        --output-dir esmfold2_results \
        2>&1 | tee run_esmfold2.log
    """
}


// PDB-sequence-source variant used by governed redesign validators.
process ESMFold2FromPdb {
    tag "${candidate_name}"
    label 'ESMFold2'
    label 'gpu'
    errorStrategy 'ignore'

    publishDir "${params.out_dir}/validation/esmfold2/${candidate_name}", mode: "${esmfold2PublishMode(workflow.workDir, params.out_dir)}", pattern: 'esmfold2_results/*'

    input:
    tuple val(producer_meta), path(source_pdb), val(candidate_name)

    output:
    tuple val(producer_meta), val('esmfold2'), path('esmfold2_results/*.{cif,pdb}'), path('esmfold2_results/*.metrics.json'), emit: typed_results

    script:
    def ef2Sel = resolveEsmfold2ModelSelection(params)
    def modelVariant = ef2Sel.variant
    def modelIdOrPath = ef2Sel.model_id
    def localFilesOnly = boolString(params.get('esmf_local_files_only') == null ? true : params.get('esmf_local_files_only'))
    def numLoops = params.get('esmf_num_loops') ?: params.get('num_loops') ?: 1
    def numSamplingSteps = params.get('esmf_num_sampling_steps') ?: params.get('sampling_steps') ?: 5
    def numDiffusionSamples = params.get('esmf_num_diffusion_samples') ?: params.get('num_diffusion_samples') ?: 1
    def seed = params.get('esmf_seed') != null ? params.get('esmf_seed') : params.get('seed')
    def seedArg = seed == null || seed.toString().trim().isEmpty() ? '' : "--seed ${seed}"
    def useColabfoldCuda = useColabfoldCudaForESMFold2(params)
    def esmfold2GpuCount = (params.get('esmfold2_gpu_count') ?: 1) as Integer
    def runnerScript = useColabfoldCuda ? '/scripts/run_cf_esmfold2_adapter.py' : '/scripts/run_esmfold2_inference.py'
    def cfEnvPrefix = useColabfoldCuda ? "BMS_CF_ESMFOLD2_GPU_COUNT=${esmfold2GpuCount} BMS_CF_WEIGHTS_DIR=/cf_weights " : ""
    """
    set -euo pipefail
    mkdir -p esmfold2_results
    ${cfEnvPrefix}python3 /scripts/bms_gpu_run_telemetry.py \
        --label ESMFold2FromPdb \
        --output-json esmfold2_results/${candidate_name}.telemetry.json \
        -- python3 ${runnerScript} \
        --sequence-name ${shellQuote(candidate_name)} \
        --pdb-sequence-path ${shellQuote(source_pdb)} \
        --model-variant ${shellQuote(modelVariant)} \
        --model-id-or-path ${shellQuote(modelIdOrPath)} \
        --local-files-only ${localFilesOnly} \
        --num-loops ${numLoops} \
        --num-sampling-steps ${numSamplingSteps} \
        --num-diffusion-samples ${numDiffusionSamples} \
        ${seedArg} \
        --device ${shellQuote(params.get('esmf_device') ?: params.get('device') ?: 'cuda')} \
        --output-dir esmfold2_results \
        2>&1 | tee esmfold2_results/run_esmfold2.log
    """
}
// Single-container cf-ef2 --serve batching for multi-entry ESMFold2 contract runs.
process ESMFold2MSAPredictBatch {
    label 'ESMFold2'
    label 'gpu'
    stageInMode 'copy'
    publishDir "${params.out_dir}/final/esmfold2", mode: "${esmfold2PublishMode(workflow.workDir, params.out_dir)}", pattern: 'batch_results/*/esmfold2_results/*', saveAs: { fn -> fn.substring('batch_results/'.length()) }
    publishDir "${params.out_dir}/pdb_files", mode: "${esmfold2PublishMode(workflow.workDir, params.out_dir)}", pattern: 'batch_results/*/esmfold2_results/*.{cif,pdb}', saveAs: { fn -> 'esmfold2_results/' + fn.split('/')[-1] }

    input:
    tuple val(batch_entries), val(source_paths), path(staged_files, stageAs: 'inputs/input??/*')

    output:
    tuple val(batch_entries), path('batch_results'), emit: batch_results_out
    path 'batch_results/*/esmfold2_results/*.metrics.json', emit: metrics
    path 'batch_results/*/esmfold2_results/*.confidence.npz', optional: true, emit: native_confidence
    path 'batch_results/*/esmfold2_results/*.telemetry.json', emit: telemetry
    path 'batch_results/*/esmfold2_results/manifest.json', emit: manifest
    path 'batch_results/*/esmfold2_results/summary.tsv', emit: summary
    path 'batch_results/*/esmfold2_results/effective_settings.json', emit: effective_settings

    script:
    def files = staged_files instanceof Collection ? staged_files as List : (staged_files ? [staged_files] : [])
    def mapping = [:]
    source_paths.eachWithIndex { source, index -> mapping[source] = files[index].toString() }
    def root = task.ext.scripts_root ?: '/scripts'
    def runnerScript = root + '/run_cf_esmfold2_adapter.py'
    def payload = groovy.json.JsonOutput.toJson([entries: batch_entries, staged_paths: mapping]).bytes.encodeBase64().toString()
    """
    set -euo pipefail
    python3 - <<'WP06BATCHPY'
import base64, json, os, shutil, sys, subprocess
from pathlib import Path

sys.path.insert(0, ${groovy.json.JsonOutput.toJson(root)})
from run_esmfold2_inference import compile_workflow_request

payload = json.loads(base64.b64decode('${payload}'))
staged_paths = payload['staged_paths']
requests_out = []
output_dirs = []
for entry in payload['entries']:
    req = dict(entry['request'])
    seq_name = str(req['esmf_sequence_name'])
    out_dir = Path('batch_results') / seq_name / 'esmfold2_results'
    out_dir.mkdir(parents=True, exist_ok=True)
    req.pop('esmf_output_dir', None)
    req['output_dir'] = str(out_dir)
    argv, receipt = compile_workflow_request(req, staged_paths)
    receipt_path = out_dir / 'effective_settings.json'
    receipt_path.write_text(json.dumps(receipt, allow_nan=False, sort_keys=True), encoding='utf-8')
    requests_out.append({'argv': argv, 'receipt': str(receipt_path.resolve())})
    output_dirs.append(out_dir)

req_file = Path('cf_ef2_requests.json')
req_file.write_text(json.dumps(requests_out, indent=2), encoding='utf-8')

run_env = dict(os.environ)
run_env['BMS_CF_ESMFOLD2_GPU_COUNT'] = '1'
run_env.setdefault('BMS_CF_WEIGHTS_DIR', '/cf_weights')

cmd = [
    'python3', ${groovy.json.JsonOutput.toJson(root + '/bms_gpu_run_telemetry.py')},
    '--label', 'ESMFold2Predict',
    '--output-json', 'batch_runtime.telemetry.json',
    '--',
    'python3', ${groovy.json.JsonOutput.toJson(runnerScript)},
    '--request-file', str(req_file),
    '--weights-dir', '/cf_weights',
    '--gpu-count', '1',
]
subprocess.run(cmd, check=True, env=run_env)

telemetry_src = Path('batch_runtime.telemetry.json')
if telemetry_src.is_file():
    for out_dir in output_dirs:
        shutil.copy2(telemetry_src, out_dir / 'runtime.telemetry.json')
WP06BATCHPY
    """
}


// Single-container cf-ef2 --serve batching for multi-entry ESMFold2Predict runs.
process ESMFold2PredictBatch {
    label 'ESMFold2'
    label 'gpu'
    publishDir "${params.out_dir}/final/esmfold2", mode: "${esmfold2PublishMode(workflow.workDir, params.out_dir)}", pattern: 'batch_results/*/esmfold2_results/*.{cif,pdb}', saveAs: { fn -> fn.substring('batch_results/'.length()) }
    publishDir "${params.out_dir}/final/esmfold2", mode: "${esmfold2PublishMode(workflow.workDir, params.out_dir)}", pattern: 'batch_results/*/esmfold2_results/*.json', saveAs: { fn -> fn.substring('batch_results/'.length()) }
    publishDir "${params.out_dir}/final/esmfold2", mode: "${esmfold2PublishMode(workflow.workDir, params.out_dir)}", pattern: 'batch_results/*/esmfold2_results/*.confidence.npz', saveAs: { fn -> fn.substring('batch_results/'.length()) }
    publishDir "${params.out_dir}/final/esmfold2", mode: "${esmfold2PublishMode(workflow.workDir, params.out_dir)}", pattern: 'batch_results/*/esmfold2_results/*.tsv', saveAs: { fn -> fn.substring('batch_results/'.length()) }
    publishDir "${params.out_dir}/pdb_files", mode: "${esmfold2PublishMode(workflow.workDir, params.out_dir)}", pattern: 'batch_results/*/esmfold2_results/*.{cif,pdb}', saveAs: { fn -> 'esmfold2_results/' + fn.split('/')[-1] }

    input:
    val(batch_entries)

    output:
    tuple val(batch_entries), path('batch_results'), emit: batch_results_out
    path 'batch_results/*/esmfold2_results/*.metrics.json', emit: metrics
    path 'batch_results/*/esmfold2_results/*.confidence.npz', optional: true, emit: native_confidence
    path 'batch_results/*/esmfold2_results/*.telemetry.json', emit: telemetry
    path 'batch_results/*/esmfold2_results/manifest.json', emit: manifest
    path 'batch_results/*/esmfold2_results/summary.tsv', emit: summary

    script:
    def ef2Sel = resolveEsmfold2ModelSelection(params)
    def modelVariant = ef2Sel.variant
    def modelIdOrPath = ef2Sel.model_id
    def localFilesOnly = boolString(params.get('esmf_local_files_only') != null ? params.get('esmf_local_files_only') : (params.get('local_files_only') != null ? params.get('local_files_only') : true))
    def numLoops = params.get('esmf_num_loops') ?: params.get('num_loops') ?: 1
    def numSamplingSteps = params.get('esmf_num_sampling_steps') ?: params.get('sampling_steps') ?: 5
    def numDiffusionSamples = params.get('esmf_num_diffusion_samples') ?: params.get('num_diffusion_samples') ?: 1
    def seed = params.get('esmf_seed') != null ? params.get('esmf_seed') : params.get('seed')
    def device = params.get('esmf_device') ?: params.get('device') ?: 'cuda'
    def defaultComponents = esmfold2ComponentDocument(params)
    def root = task.ext.scripts_root ?: '/scripts'
    def runnerScript = root + '/run_cf_esmfold2_adapter.py'
    def compiledEntries = batch_entries.collect { entry ->
        def producerMeta = entry.producer_meta
        def seqName = (entry.sequence_name ?: 'esmfold2_prediction').toString()
        def normalizedName = seqName.replaceAll(/[^A-Za-z0-9._-]+/, '_')
        def complexComponents = producerMeta.producer_components ?: defaultComponents
        def componentRows = complexComponents instanceof Map ? (complexComponents.components ?: complexComponents.sequences) : complexComponents
        def hasComplexComponents = componentRows instanceof Collection && !componentRows.isEmpty()
        def seqStr = hasComplexComponents ? '' : (entry.sequence?.toString()?.trim() ?: '')
        def complexJson = hasComplexComponents ? groovy.json.JsonOutput.toJson(complexComponents) : ''
        [
            sequence_name: seqName,
            normalized_name: normalizedName,
            sequence: seqStr,
            complex_components_json: complexJson,
        ]
    }
    def payload = groovy.json.JsonOutput.toJson([
        entries: compiledEntries,
        model_variant: modelVariant.toString(),
        model_id_or_path: modelIdOrPath.toString(),
        local_files_only: localFilesOnly.toString(),
        num_loops: numLoops.toString(),
        num_sampling_steps: numSamplingSteps.toString(),
        num_diffusion_samples: numDiffusionSamples.toString(),
        seed: seed == null || seed.toString().trim().isEmpty() ? null : seed.toString(),
        device: device.toString(),
    ]).bytes.encodeBase64().toString()
    """
    set -euo pipefail
    python3 - <<'EF2BATCHPY' 2>&1 | tee run_esmfold2_batch.log
import base64, json, os, shutil, subprocess
from pathlib import Path

cfg = json.loads(base64.b64decode('${payload}'))
requests_out = []
telemetry_targets = []
for entry in cfg['entries']:
    seq_name = entry['sequence_name']
    norm_name = entry['normalized_name']
    out_dir = Path('batch_results') / seq_name / 'esmfold2_results'
    out_dir.mkdir(parents=True, exist_ok=True)
    argv = [
        '--sequence', entry['sequence'],
        '--sequence-name', norm_name,
        '--chain-id', 'A',
        '--complex-components-json', entry['complex_components_json'],
        '--model-variant', cfg['model_variant'],
        '--model-id-or-path', cfg['model_id_or_path'],
        '--local-files-only', cfg['local_files_only'],
        '--num-loops', cfg['num_loops'],
        '--num-sampling-steps', cfg['num_sampling_steps'],
        '--num-diffusion-samples', cfg['num_diffusion_samples'],
        '--device', cfg['device'],
        '--output-dir', str(out_dir),
    ]
    if cfg['seed'] is not None:
        argv.extend(['--seed', cfg['seed']])
    requests_out.append({'argv': argv})
    telemetry_targets.append(out_dir / f'{norm_name}.telemetry.json')

req_file = Path('cf_ef2_requests.json')
req_file.write_text(json.dumps(requests_out, indent=2), encoding='utf-8')

run_env = dict(os.environ)
run_env['BMS_CF_ESMFOLD2_GPU_COUNT'] = '1'
run_env.setdefault('BMS_CF_WEIGHTS_DIR', '/cf_weights')

cmd = [
    'python3', ${groovy.json.JsonOutput.toJson(root + '/bms_gpu_run_telemetry.py')},
    '--label', 'ESMFold2Predict',
    '--output-json', 'batch_runtime.telemetry.json',
    '--',
    'python3', ${groovy.json.JsonOutput.toJson(runnerScript)},
    '--request-file', str(req_file),
    '--weights-dir', '/cf_weights',
    '--gpu-count', '1',
]
subprocess.run(cmd, check=True, env=run_env)

telemetry_src = Path('batch_runtime.telemetry.json')
if telemetry_src.is_file():
    for dest in telemetry_targets:
        shutil.copy2(telemetry_src, dest)
EF2BATCHPY
    """
}
