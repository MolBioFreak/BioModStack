nextflow.enable.dsl = 2

process RunRFD4Proteina {
    tag 'rfd4-proteina'
    label 'RFD4Proteina'
    label 'gpu'
    stageInMode 'copy'
    publishDir "${params.out_dir}/collected", mode: 'copy'

    input:
    path closure, stageAs: 'rfd4_closure'

    output:
    path 'rfd4_proteina', emit: native_outputs

    script:
    def image = System.getenv('BMS_SELECTED_IMAGE_RFD4_PROTEINA_SIF') ?: params.rfd4_proteina_container_path ?: "${params.container_dir}/rfd4_proteina.sif"
    def bundle = params.rfd4_proteina_bundle
    // Runtime authority is staged separately from the immutable scientific request.
    def requestDoc = new groovy.json.JsonSlurper().parseText(closure.toRealPath().resolve('request.json').text)
    def reqObj = (requestDoc instanceof Map && requestDoc.request instanceof Map) ? requestDoc.request : requestDoc
    def runtimeJson = System.getenv('BMS_RFD4_ORACLE_RUNTIME')
    def oracleRuntime = runtimeJson != null ? new groovy.json.JsonSlurper().parseText(runtimeJson) :
        (requestDoc.oracle_runtime ?: [:])
    def quote = { value -> "'" + value.toString().replace("'", "'\"'\"'") + "'" }
    def oracleBinds = oracleRuntime.values().collectMany { family ->
        family.findAll { key, value -> !key.endsWith('_JAX_CACHE_DIR') }.collect { key, value ->
            def resource = new File(value.toString())
            // Prefix databases need their companions; caches live in task PWD.
            key.endsWith('_MODEL_DIR') ? resource.path : resource.parent
        }
    }.unique().collect { value -> '--bind ' + quote(value + ':' + value + ':ro') }.join(' ')
    def cacheRoot = params.cache_root
    def explicitJitCacheRoot = (params.containsKey('jit_cache_root') && params.jit_cache_root) ? params.jit_cache_root.toString() : null
    def jitCacheRoot = explicitJitCacheRoot ?: (cacheRoot ? "${cacheRoot}/jit" : "/tmp/bms-jit")
    // Resolve the existing selected-image alias, never hash the SIF at launch.
    def runtimeImage = new File(image.toString()).canonicalPath
    def cacheAvailable = cacheRoot && new File(cacheRoot.toString()).isDirectory()
    def cacheBind = cacheAvailable ? '--bind ' + quote(cacheRoot.toString() + ':/cache') : ''
    def jitInsideCacheRoot = cacheAvailable && (
        new File(jitCacheRoot).canonicalPath == new File(cacheRoot.toString(), 'jit').canonicalPath
    )
    def pyJitBind = (explicitJitCacheRoot && !jitInsideCacheRoot) ? ('--bind ' + quote(jitCacheRoot + ':/cache/jit:rw')) : ''
    def pyNvCacheHostDir = (explicitJitCacheRoot || cacheAvailable) ? (jitCacheRoot + '/nv_compute_cache') : null
    def pyNvCacheMkdir = pyNvCacheHostDir ? (' ' + quote(pyNvCacheHostDir)) : ' .cache/nv_compute_cache'
    def pyNvCacheEnv = (explicitJitCacheRoot || cacheAvailable)
        ? '--env BMS_JIT_CACHE_ROOT=/cache/jit --env CUDA_CACHE_PATH=/cache/jit/nv_compute_cache --env CUDA_CACHE_MAXSIZE=2147483648 --env CUDA_MODULE_LOADING=LAZY'
        : '--env CUDA_CACHE_PATH="\$PWD/.cache/nv_compute_cache" --env CUDA_CACHE_MAXSIZE=2147483648 --env CUDA_MODULE_LOADING=LAZY'
    def executable = System.getenv('BMS_CONTAINER_EXECUTABLE') ?: 'apptainer'
    def destination = quote("${params.out_dir}/collected/rfd4_proteina")
    // Host-side refolding-oracle launcher daemons (upstream *_LAUNCHER_SOCKET_TEMPLATE contract): rfproteina's own
    // fallback spawns the daemon inside this container, where nested `apptainer run` fails on rented workers.
    // Only a resolved AF3/OF3 or AF2 runtime adds anything; otherwise the script below is exactly as before.
    def af3Family = ['af3', 'of3'].find { name -> oracleRuntime[name]?.AF3_IMAGE && oracleRuntime[name]?.AF3_MODEL_DIR }
    def hostDaemons = []
    if (af3Family) hostDaemons << "bms_oracle_start AF3 ${quote(oracleRuntime[af3Family].AF3_IMAGE)} ${quote(oracleRuntime[af3Family].AF3_MODEL_DIR)} --lazy-warmup"
    if (oracleRuntime['af2']?.AF2_IMAGE && oracleRuntime['af2']?.AF2_MODEL_DIR) hostDaemons << "bms_oracle_start AF2 ${quote(oracleRuntime['af2'].AF2_IMAGE)} ${quote(oracleRuntime['af2'].AF2_MODEL_DIR)}"
    def daemonSetup = hostDaemons ? """
    . '${params.code_root}/scripts/bms_rfd4/oracle_daemons.sh'
    bms_oracle_begin ${quote(executable)} '${image}' '${params.code_root}' ${quote(params.gpu_id)}
    ${hostDaemons.join('\n    ')}""" : ''
    def daemonArgs = hostDaemons ? ' ${BMS_ORACLE_ARGS[@]+"${BMS_ORACLE_ARGS[@]}"}' : ''

    // Route eligible generation jobs to untouched colabfold_cuda.sif (cf-rfd4p --int8=...) on :ro weights;
    // keep evaluate, preview_settings, CFG/guidance, beam search, Foldseek/CATH/Rosetta, pair_conditions,
    // and official AF2/AF3/OF3 refolding oracles automatically on rfd4_proteina.sif.
    def cfImage = params.colabfold_cuda_container_path ?: (System.getenv('BMS_COLABFOLD_CUDA_CONTAINER_PATH') ?: (System.getenv('BMS_SELECTED_IMAGE_COLABFOLD_CUDA_SIF') ?: "${params.container_dir}/colabfold_cuda.sif"))
    def cfWeights = params.colabfold_cuda_weights ?: "${params.weights_root}/colabfold_cuda"
    def cfInt8Dir = new File(cfWeights.toString(), 'model-rfd4p-int8')
    def reqSettings = (reqObj instanceof Map && reqObj.settings instanceof Map) ? reqObj.settings : [:]
    def reqGenArgs = (reqSettings.generation instanceof Map && reqSettings.generation.args instanceof Map) ? reqSettings.generation.args : [:]
    def reqSearch = (reqSettings.search instanceof Map) ? reqSettings.search : [:]
    def reqTags = (reqSettings.metrics_tags instanceof List) ? reqSettings.metrics_tags.collect { it.toString().toLowerCase() } : []
    def gwVal = reqGenArgs.guidance_w
    def gwOk = (gwVal == null) || (!(gwVal instanceof Boolean) && Math.abs((gwVal as Double) - 1.0d) <= 1.0e-6d)
    def hasPairConds = (reqObj instanceof Map && reqObj.input instanceof Map && reqObj.input.kind == 'condition_spec' &&
        (reqObj.input.examples instanceof List) && reqObj.input.examples.any { it instanceof Map && it.pair_conditions })
    def hasExtEvalTag = reqTags.any { t -> t.contains('rosetta') || t.contains('foldseek') || t.contains('cath') || t.contains('developability') || t.contains('refold') || t.contains('oracle') }
    def inlineProfile = (reqObj instanceof Map && reqObj.providers instanceof Map && reqObj.providers.inline_metrics instanceof Map) ?
        (reqObj.providers.inline_metrics.profile?.toString()?.toLowerCase() ?: '') : ''
    def refoldProfile = (reqObj instanceof Map && reqObj.providers instanceof Map && reqObj.providers.refolding_oracles instanceof Map) ?
        (reqObj.providers.refolding_oracles.profile?.toString()?.toLowerCase() ?: '') : ''
    def cfRawFlag = (params.containsKey('use_colabfold_cuda_rfd4_proteina') && params.use_colabfold_cuda_rfd4_proteina != null) ? params.use_colabfold_cuda_rfd4_proteina : params.use_colabfold_cuda
    def useCfCuda = (cfRawFlag == true || cfRawFlag?.toString()?.trim()?.toLowerCase() in ['true', '1', 'yes', 'on']) &&
        (reqObj instanceof Map) &&
        (reqObj.mode == 'generate') &&
        !reqObj.guidance &&
        !(reqObj.groups instanceof Map && reqObj.groups.guidance) &&
        (reqObj.resume_slot == null) &&
        (reqObj.adapter_slot == null) &&
        !(reqObj.metric_extensions) &&
        !(reqSearch.checkpoints) &&
        !(reqSearch.save_states) &&
        !(reqSearch.save_rollouts) &&
        gwOk &&
        (((reqGenArgs.save_trajectory_every ?: 0) as Integer) <= 0) &&
        (reqObj.oracle_parameter_family?.toString()?.toLowerCase() != 'of3') &&
        (refoldProfile != 'of3') &&
        (inlineProfile != 'developability_metrics') &&
        !hasPairConds &&
        !hasExtEvalTag &&
        hostDaemons.isEmpty() &&
        !oracleRuntime.containsKey('of3') &&
        !oracleRuntime.containsKey('foldseek') &&
        new File(cfImage.toString()).isFile() &&
        new File(cfInt8Dir, 'manifest.json').isFile() &&
        new File(cfInt8Dir, 'config.json').isFile()

    if (useCfCuda) {
        def ccdCandidates = [
            new File("${params.weights_root}/protenix/common/components.cif"),
            new File("${params.weights_root}/opendde/common/components.cif"),
        ]
        def ccdFile = ccdCandidates.find { it.isFile() }
        def ccdBind = ccdFile ? '--bind ' + quote(ccdFile.path + ':/ccd/components.cif:ro') : ''
        def ccdArg = ccdFile ? '--ccd /ccd/components.cif' : ''
        return """
    set -euo pipefail
    mkdir -p ${quote(jitCacheRoot + '/nv_compute_cache')}
    native_status=0
    ${quote(executable)} exec --no-home --nv \
      --env TMPDIR=/tmp \
      --env BMS_JIT_CACHE_ROOT=/cache/jit \
      --env CUDA_CACHE_PATH=/cache/jit/nv_compute_cache --env CUDA_CACHE_MAXSIZE=2147483648 --env CUDA_MODULE_LOADING=LAZY \
      --env CUDA_DEVICE_ORDER=PCI_BUS_ID --env CUDA_VISIBLE_DEVICES=${params.gpu_id} \
      --env PYTHONPATH=/bms/scripts \
      --bind ${quote(jitCacheRoot + ':/cache/jit:rw')} \
      --bind "\$PWD:\$PWD" \
      --bind '${params.code_root}/scripts:/bms/scripts:ro' \
      --bind '${cfWeights}:/cf_weights:ro' \
      ${ccdBind} \
      '${cfImage}' python3 -m bms_rfd4.run_cf \
      --request rfd4_closure/request.json --bindings rfd4_closure/bindings.json \
      --int8-dir /cf_weights/model-rfd4p-int8 --output rfd4_proteina ${ccdArg} || native_status=\$?
    if [ "\$native_status" -ne 0 ]; then
      mkdir -p ${destination} || true
      [ ! -d rfd4_proteina ] || cp -a rfd4_proteina/. ${destination}/ || true
    fi
    exit "\$native_status"
    """
    }
    """
    set -euo pipefail
    mkdir -p .cache/matplotlib${pyNvCacheMkdir}${daemonSetup}
    native_status=0
    # TMPDIR stays short on purpose: multiprocessing binds its listener at TMPDIR/pymp-*/listener-*, and a
    # rented worker's task directory pushes that past the 107-character AF_UNIX limit, so the data worker
    # dies silently and the run waits forever (same failure RunCalibyResequence documents).
    ${quote(executable)} exec --no-home --nv \
      --env BMS_RFD4_COMPILE_CACHE_ROOT=${quote(cacheAvailable ? '/cache' : '')} --env BMS_RFD4_RUNTIME_IMAGE=${quote(runtimeImage)} \
      ${pyNvCacheEnv} \
      ${pyJitBind} \
      ${cacheBind} \
      --env TMPDIR=/tmp --env MPLCONFIGDIR="\$PWD/.cache/matplotlib" \
      --env CUDA_DEVICE_ORDER=PCI_BUS_ID --env CUDA_VISIBLE_DEVICES=${params.gpu_id} \
      --env PYTHONPATH=/bms/scripts \
      --bind "\$PWD:\$PWD" \
      --bind '${params.code_root}/scripts:/bms/scripts:ro' \
      --bind '${params.weights_root}:${params.weights_root}:ro' \
      ${oracleBinds}${daemonArgs} \
      '${image}' python -m bms_rfd4.run \
      --request rfd4_closure/request.json --bindings rfd4_closure/bindings.json \
      --bundle '${bundle}' --output rfd4_proteina || native_status=\$?
    if [ "\$native_status" -ne 0 ]; then
      # publishDir skips failed tasks. Retain the producer's own partial/zero
      # publication, without making a failed scientific process successful.
      mkdir -p ${destination} || true
      [ ! -d rfd4_proteina ] || cp -a rfd4_proteina/. ${destination}/ || true
    fi
    exit "\$native_status"
    """
}
