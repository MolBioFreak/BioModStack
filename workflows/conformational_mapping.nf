#!/usr/bin/env nextflow
nextflow.enable.dsl = 2


include { CONFORMATIONAL_MAPPING_CONFORNETS } from '../modules/conformational_mapping_confornets.nf'
include { CONFORMATIONAL_MAPPING_PROTENIX } from '../modules/conformational_mapping_protenix.nf'
include { CONFORMATIONAL_MAPPING_OPENDDE } from '../modules/conformational_mapping_opendde.nf'
include { CONFORMATIONAL_MAPPING_BIOEMU2 } from '../modules/conformational_mapping_bioemu2.nf'
include { CONFORMATIONAL_MAPPING_IMPORT } from '../modules/conformational_mapping_import.nf'
include { PrepareConformationalMappingFrustratometer; CanonicalConformationalAnalysisPlane; FinalizeConformationalMappingEnsembleOnly } from '../modules/conformational_mapping_frustratometer.nf'
include { FrustratometerParentFanout } from '../modules/frustratometer_parent.nf'

params.cm_request_path = null
params.run_frustratometer = null

workflow {
    if (!params.cm_request_path) {
        error '--cm_request_path is required'
    }
    def requestPath = file(params.cm_request_path, checkIfExists: true)
    def request = new groovy.json.JsonSlurper().parse(requestPath)
    if (request.schema_name != 'cm_request' || request.schema_version != 1) {
        error 'Expected cm_request schema version 1'
    }
    def requiredness = (request.frustratometer_requiredness ?: 'required').toString()
    if (!(requiredness in ['required', 'optional', 'disabled'])) {
        error "Invalid cm_request frustratometer_requiredness: ${requiredness}"
    }
    def runFrustratometer = (requiredness != 'disabled')
    if (params.run_frustratometer != null) {
        def explicitRun = !(params.run_frustratometer.toString().toLowerCase() in ['false', '0', 'no'])
        if (requiredness == 'required' && !explicitRun) {
            error 'Cannot disable PyTorch Frustratometer when frustratometer_requiredness is required'
        }
        if (requiredness == 'disabled' && explicitRun) {
            error 'run_frustratometer=true conflicts with frustratometer_requiredness=disabled'
        }
        runFrustratometer = explicitRun
    }
    if (runFrustratometer) {
        if (!params.job_id) {
            error '--job_id is required for canonical PyTorch Frustratometer parent binding'
        }
        if (!(request.frustratometer_settings instanceof Map)) {
            error 'cm_request requires canonical frustratometer_settings'
        }
    }
    if (!(request.targets instanceof List) || request.targets.isEmpty()) {
        error 'cm_request targets must be nonempty'
    }
    if (!(request.ordered_seeds instanceof List) || request.ordered_seeds.isEmpty()) {
        error 'cm_request ordered_seeds must be nonempty'
    }

    request.targets.each { target ->
        if (!(target.target_id instanceof String) || target.target_id.isEmpty()) {
            error 'Every target requires target_id'
        }
    }
    def requestRootPath = file(requestPath.parent.toString(), checkIfExists: true)
    def requestTuples = Channel.value(tuple(request.request_id, requestRootPath))
    canonicalInputs = Channel.empty()

    if (request.backend == 'protenix_v2_ensemble') {
        CONFORMATIONAL_MAPPING_PROTENIX(requestTuples)
        canonicalInputs = CONFORMATIONAL_MAPPING_PROTENIX.out.canonical.map {
            request_id, canonical_dir ->
            tuple(request_id, 'canonical_protenix', requestRootPath, canonical_dir)
        }
    }
    else if (request.backend == 'opendde_v2_ensemble') {
        CONFORMATIONAL_MAPPING_OPENDDE(requestTuples)
        canonicalInputs = CONFORMATIONAL_MAPPING_OPENDDE.out.canonical.map {
            request_id, canonical_dir ->
            tuple(request_id, 'canonical_opendde', requestRootPath, canonical_dir)
        }
    }
    else if (request.backend == 'bioemu2_ensemble') {
        CONFORMATIONAL_MAPPING_BIOEMU2(requestTuples)
        canonicalInputs = CONFORMATIONAL_MAPPING_BIOEMU2.out.canonical.map {
            request_id, canonical_dir ->
            tuple(request_id, 'canonical_bioemu2', requestRootPath, canonical_dir)
        }
    }
    else if (request.backend == 'confornets') {
        def confornetsTuples = request.targets.collect { target ->
            tuple(
                [request_id: request.request_id, backend: request.backend, target_id: target.target_id, target_order: target.target_order],
                requestRootPath,
            )
        }
        CONFORMATIONAL_MAPPING_CONFORNETS(Channel.fromList(confornetsTuples))
        canonicalInputs = CONFORMATIONAL_MAPPING_CONFORNETS.out.canonical_dir.map {
            canonical_dir ->
            tuple(request.request_id, 'canonical_confornets', requestRootPath, canonical_dir)
        }
    }
    else if (request.backend == 'external_import') {
        CONFORMATIONAL_MAPPING_IMPORT(requestTuples)
        canonicalInputs = CONFORMATIONAL_MAPPING_IMPORT.out.canonical.map {
            request_id, canonical_dir ->
            tuple(request_id, 'canonical_import', requestRootPath, canonical_dir)
        }
    }
    else {
        error "Unknown conformational-mapping backend: ${request.backend}"
    }

    def ensembleOnlyInputs = Channel.empty()
    if (!runFrustratometer) {
        ensembleOnlyInputs = canonicalInputs
    }
    else {
        PrepareConformationalMappingFrustratometer(canonicalInputs)

        def preparedSplit = PrepareConformationalMappingFrustratometer.out.prepared.branch {
            request_id, backend_dir, prepared_dir, preparation_manifest ->
            def preparation = new groovy.json.JsonSlurper().parse(preparation_manifest)
            def prepReq = (preparation.requiredness ?: requiredness).toString()
            if (!(prepReq in ['required', 'optional'])) {
                error "CM PyTorch Frustratometer preparation requiredness is invalid: ${prepReq}"
            }
            def candidateList = (preparation.candidates instanceof List) ? preparation.candidates : []
            def selectedCard = (preparation.selected_cardinality != null) ? preparation.selected_cardinality : preparation.expected_cardinality
            if (selectedCard != candidateList.size()) {
                error 'CM PyTorch Frustratometer preparation cardinality is incomplete'
            }
            if (prepReq == 'required' && candidateList.isEmpty()) {
                error 'CM PyTorch Frustratometer preparation selected zero candidates for required run'
            }
            score: !candidateList.isEmpty()
            skip: candidateList.isEmpty()
        }

        ensembleOnlyInputs = canonicalInputs.join(
            preparedSplit.skip.map { request_id, backend_dir, prepared_dir, preparation_manifest -> tuple(request_id) },
            by: 0
        )

        fanoutCandidates = preparedSplit.score.flatMap {
            request_id, backend_dir, prepared_dir, preparation_manifest ->
            def preparation = new groovy.json.JsonSlurper().parse(preparation_manifest)
            def prepReq = (preparation.requiredness ?: requiredness).toString()
            preparation.candidates.collect { candidate ->
                tuple([
                    candidate_id: candidate.candidate_id.toString(),
                    parent_job_id: params.job_id.toString(),
                    parent_workflow_id: 'conformational_mapping',
                    target_id: candidate.target_id.toString(),
                    requiredness: prepReq,
                ], prepared_dir.resolve(candidate.pdb_relative_path.toString()))
            }
        }
        def frustraSettings = new LinkedHashMap(request.frustratometer_settings as Map)
        frustraSettings.singleresidue_scan = true
        def rawModes = frustraSettings.modes instanceof List ? new ArrayList(frustraSettings.modes as List) : ['singleresidue', 'mutational']
        if (!rawModes.contains('singleresidue')) {
            rawModes.add(0, 'singleresidue')
        }
        frustraSettings.modes = rawModes
        def settingsBase64 = groovy.json.JsonOutput.toJson(frustraSettings).getBytes('UTF-8').encodeBase64().toString()

        FrustratometerParentFanout(
            fanoutCandidates,
            Channel.value(params.job_id.toString()),
            Channel.value('conformational_mapping'),
            Channel.value(settingsBase64),
        )

        def scoredCanonicalInputs = canonicalInputs.join(
            preparedSplit.score.map { request_id, backend_dir, prepared_dir, preparation_manifest -> tuple(request_id) },
            by: 0
        )
        preparedDir = preparedSplit.score.map {
            request_id, backend_dir, prepared_dir, preparation_manifest -> prepared_dir
        }
        preparationManifest = preparedSplit.score.map {
            request_id, backend_dir, prepared_dir, preparation_manifest -> preparation_manifest
        }

        CanonicalConformationalAnalysisPlane(
            scoredCanonicalInputs,
            preparedDir,
            preparationManifest,
            FrustratometerParentFanout.out.receipt,
        )
    }

    FinalizeConformationalMappingEnsembleOnly(ensembleOnlyInputs)
}
