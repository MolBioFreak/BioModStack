#!/usr/bin/env nextflow
/**
 * Structure Prediction Workflow
 * 
 * Standalone entry point for sequence-to-structure prediction using Boltz-2,
 * Protenix, OpenDDE v2, or ESMFold2. NVIDIA Fold-CP uses its pinned OEM entry point.
 * 
 * Usage:
 *   nextflow run workflows/structure_prediction.nf -c nextflow.config \
 *     --sequence_input "MKTLLILAVVAAALA..." \
 *     --sequence_name "my_protein" \
 *     --pred_method boltz
 */

nextflow.enable.dsl = 2

import groovy.json.JsonOutput
import groovy.json.JsonSlurper
import java.util.Arrays

include { normalizeProteinDesignSequenceBatchEntries } from '../modules/sequence_submission.nf'
include { esmfold2ComponentDocument } from '../modules/esmfold2.nf'
include { structure_prediction_wf } from '../modules/structure_prediction.nf'
include { FrustratometerParentFanout } from '../modules/frustratometer_parent.nf'

// Workflow-specific param defaults
params.sequence_input = null
params.sequence_name = 'predicted'
params.pred_method = 'boltz'
params.num_parallel_jobs = 1
params.run_frustratometer = false
params.frustratometer_settings = null

def canonicalJsonValue(value) {
    if (value instanceof Map) {
        def ordered = new TreeMap<String, Object>()
        value.each { key, item ->
            if (!(key instanceof CharSequence)) {
                throw new IllegalArgumentException('Canonical JSON keys must be strings')
            }
            ordered[key.toString()] = canonicalJsonValue(item)
        }
        return ordered
    }
    if (value instanceof Collection) {
        return value.collect { item -> canonicalJsonValue(item) }
    }
    if (value == null || value instanceof CharSequence || value instanceof Boolean) {
        return value
    }
    if (value instanceof Number) {
        if ((value instanceof Double || value instanceof Float) &&
            !Double.isFinite(value.doubleValue())) {
            throw new IllegalArgumentException('Canonical JSON numbers must be finite')
        }
        return value
    }
    throw new IllegalArgumentException(
        "Canonical JSON contains unsupported value type ${value.getClass().getName()}"
    )
}

def canonicalJsonBytes(value) {
    JsonOutput.toJson(canonicalJsonValue(value)).getBytes('UTF-8')
}

def sha256Hex(byte[] payload) {
    return java.security.MessageDigest.getInstance('SHA-256').digest(payload).encodeHex().toString()
}
def producerIdentitySha256(producerMeta) {
    def outputKey = producerMeta.producer_output_key?.toString()
    if (!outputKey) {
        throw new IllegalArgumentException('structure prediction producer output key is missing')
    }
    def neutralKey = outputKey.replaceFirst(/(?i)\.(?:pdb|ent|cif|mmcif)$/, '')
    canonicalJsonBytes([
        producer_method: producerMeta.producer_method,
        producer_sample: producerMeta.producer_sample,
        producer_rank: producerMeta.producer_rank,
        producer_output_key: neutralKey,
    ]).with { bytes -> sha256Hex(bytes) }
}

