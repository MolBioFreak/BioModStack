#!/usr/bin/env nextflow
nextflow.enable.dsl = 2

import groovy.json.JsonOutput
import groovy.json.JsonSlurper
import java.util.Arrays

include { complex_prediction_wf } from '../modules/structure_prediction.nf'
include { FrustratometerParentFanout } from '../modules/frustratometer_parent.nf'

def parseJsonFile(rawPath) {
    return new JsonSlurper().parse(file(rawPath))
}

def sha256File(rawPath) {
    def digest = java.security.MessageDigest.getInstance('SHA-256')
    rawPath.toFile().withInputStream { stream ->
        stream.eachByte(1024 * 1024) { buffer, count ->
            digest.update(buffer, 0, count as int)
        }
    }
    return digest.digest().encodeHex().toString()
}

def sha256Text(value) {
    def digest = java.security.MessageDigest.getInstance('SHA-256')
    digest.update(value.toString().getBytes('UTF-8'))
    return digest.digest().encodeHex().toString()
}

def detectStructureFormat(rawPath) {
    boolean sawPdbRecord = false
    boolean sawMmcifRecord = false
    int inspected = 0
    rawPath.toFile().withReader('UTF-8') { reader ->
        String line
        while ((line = reader.readLine()) != null && inspected < 10000) {
            inspected += 1
            def trimmed = line.trim()
            if (!trimmed || trimmed.startsWith('#')) continue
            if (trimmed.startsWith('data_') || trimmed == 'loop_' || trimmed.startsWith('_atom_site.')) {
                sawMmcifRecord = true
                break
            }
            if (line.startsWith('ATOM  ') || line.startsWith('HETATM') || line.startsWith('MODEL ')) {
                sawPdbRecord = true
            }
        }
    }
    if (sawMmcifRecord) return 'mmcif'
    if (sawPdbRecord) return 'pdb'
    throw new IllegalArgumentException('complex_prediction emitted an unrecognized structure representation')
}

