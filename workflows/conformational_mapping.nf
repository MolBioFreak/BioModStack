#!/usr/bin/env nextflow
nextflow.enable.dsl = 2


include { CONFORMATIONAL_MAPPING_CONFORNETS } from '../modules/conformational_mapping_confornets.nf'
include { CONFORMATIONAL_MAPPING_PROTENIX } from '../modules/conformational_mapping_protenix.nf'
include { CONFORMATIONAL_MAPPING_OPENDDE } from '../modules/conformational_mapping_opendde.nf'
include { CONFORMATIONAL_MAPPING_IMPORT } from '../modules/conformational_mapping_import.nf'
include { PrepareConformationalMappingFrustratometer; CanonicalConformationalAnalysisPlane } from '../modules/conformational_mapping_frustratometer.nf'
include { FrustratometerParentFanout } from '../modules/frustratometer_parent.nf'

params.cm_request_path = null

workflow {
    if (!params.cm_request_path) {
        error '--cm_request_path is required'
    }
    if (!params.job_id) {
        error '--job_id is required for canonical PyTorch Frustratometer parent binding'
    }
    def requestPath = file(params.cm_request_path, checkIfExists: true)
    def request = new groovy.json.JsonSlurper().parse(requestPath)
    if (request.schema_name != 'cm_request' || request.schema_version != 1) {
        error 'Expected cm_request schema version 1'
    }
    if (request.frustratometer_requiredness != 'required') {
        error 'Conformational Mapping requires canonical PyTorch Frustratometer for every candidate'
    }
    if (!(request.frustratometer_settings instanceof Map)) {
        error 'cm_request requires canonical frustratometer_settings'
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

    PrepareConformationalMappingFrustratometer(canonicalInputs)

    fanoutCandidates = PrepareConformationalMappingFrustratometer.out.prepared.flatMap {
        request_id, backend_dir, prepared_dir, preparation_manifest ->
        def preparation = new groovy.json.JsonSlurper().parse(preparation_manifest)
        if (preparation.requiredness != 'required') {
            error 'CM PyTorch Frustratometer preparation must be required'
        }
        if (preparation.expected_cardinality != preparation.candidates.size()) {
            error 'CM PyTorch Frustratometer preparation cardinality is incomplete'
        }
        preparation.candidates.collect { candidate ->
            tuple([
                candidate_id: candidate.candidate_id.toString(),
                parent_job_id: params.job_id.toString(),
                parent_workflow_id: 'conformational_mapping',
                target_id: candidate.target_id.toString(),
                requiredness: 'required',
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

    preparedDir = PrepareConformationalMappingFrustratometer.out.prepared.map {
        request_id, backend_dir, prepared_dir, preparation_manifest -> prepared_dir
    }
    preparationManifest = PrepareConformationalMappingFrustratometer.out.prepared.map {
        request_id, backend_dir, prepared_dir, preparation_manifest -> preparation_manifest
    }

    CanonicalConformationalAnalysisPlane(
        canonicalInputs,
        preparedDir,
        preparationManifest,
        FrustratometerParentFanout.out.receipt,
    )
}