workflow STRUCTURE_PREDICTION {
    take:
        sequence_ch  // Channel of [sequence, name]
    
    main:
        structure_prediction_wf(sequence_ch)
        
        structure_stream = structure_prediction_wf.out.structures.flatten()
        structures = structure_stream.collect()
        
        def frustratometer_results = Channel.empty()
        if (params.get('run_frustratometer', false) == true) {
            if (!params.job_id) error('PyTorch Frustratometer parent execution requires --job_id')
            def settingsText = (params.get('frustratometer_settings', null) ?: '{}').toString()
            def settingsBase64 = settingsText.getBytes('UTF-8').encodeBase64().toString()
            def canonical_candidates = structure_prediction_wf.out.canonical_structures.map { producer_meta, predicted ->
                def method = producer_meta.producer_method?.toString()
                def artifactKey = producer_meta.producer_artifact_key?.toString()
                if (!(method ==~ /[a-z0-9][a-z0-9_-]*/)) {
                    error("structure prediction emitted an invalid producer method")
                }
                if (!(artifactKey ==~ /[A-Za-z0-9][A-Za-z0-9._-]*/)) {
                    error("structure prediction emitted an unsafe producer artifact key")
                }
                def producerIdentity = producerIdentitySha256(producer_meta)
                def producerKey = "frustratometer/sources/${method}/${artifactKey}.${producerIdentity.take(16)}"
                def candidateId = "sp_${method}_${artifactKey.take(60)}_${producerIdentity.take(12)}"
                tuple([
                    candidate_id: candidateId,
                    parent_job_id: params.job_id.toString(),
                    parent_workflow_id: 'structure_prediction',
                    producer_stage: "structure_prediction:${method}",
                    producer_candidate_key: producerKey,
                    producer_method: method,
                    producer_sample: producer_meta.producer_sample,
                    producer_rank: producer_meta.producer_rank,
                    producer_output_key: producer_meta.producer_output_key,
                    producer_identity_sha256: producerIdentity,
                    producer_artifact_sha256: producer_meta.producer_artifact_sha256,
                    source_format: producer_meta.source_format,
                ], predicted)
            }
            FrustratometerParentFanout(
                canonical_candidates,
                Channel.value(params.job_id.toString()),
                Channel.value('structure_prediction'),
                Channel.value(settingsBase64),
            )
            frustratometer_results = FrustratometerParentFanout.out.receipt
        }
    emit:
        structures
}

// Entry point for direct invocation
workflow {
    // Validate inputs
    def manifest = params.sequence_batch_json_path
    def hasEsmComplexInput = params.pred_method == 'esmfold2' && esmfold2ComponentDocument(params)
    if (!manifest && !params.sequence_input && !hasEsmComplexInput) {
        error("--sequence_input is required. ESMFold2 complex jobs may instead provide --complex_components or --esmf_complex_components_file.")
    }

    if (!(params.pred_method in ['boltz', 'protenix', 'opendde', 'esmfold2', 'boltz_protenix'])) {
        error("--pred_method must be one of: boltz, protenix, opendde, esmfold2, boltz_protenix")
    }
    
    def seq = params.sequence_input ?: ''
    def name = params.sequence_name ?: 'predicted'
    def numJobs = params.num_parallel_jobs ?: 1
    
    println("=" * 60)
    println("Structure Prediction Workflow")
    println("=" * 60)
    println("* Sequence: ${seq ? seq.take(50) + (seq.length() > 50 ? '...' : '') : '[complex components]'}")
    println("* Name: ${name}")
    println("* Predictor: ${params.pred_method}")
    println("* Parallel jobs: ${numJobs}")
    println("* Frustration analysis (PyTorch Frustratometer): ${params.run_frustratometer}")
    println("=" * 60)
    
    def input_ch
    if (manifest) {
        def entries = new JsonSlurper().parse(file(manifest, checkIfExists: true).toFile())
        def rows = normalizeProteinDesignSequenceBatchEntries(entries)
        input_ch = Channel.fromList(rows.withIndex().collect { row, index ->
            if (!(row[1] ==~ /[A-Za-z]+(:[A-Za-z]+)*/)) error('Invalid sequence in batch manifest')
            def source = entries[index].complex_json
            if (!source) {
                if (hasEsmComplexInput) error('ESMFold2 complex manifest row missing complex_json')
                return row
            }
            if (params.pred_method != 'esmfold2') error('Complex rows require the complex prediction workflow')
            def document = esmfold2ComponentDocument([esmf_complex_components_file: source])
            if (!document) error('Empty complex manifest row document')
            tuple(row[0], row[1], row[2], document)
        })
    } else {
        input_ch = Channel.from(0..<numJobs).map { idx ->
            def jobName = numJobs > 1 ? "${name}_job${idx}" : name
            tuple(seq, jobName)
        }
    }

    STRUCTURE_PREDICTION(input_ch)
}