workflow COMPLEX_PREDICTION {
    main:
        if (!params.complex_json_path && !(params.sequence_batch_json_path && params.complex_batch_dir)) {
            error("complex_prediction requires --complex_json_path or --sequence_batch_json_path with --complex_batch_dir")
        }

        def predMethod = (params.pred_method ?: 'boltz').toString().trim().toLowerCase()
        if (predMethod in ['opendde_v1', 'opendde_abag'] || (predMethod.contains('opendde') && predMethod.contains('v1'))) {
            error("OpenDDE v1 ('${params.pred_method}') is forbidden in BioModStack (v2-only); use opendde")
        }
        def numParallelJobs = params.num_parallel_jobs ?: 1
        def complex_name = params.sequence_name ?: 'complex_pred'
        def msa_file = params.msa_path ? file(params.msa_path) : file("${params.code_root}/NO_MSA")
        def complex_ch

        println("=" * 60)
        println("Complex Structure Prediction Workflow")
        println("=" * 60)
        if (params.complex_json_path) println("* Complex definition: ${params.complex_json_path}")
        if (params.sequence_batch_json_path) println("* Batch manifest: ${params.sequence_batch_json_path}")
        println("* Predictor: ${params.pred_method ?: 'boltz'}")
        println("* Number of simulations: ${numParallelJobs}")

        if (params.sequence_batch_json_path && params.complex_batch_dir) {
            def batchEntries = parseJsonFile(params.sequence_batch_json_path) as List
            println("* Batch variants: ${batchEntries.size()}")
            if (predMethod in ['protenix', 'opendde']) {
                def batchLabel = predMethod == 'opendde' ? 'OpenDDE v2' : 'Protenix'
                println("* ${batchLabel} complex batch mode: one model bootstrap for ${batchEntries.size()} variants")
                complex_ch = Channel.of(
                    tuple(
                        "${complex_name}_batch",
                        file(params.complex_batch_dir),
                        msa_file,
                    )
                )
            } else {
                complex_ch = Channel
                    .from(batchEntries)
                    .map { entry ->
                        tuple(
                            "${entry.name}",
                            file("${entry.complex_json}"),
                            msa_file,
                        )
                    }
            }
        } else {
            def complex_json = file(params.complex_json_path)
            def job_indices = Channel.from(0..<numParallelJobs)
            complex_ch = job_indices.map { idx ->
                def jobName = numParallelJobs > 1 ? "${complex_name}_job${idx}" : complex_name
                tuple(jobName, complex_json, msa_file)
            }
        }

        complex_prediction_wf(complex_ch)

        // Predictor failure/zero yield is terminal: never fabricate an analyzer input.
        actual_candidates = complex_prediction_wf.out.structures.flatten().ifEmpty {
            error('complex_prediction:no_candidates')
        }
        structures = actual_candidates.collect()
        frustratometer_results = channel.empty()
        if (params.get('run_frustratometer', false) == true) {
            if (!params.job_id) error('PyTorch Frustratometer parent execution requires --job_id')
            def settingsText = (params.get('frustratometer_settings', null) ?: '{}').toString()
            def settingsBase64 = settingsText.getBytes('UTF-8').encodeBase64().toString()
            def raw_candidates = complex_prediction_wf.out.canonical_candidates.map { producer_meta, predicted ->
                def producerMethod = producer_meta.producer_method?.toString()
                def producerSample = producer_meta.containsKey('producer_sample') ? producer_meta.producer_sample : null
                def producerRank = producer_meta.containsKey('producer_rank') ? producer_meta.producer_rank : null
                def producerOutputKey = producer_meta.producer_output_key?.toString()
                def sourceFormat = producer_meta.source_format?.toString()
                def artifactDigest = sha256File(predicted)
                def representationNeutralOutputKey = producerOutputKey.replaceFirst(/(?i)\.(?:pdb|cif|mmcif)$/, '')
                def identityDomain = JsonOutput.toJson([
                    producer_method: producerMethod,
                    producer_output_key: representationNeutralOutputKey,
                    producer_rank: producerRank,
                    producer_sample: producerSample,
                ])
                def identityDigest = sha256Text(identityDomain)
                def candidateId = "cp_${producerMethod}_${identityDigest.take(12)}_${artifactDigest.take(8)}"
                tuple(identityDigest, [
                    candidate_id: candidateId,
                    parent_job_id: params.job_id.toString(),
                    parent_workflow_id: 'complex_prediction',
                    producer_stage: "complex_prediction:${producerMethod}",
                    producer_candidate_key: "frustratometer/sources/${producerMethod}/${identityDigest}/${artifactDigest}",
                    producer_method: producerMethod,
                    producer_sample: producerSample,
                    producer_rank: producerRank,
                    producer_output_key: producerOutputKey,
                    producer_identity_sha256: identityDigest,
                    producer_artifact_sha256: artifactDigest,
                    source_format: sourceFormat,
                ], predicted)
            }.groupTuple(by: 0).map { identityDigest, metas, paths ->
                int preferredIndex = 0
                metas.eachWithIndex { candidate_meta, index ->
                    def current = metas[preferredIndex]
                    def candPref = "${candidate_meta.source_format == 'mmcif' ? '0' : '1'}:${candidate_meta.producer_artifact_sha256}"
                    def curPref = "${current.source_format == 'mmcif' ? '0' : '1'}:${current.producer_artifact_sha256}"
                    if (candPref < curPref) preferredIndex = index
                }
                tuple(metas[preferredIndex], paths[preferredIndex])
            }
            FrustratometerParentFanout(
                raw_candidates,
                Channel.value(params.job_id.toString()),
                Channel.value('complex_prediction'),
                Channel.value(settingsBase64),
            )
            frustratometer_results = FrustratometerParentFanout.out.receipt
        }
    emit:
        structures
        frustratometer_results
}

workflow {
    COMPLEX_PREDICTION()
}
