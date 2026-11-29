#!/usr/bin/env nextflow
nextflow.enable.dsl = 2

import groovy.json.JsonOutput
import groovy.json.JsonSlurper
import java.util.Arrays

include { sequenceSubmissionMetadata; normalizeProteinDesignSequenceBatchEntries } from '../modules/sequence_submission.nf'
include { RunRF3 ; FilterRF3 } from '../modules/rf3.nf'
include { PrepFAMPNN ; FilterFAMPNN ; RunFAMPNN } from '../modules/fampnn.nf'
include { FilterMPNN ; PrepMPNN ; RunMPNN } from '../modules/proteinmpnn.nf'
include { AnalyseBestDesigns } from '../modules/analysis.nf'
include { PublishResults } from '../modules/publish.nf'
include { AlignBoltz ; FilterBoltz ; PrepBoltz ; RunBoltz } from '../modules/boltz.nf'
include { PrepBoltzGenInput ; RunBoltzGen ; FilterBoltzGen ; SpawnBoltzGenJobs ; WaitForBoltzGenChildren ; CollectBoltzGenOutputs ; AggregateBoltzGenResults } from '../modules/boltzgen.nf'
include { CombineMetadata } from '../modules/combine_metadata.nf'
include { Compress as CompressRFD } from '../modules/compress'
include { Compress as CompressMPNN } from '../modules/compress'
include { Compress as CompressFAMPNN } from '../modules/compress'
include { Compress as CompressBoltz } from '../modules/compress'
include { MergeUncroppedTarget } from '../modules/merge_uncropped_target.nf'
include { BoltzFromSequence } from '../modules/structure_prediction.nf'
include { structure_prediction_wf } from '../modules/structure_prediction.nf'
include { FrustratometerParentFanout } from '../modules/frustratometer_parent.nf'

def proteinDesignSha256(rawPath) {
    def digest = java.security.MessageDigest.getInstance('SHA-256')
    rawPath.toFile().withInputStream { stream ->
        stream.eachByte(1024 * 1024) { buffer, count ->
            digest.update(buffer, 0, count as int)
        }
    }
    return digest.digest().encodeHex().toString()
}

def proteinDesignCandidateId(parentJobId, producerStage, producerCandidateKey) {
    def domain = [
        'bms.frustratometer.parent-candidate.v1',
        parentJobId?.toString()?.trim(),
        'protein_design',
        producerStage?.toString()?.trim(),
        producerCandidateKey?.toString()?.trim(),
    ]
    if (domain.tail().any { !it || it.contains('\u0000') }) {
        throw new IllegalArgumentException('protein_design candidate identity fields must be non-empty and NUL-free')
    }
    def digest = java.security.MessageDigest.getInstance('SHA-256')
        .digest(domain.join('\u0000').getBytes('UTF-8')).encodeHex().toString()[0..<32]
    return "${digest[0..<8]}-${digest[8..<12]}-${digest[12..<16]}-${digest[16..<20]}-${digest[20..<32]}"
}

def proteinDesignTerminalCandidate(rawPath, branch, method, producer = [:]) {
    def branchAuthorities = [
        early_sequence_prediction: [producer_branch: 'early_sequence_prediction'],
        boltz_terminal: [producer_branch: 'boltz_terminal'],
        rf3_terminal: [producer_branch: 'rf3_terminal'],
        protenix_terminal: [producer_branch: 'protenix_terminal'],
        boltzgen_direct: [producer_branch: 'boltzgen_direct'],
        boltzgen_child: [producer_branch: 'boltzgen_child'],
        skip_rfd: [producer_branch: 'skip_rfd'],
        skip_rfd_seq: [producer_branch: 'skip_rfd_seq'],
        analysis_import: [producer_branch: 'analysis_import'],
    ]
    if (!branchAuthorities.containsKey(branch)) {
        throw new IllegalArgumentException("unknown protein_design terminal branch: ${branch}")
    }
    def artifactDigest = proteinDesignSha256(rawPath)
    def outputKey = producer.producer_output_key?.toString() ?: "${branch}/${rawPath.getName()}"
    def sample = producer.containsKey('producer_sample') ? producer.producer_sample : null
    def rank = producer.containsKey('producer_rank') ? producer.producer_rank : null
    def identityDomain = JsonOutput.toJson([
        producer_method: method,
        producer_output_key: outputKey.replaceFirst(/(?i)\.(?:pdb|cif|mmcif)$/, ''),
        producer_rank: rank,
        producer_sample: sample,
    ])
    def identityDigest = java.security.MessageDigest.getInstance('SHA-256')
        .digest(identityDomain.getBytes('UTF-8')).encodeHex().toString()
    def sourceFormat = rawPath.getName().toLowerCase().endsWith('.pdb') ? 'pdb' : 'mmcif'
    def producerKey = "frustratometer/sources/${method}/${identityDigest}/${artifactDigest}.normalized.pdb"
    def producerStage = "protein_design:${branch}"
    def parentJobId = params.job_id?.toString()
    return tuple([
        candidate_id: proteinDesignCandidateId(parentJobId, producerStage, producerKey),
        parent_job_id: parentJobId,
        parent_workflow_id: 'protein_design',
        producer_stage: producerStage,
        producer_branch: branchAuthorities[branch].producer_branch,
        producer_candidate_key: producerKey,
        producer_method: method,
        producer_sample: sample,
        producer_rank: rank,
        producer_output_key: outputKey,
        producer_identity_sha256: identityDigest,
        producer_artifact_sha256: artifactDigest,
        source_format: sourceFormat,
        requiredness: 'required',
        checkpoint_id: 'megascale.ckpt',
        child_job_id: producer.child_job_id ?: null,
    ], rawPath)
}

process BindProteinDesignTerminalMetadata {
    label 'pyrosetta_tools'
    tag "protein-design-metadata:${candidate_meta.candidate_id}"
    stageInMode 'copy'

    input:
    tuple val(candidate_meta), path(terminal_structure)

    output:
    path "bound_${candidate_meta.candidate_id}.jsonl", topic: metadata_ch_fold_seq
    path "terminal_${candidate_meta.candidate_id}.json", emit: manifest
    path "analysis_${candidate_meta.candidate_id}.log", emit: log

    script:
    def terminalManifest = [
        schema_name: 'protein_design_terminal_candidate',
        schema_version: 1,
        candidate_id: candidate_meta.candidate_id,
        parent_job_id: candidate_meta.parent_job_id,
        parent_workflow_id: candidate_meta.parent_workflow_id,
        producer_stage: candidate_meta.producer_stage,
        producer_candidate_key: candidate_meta.producer_candidate_key,
        producer_method: candidate_meta.producer_method,
        producer_sample: candidate_meta.producer_sample,
        producer_rank: candidate_meta.producer_rank,
        producer_output_key: candidate_meta.producer_output_key,
        producer_identity_sha256: candidate_meta.producer_identity_sha256,
        producer_artifact_sha256: candidate_meta.producer_artifact_sha256,
        source_format: candidate_meta.source_format,
    ]
    def manifestBase64 = JsonOutput.toJson(terminalManifest).getBytes('UTF-8').encodeBase64().toString()
    def candidateId = candidate_meta.candidate_id.toString()
    """
    set -euo pipefail
    python3 -u /scripts/analyse_best_designs.py \
      --pdb_dir ./ --output ordinary_${candidateId}.jsonl --verbose --num_processes 1 \
      2>&1 | tee analysis_${candidateId}.log
    '${params.api_python}' '${params.code_root}/scripts/project_protein_design_metadata.py' bind-jsonl \
      --metadata-jsonl ordinary_${candidateId}.jsonl \
      --manifest-metadata-base64 '${manifestBase64}' \
      --output-jsonl bound_${candidateId}.jsonl \
      --terminal-manifest terminal_${candidateId}.json
    """
}

process ProjectProteinDesignMetadata {
    label 'CPU'
    stageInMode 'copy'

    input:
    path combined_metadata
    path terminal_manifests

    output:
    path 'all_designs.csv', emit: csv

    script:
    def manifestArguments = terminal_manifests.collect { "--terminal-manifest '${it}'" }.join(' ')
    """
    set -euo pipefail
    '${params.api_python}' '${params.code_root}/scripts/project_protein_design_metadata.py' project-csv \
      --metadata-csv '${combined_metadata}' \
      ${manifestArguments} \
      --output all_designs.csv
    """
}

process StageProteinDesignPublishStructure {
    label 'CPU'
    tag "protein-design-publish:${candidate_meta.candidate_id}"
    stageInMode 'copy'

    input:
    tuple val(candidate_meta), path(terminal_structure)

    output:
    path "candidate_${candidate_meta.candidate_id}.*", emit: structure

    script:
    def extension = candidate_meta.source_format == 'mmcif' ? 'cif' : 'pdb'
    def outputName = "candidate_${candidate_meta.candidate_id}.${extension}"
    """
    set -euo pipefail
    cp -- '${terminal_structure}' '${outputName}'
    """
}

include { PublishRFFilterStage as PublishProteinDesignRF3Stage } from '../modules/rf_filter_stage'

workflow PROTEIN_DESIGN {
    def rf3StageTasks = Channel.empty()
    def rf3StageExpected = Channel.value(0)
    def rf3StageRole = 'skipped'
    try {
        nextflow.preview.topic = true
    }
    catch (Exception e) {
    }

    def outputDirectory = params.out_dir

    if (params.run_rfd_only && (params.skip_rfd_seq || params.skip_rfd_seq_pred)) {
        error("Cannot use --run_rfd_only with skip flags --skip_rfd_seq or --skip_rfd_seq_pred. These options are contradictory.")
    }
    if (params.run_rfd_only && params.skip_rfd) {
        error("Cannot use --run_rfd_only with --skip_rfd. These options are contradictory.")
    }

    def requestedRfdDesigns = params.rfd_num_designs
    def num_batches = Math.min(params.gpus, requestedRfdDesigns).intValue()
    def batch_size = Math.ceil(requestedRfdDesigns / num_batches).intValue()
    def num_designs = num_batches * batch_size

    println("Pipeline Mode: ${params.rfd_mode}")
    println("Number of RFdiffusion designs: ${num_designs}")
    println("Number of sequences for each design: ${params.seqs_per_design}")
    println("Output Directory: ${outputDirectory}")


    def configDir = file("${outputDirectory}/configs")
    configDir.mkdirs()
    workflow.configFiles.each { configFile ->
        configFile.copyTo("${configDir}/${configFile.getName()}")
    }

    def inputsDir = file("${outputDirectory}/inputs")
    inputsDir.mkdirs()

    def migratedDirectModes = [
        'antibody_child': 'workflows/antibody_child.nf',

        'fampnn_child': 'workflows/fampnn_child.nf',
        'maturation_child': 'workflows/maturation_child.nf',
        'ppiflow_generator': 'workflows/ppiflow_generator_design.nf',
    ]
    if (params.rfd_mode in migratedDirectModes.keySet()) {
        error("${params.rfd_mode} is isolated from the core protein-design entrypoint; launch ${migratedDirectModes[params.rfd_mode]} directly")
    }
    if (params.complex_json_path) {
        error("complex_json_path jobs are isolated from the core protein-design entrypoint; launch workflows/complex_prediction.nf directly")
    }














    if (params.sequence_input || params.sequence_batch_json_path) {
        def numParallelJobs = params.num_parallel_jobs ?: 1
        println("Running sequence-based structure prediction")
        if (params.sequence_batch_json_path) {
            println("* Batch manifest: ${params.sequence_batch_json_path}")
        } else {
            println("* Sequence: ${params.sequence_input.take(50)}...")
        }
        println("* Predictor: ${params.pred_method ?: 'boltz'}")
        println("* Parallel jobs: ${numParallelJobs}")

        def seq_name = params.sequence_name ?: 'predicted'
        def parallel_jobs_ch

        if (params.sequence_batch_json_path) {
            def batchEntries = parseJsonFile(params.sequence_batch_json_path) as List
            def normalizedBatchEntries = normalizeProteinDesignSequenceBatchEntries(batchEntries)
            println("* Batch sequences: ${normalizedBatchEntries.size()}")
            parallel_jobs_ch = Channel.fromList(normalizedBatchEntries)
        } else {
            def job_indices = Channel.from(0..<numParallelJobs)

            parallel_jobs_ch = job_indices.map { idx ->
                def jobName = numParallelJobs > 1 ? "${seq_name}_job${idx}" : seq_name
                def metadata = sequenceSubmissionMetadata(
                    jobName,
                    seq_name,
                    params.sequence_input,
                    numParallelJobs > 1 ? idx : null,
                    null,
                )
                metadata.producer_submission_id = seq_name
                metadata.original_submission_identity = [id: seq_name, name: seq_name]
                tuple(metadata, params.sequence_input, jobName)
            }
        }

        structure_prediction_wf(parallel_jobs_ch)
        terminal_designs = structure_prediction_wf.out.canonical_structures.map { producer_meta, predicted ->
            def method = producer_meta.producer_method?.toString() ?: (params.pred_method ?: 'boltz').toString()
            def producer = new LinkedHashMap(producer_meta as Map)
            producer.producer_output_key = producer_meta.producer_output_key?.toString() ?:
                producer_meta.producer_artifact_key?.toString()
            proteinDesignTerminalCandidate(predicted, 'early_sequence_prediction', method, producer)
        }.ifEmpty { error('protein_design:no_candidates') }
        final_pdbs = terminal_designs.map { candidate_meta, structure -> structure }.collect()
    }
    else {


    if (!params.skip_rfd & !params.skip_rfd_seq & !params.skip_rfd_seq_pred & params.diffusion_method != 'boltzgen') {
        error("Unsupported diffusion_method='${params.diffusion_method}' in protein_design.nf; only 'boltzgen' or skip-backbone modes are supported.")
    }
    else if (params.diffusion_method == "boltzgen") {

        println("Using BoltzGen for all-atom binder generation")

        def boltzgenNumDesigns = params.get('boltzgen_num_designs') ?: 10
        def boltzgenDesignsPerJob = params.get('boltzgen_designs_per_job') ?: 100
        def boltzgenParallelMode = params.get('boltzgen_parallel_mode') == true

        PrepBoltzGenInput(
            params.boltzgen_ligand_smiles ?: '',
            params.boltzgen_ntp_type ?: '',
            params.boltzgen_scaffold_length,
            boltzgenNumDesigns,
            params.boltzgen_binding_site_residues ?: '',
            params.boltzgen_catalytic_site ?: false,
            params.boltzgen_protein_sequence ?: '',
            params.boltzgen_dna_template_seq ?: '',
            params.boltzgen_dna_primer_seq ?: '',
            params.boltzgen_secondary_structure ?: '',
            params.boltzgen_protocol ?: 'protein-anything',
            params.boltzgen_covalent_bonds ?: '',
            params.boltzgen_nanobody_framework ?: '',
            params.boltzgen_cdr_h1_length ?: '5-8',
            params.boltzgen_cdr_h2_length ?: '6-10',
            params.boltzgen_cdr_h3_length ?: '12-18',
            params.boltzgen_input_pdb ? file(params.boltzgen_input_pdb) : file("${params.code_root}/lib/NO_INPUT_PDB"),
            params.boltzgen_ligand_pdb ? file(params.boltzgen_ligand_pdb) : file("${params.code_root}/lib/NO_LIGAND_PDB"),
            params.boltzgen_dna_structure ? file(params.boltzgen_dna_structure) : file("${params.code_root}/lib/NO_DNA_STRUCT"),
            params.boltzgen_target_pdb_path ? file(params.boltzgen_target_pdb_path) : file("${params.code_root}/lib/NO_TARGET_PDB"),
        )

        def parallel_mode_set = params.containsKey('parallel_mode')
        def use_orchestrator = parallel_mode_set
            ? (params.parallel_mode == 'full_orchestrator')
            : boltzgenParallelMode
        if (use_orchestrator) {
            println("BoltzGen PARALLEL MODE: Spawning ${Math.ceil(boltzgenNumDesigns / boltzgenDesignsPerJob)} child jobs")

            def target_pdb = params.boltzgen_target_pdb_path ? file(params.boltzgen_target_pdb_path) : file("${params.code_root}/lib/NO_TARGET_PDB")

            SpawnBoltzGenJobs(
                params.job_id ?: 'unknown',
                boltzgenNumDesigns,
                boltzgenDesignsPerJob,
                PrepBoltzGenInput.out.yaml,
                target_pdb,
                params.boltzgen_mode ?: 'nanobody_binder',
                params.name ?: 'boltzgen_campaign',
            )

            WaitForBoltzGenChildren(
                params.job_id ?: 'unknown',
                SpawnBoltzGenJobs.out.result,
                params.name ?: 'boltzgen_campaign',
            )

            CollectBoltzGenOutputs(WaitForBoltzGenChildren.out.result)

            // Select once over the complete collected campaign, never per child.
            FilterBoltzGen(CollectBoltzGenOutputs.out.pdbs.collect(), CollectBoltzGenOutputs.out.jsons.collect())
            AggregateBoltzGenResults(
                params.job_id ?: 'unknown',
                FilterBoltzGen.out.pdbs.collect(),
                FilterBoltzGen.out.jsons.collect(),
                CollectBoltzGenOutputs.out.manifest,
            )

            rfd_tuples = Channel.empty()
            filt_rfd_pdbs_jsons = Channel.empty()
            filt_seq_pdbs = Channel.empty()
            seq_tuple = Channel.empty()
            analysis_input_pdbs = FilterBoltzGen.out.pdbs.flatten()
        }
        else {
            RunBoltzGen(PrepBoltzGenInput.out.yaml)

            FilterBoltzGen(RunBoltzGen.out.pdbs, RunBoltzGen.out.jsons)

            FilterBoltzGen.out.pdbs
                .flatten()
                .collect()
                .set { filt_seq_pdbs }

            FilterBoltzGen.out.pdbs
                .flatten()
                .collect()
                .set { analysis_input_pdbs }

            rfd_tuples = Channel.empty()
            filt_rfd_pdbs_jsons = Channel.empty()
            seq_tuple = Channel.empty()
        }
    }
    else if (params.skip_rfd & !params.skip_rfd_seq & !params.skip_rfd_seq_pred) {
        println("Skipping RFDiffusion stage as skip_rfd=true.")
        println("Running Sequence Design, Prediction, and Analysis stages only.")
        println("Looking for PDBs and JSONs in: ${params.skip_input_dir}")
        if (!file(params.skip_input_dir).exists()) {
            throw new FileNotFoundException("Skip input file directory not found at: ${params.skip_input_dir}. Please ensure the path is correct.")
        }
        def previous_pdbs = file("${params.skip_input_dir}").listFiles().findAll { it.name.endsWith('.pdb') }
        def previous_jsons = file("${params.skip_input_dir}").listFiles().findAll { it.name.endsWith('.json') }
        if (previous_pdbs.isEmpty()) {
            throw new FileNotFoundException("No PDB files found in directory: ${params.skip_input_dir}. Please provide PDB files to proceed with the workflow.")
        }
        if (previous_jsons.isEmpty()) {
            throw new FileNotFoundException("No JSON files found in directory: ${params.skip_input_dir}. Please provide JSON files to proceed with the workflow.")
        }
        println("Found ${previous_pdbs.size()} PDB files")
        println("Found ${previous_jsons.size()} JSON files\n")

        previous_pdbs.each { pdbFile ->
            pdbFile.copyTo("${inputsDir}/${pdbFile.getName()}")
        }
        previous_jsons.each { jsonFile ->
            jsonFile.copyTo("${inputsDir}/${jsonFile.getName()}")
        }

        Channel
            .of([previous_pdbs, previous_jsons])
            .set { rfd_pdbs_jsons }
        rebatchTuples(rfd_pdbs_jsons, 200)
            .set { filt_rfd_pdbs_jsons }
    }
    else {
        println("Skipping RFDiffusion stage as skip_rfd_seq=true or skip_rfd_seq_pred=true.")
    }
    if (params.diffusion_method == 'boltzgen') {
        println("Skipping Sequence Design stage for BoltzGen diffusion output.")
    }
    else if (!params.skip_rfd_seq & !params.skip_rfd_seq_pred & !params.run_rfd_only) {
        if (params.seq_method == "mpnn") {
            PrepMPNN(filt_rfd_pdbs_jsons)

            if (params.mpnn_relax_max_cycles > 0) {
                PrepMPNN.out.pdbs
                    .collect()
                    .flatten()
                    .buffer(size: 2, remainder: true)
                    .set { seq_input_pdbs }
            }
            else {
                PrepMPNN.out.pdbs
                    .collect()
                    .flatten()
                    .buffer(size: 10, remainder: true)
                    .set { seq_input_pdbs }
            }

            RunMPNN(seq_input_pdbs)

            CompressMPNN("mpnn", RunMPNN.out.pdbs_jsons.flatten().collect())

            rebatchTuples(RunMPNN.out.pdbs_jsons, 200)
                .set { seq_tuple }

            FilterMPNN(seq_tuple)
            FilterMPNN.out.pdbs
                .flatten()
                .collect()
                .set { filt_seq_pdbs }
        }
        else if (params.seq_method == "fampnn") {
            rebatchTuples(filt_rfd_pdbs_jsons, 10)
                .set { fampnn_prep_input_tuple }

            PrepFAMPNN(fampnn_prep_input_tuple)
            PrepFAMPNN.out.csv
                .collectFile(name: 'merged_results.csv', keepHeader: true)
                .set { mega_csv }

            PrepFAMPNN.out.pdbs
                .collect()
                .map { allPdbs -> partitionGpuBatches(allPdbs, params.gpus) }
                .flatten()
                .groupTuple()
                .set { fampnn_pdbs }

            def default_gpu = params.pinned_gpus ? params.pinned_gpus.toString().split(',')[0].trim().toInteger() : (params.gpu_id ?: 0)
            fampnn_pdbs
                .combine(mega_csv)
                .map { batch_id, pdbs, csv -> [batch_id, FampnnAnalysisPolicy.stagePrepared(params, pdbs), csv, default_gpu] }
                .set { fampnn_input }

            if (params.rfd_mode in ['binder_denovo', 'binder_foldconditioning', 'binder_motifscaffolding', 'binder_partialdiffusion']) {
                RunFAMPNN(fampnn_input, 'A', FampnnAnalysisPolicy.forWorkflow(params, 'protein_design', 'binder_role_residues'))
            }
            else {
                RunFAMPNN(fampnn_input, 'all_chains', FampnnAnalysisPolicy.forWorkflow(params, 'protein_design', 'declared_protein_inputs'))
            }

            CompressFAMPNN("fampnn", RunFAMPNN.out.pdbs_jsons.flatten().collect())

            rebatchTuples(RunFAMPNN.out.pdbs_jsons, 200)
                .set { seq_tuple }

            FilterFAMPNN(seq_tuple)
            FilterFAMPNN.out.pdbs
                .flatten()
                .collect()
                .set { filt_seq_pdbs }
        }
        else {
            error("Not a valid sequence assignment method")
        }
    }
    else if (!params.skip_rfd_seq_pred & !params.run_rfd_only) {
        println("Skipping Sequence Design stage as skip_rfd_seq=true.")
        println("Running Prediction and Analysis stages only.")
        println("Looking for PDBs in: ${params.skip_input_dir}")

        def inputPath = file(params.skip_input_dir)
        if (!inputPath.exists()) {
            throw new FileNotFoundException("Skip input path not found at: ${params.skip_input_dir}. Please ensure the path is correct.")
        }

        def pdbs_for_pred = []
        if (inputPath.isFile()) {
            if (inputPath.name.endsWith('.pdb')) {
                pdbs_for_pred = [inputPath]
                println("Using single PDB file: ${inputPath.name}")
            }
            else {
                throw new FileNotFoundException("Input file must be a .pdb file: ${params.skip_input_dir}")
            }
        }
        else {
            pdbs_for_pred = inputPath.listFiles().findAll { it.name.endsWith('.pdb') }
            if (pdbs_for_pred.isEmpty()) {
                throw new FileNotFoundException("No PDB files found in directory: ${params.skip_input_dir}. Please provide PDB files to proceed with the workflow.")
            }
            println("Found ${pdbs_for_pred.size()} PDB files in directory")
        }

        pdbs_for_pred.each { pdbFile ->
            pdbFile.copyTo("${inputsDir}/${pdbFile.getName()}")
        }

        Channel
            .of(pdbs_for_pred)
            .set { filt_seq_pdbs }
    }
    else if (params.skip_rfd_seq_pred) {
        println("Skipping Sequence Design stage as skip_rfd_seq_pred=true.")
    }
    else {
        println("Skipping Sequence Design stage as run_rfd_only=true.")
    }
    if (!params.skip_rfd_seq_pred && !params.run_rfd_only && !params.skip_pred && params.diffusion_method != 'boltzgen') {
        if (params.rfd_mode in ['binder_denovo', 'binder_foldconditioning', 'binder_motifscaffolding', 'binder_partialdiffusion']) {
            if (params.uncropped_target_pdb) {
                def uncroppedPDBfile = file(params.uncropped_target_pdb)
                if (!uncroppedPDBfile.exists()) {
                    throw new FileNotFoundException("Uncropped target PDB file not found at path: ${params.uncropped_target_pdb}. Please ensure the file exists and the path is correct.")
                }
                MergeUncroppedTarget(filt_seq_pdbs, uncroppedPDBfile).set { pred_input_pdbs }
            }
            else {
                filt_seq_pdbs.set { pred_input_pdbs }
            }
        }
        else {
            filt_seq_pdbs.set { pred_input_pdbs }
        }
        if (params.pred_method == "boltz") {
            PrepBoltz(pred_input_pdbs)

            PrepBoltz.out.yamls
                .collect()
                .map { allPdbs -> partitionGpuBatches(allPdbs, params.gpus) }
                .flatten()
                .groupTuple()
                .set { pred_input_tuple }

            RunBoltz(pred_input_tuple)

            rebatchTuples(RunBoltz.out.pdbs_jsons, 200)
                .set { boltz_tuple }

            if (params.rfd_mode in ['binder_denovo', 'binder_foldconditioning', 'binder_motifscaffolding', 'binder_partialdiffusion']) {
                AlignBoltz(boltz_tuple, filt_seq_pdbs, 'binder')
            }
            else {
                AlignBoltz(boltz_tuple, filt_seq_pdbs, 'monomer')
            }
            CompressBoltz("boltz", AlignBoltz.out.pdbs_jsons.flatten().collect())

            FilterBoltz(AlignBoltz.out.pdbs_jsons)
            FilterBoltz.out.pdbs
                .flatten()
                .collect()
                .set { analysis_input_pdbs }
        }
        else if (params.pred_method == "rf3") {
            println("Using RosettaFold3 (Foundry) for structure prediction")

            pred_input_pdbs
                .collect()
                .map { allPdbs -> partitionGpuBatches(allPdbs, params.gpus) }
                .flatten()
                .groupTuple()
                .set { pred_input_tuple }

            RunRF3(pred_input_tuple)

            rebatchTuples(RunRF3.out.structures_metadata, 200)
                .set { rf3_tuple }

            FilterRF3(rf3_tuple)
            rf3StageTasks = FilterRF3.out.stage_receipt
            rf3StageExpected = rf3_tuple.count()
            rf3StageRole = 'selected_publication'
            FilterRF3.out.structures
                .flatten()
                .collect()
                .set { analysis_input_pdbs }
        }
        else {
            error("Not a valid structure prediction method. Choose from: boltz, rf3, protenix")
        }
    }
    else if (!params.run_rfd_only && params.diffusion_method != 'boltzgen') {
        println("Skipping Structure Prediction stage as skip_rfd_seq_pred=true.")
        println("Running Analysis Stage only")
        def skipInputDir = params.get('skip_input_dir')
        if (!skipInputDir) {
            throw new IllegalArgumentException("skip_input_dir is required when skip_rfd_seq_pred=true and analysis-only mode is selected")
        }
        println("Looking for PDBs in: ${skipInputDir}")
        def inputPath = file(skipInputDir)
        if (!inputPath.exists()) {
            throw new FileNotFoundException("Skip input file path not found at: ${skipInputDir}. Please ensure the path is correct.")
        }

        def pdbs_for_analysis = []
        if (inputPath.isFile()) {
            if (inputPath.name.endsWith('.pdb')) {
                pdbs_for_analysis = [inputPath]
                println("Using single PDB file: ${inputPath.name}")
            }
            else {
                throw new IllegalArgumentException("Input file must be a .pdb file: ${skipInputDir}")
            }
        }
        else {
            pdbs_for_analysis = inputPath.listFiles().findAll { it.name.endsWith('.pdb') }
            if (pdbs_for_analysis.isEmpty()) {
                throw new FileNotFoundException("No PDB files found in directory: ${skipInputDir}. Please provide PDB files to proceed with the workflow.")
            }
            println("Found ${pdbs_for_analysis.size()} PDB files")
        }

        pdbs_for_analysis.each { pdbFile ->
            pdbFile.copyTo("${inputsDir}/${pdbFile.getName()}")
        }

        Channel
            .of(pdbs_for_analysis)
            .set { analysis_input_pdbs }
    }
    else if (params.diffusion_method == 'boltzgen') {
        println("Skipping Structure Prediction stage for BoltzGen diffusion output.")
    }
    else {
        println("Skipping Structure Prediction stage as run_rfd_only=true.")
    }

    if (!params.run_rfd_only) {
        def terminalBranch = (
            params.diffusion_method == 'boltzgen'
                ? (((params.containsKey('parallel_mode') && params.parallel_mode == 'full_orchestrator') || params.boltzgen_parallel_mode == true)
                    ? 'boltzgen_child' : 'boltzgen_direct')
                : (params.skip_rfd_seq_pred == true || params.skip_pred == true)
                    ? 'analysis_import'
                    : params.skip_rfd_seq == true
                        ? 'skip_rfd_seq'
                        : params.skip_rfd == true
                            ? 'skip_rfd'
                            : params.pred_method == 'boltz'
                                    ? 'boltz_terminal'
                                    : params.pred_method == 'rf3'
                                        ? 'rf3_terminal'
                                        : 'protenix_terminal'
        )
        def terminalMethod = params.diffusion_method == 'boltzgen'
            ? 'boltzgen'
            : (terminalBranch == 'analysis_import' ? 'import' : params.pred_method.toString())
        terminal_designs = analysis_input_pdbs
            .flatten()
            .map { pdb -> proteinDesignTerminalCandidate(pdb, terminalBranch, terminalMethod) }
            .ifEmpty { if (params.get('core_protein_scientific_contract') != 1) error('protein_design:no_candidates') }
        def projected_terminal_pdbs = terminal_designs.map { candidate_meta, structure -> structure }
        final_pdbs = projected_terminal_pdbs.collect()
    }
    else {
        println("Skipping Analysis stage as run_rfd_only=true.")
    }
    }

    // Bind canonical identity to each candidate's ordinary metadata while the
    // scheduler still owns the typed tuple. This projection is required even
    // when PyTorch Frustratometer itself is disabled so ordinary Design ingestion keeps
    // the same deterministic identity contract.
    BindProteinDesignTerminalMetadata(terminal_designs)
    StageProteinDesignPublishStructure(terminal_designs)
    StageProteinDesignPublishStructure.out.structure.collect().set { published_final_structures }

    channel.topic('metadata_ch_fold')
        .flatten()
        .collectFile(name: "metadata_fold.jsonl", newLine: true)
        .ifEmpty { file("${params.code_root}/lib/empty-meta-fold.jsonl") }
        .set { metadata_fold }
    channel.topic('metadata_ch_fold_seq')
        .flatten()
        .collectFile(name: "metadata_fold_seq.jsonl", newLine: true)
        .ifEmpty { file("${params.code_root}/lib/empty-meta-seq.jsonl") }
        .set { metadata_fold_seq }

    CombineMetadata(metadata_fold, metadata_fold_seq).csv.set { all_designs_metadata }
    BindProteinDesignTerminalMetadata.out.manifest.toList().set { terminal_candidate_manifests }
    if (params.get('core_protein_scientific_contract') == 1) {
        PublishProteinDesignRF3Stage('protein_design', 'rf3_prediction_filter', rf3StageRole, rf3StageExpected, rf3StageTasks.toList(), rf3StageRole == 'selected_publication' ? terminal_candidate_manifests : Channel.value([]))
    }
    ProjectProteinDesignMetadata(all_designs_metadata, terminal_candidate_manifests)
    projected_design_metadata = ProjectProteinDesignMetadata.out.csv

    if (params.sequence_input || params.sequence_batch_json_path) {
        rfd_count = 0
        filter_rfd_count = 0
        seq_count = 0
        filter_seq_count = 0
        countPdbFiles(final_pdbs).set { filter_pred_count }
    }
    else if (params.run_rfd_only) {
        countPdbFiles(rfd_tuples).set { rfd_count }
        countPdbFiles(final_pdbs).set { filter_rfd_count }
        seq_count = 0
        filter_seq_count = 0
        filter_pred_count = 0
    }
    else if (params.skip_rfd_seq_pred) {
        rfd_count = 0
        filter_rfd_count = 0
        seq_count = 0
        filter_seq_count = 0
        filter_pred_count = 0
    }
    else if (params.skip_rfd_seq) {
        rfd_count = 0
        filter_rfd_count = 0
        seq_count = 0
        filter_seq_count = 0
        countPdbFiles(analysis_input_pdbs).set { filter_pred_count }
    }
    else if (params.skip_rfd) {
        rfd_count = 0
        filter_rfd_count = 0
        countPdbFiles(seq_tuple).set { seq_count }
        countPdbFiles(filt_seq_pdbs).set { filter_seq_count }
        countPdbFiles(analysis_input_pdbs).set { filter_pred_count }
    }
    else {
        countPdbFiles(rfd_tuples).set { rfd_count }
        countPdbFiles(filt_rfd_pdbs_jsons).set { filter_rfd_count }
        countPdbFiles(seq_tuple).set { seq_count }
        countPdbFiles(filt_seq_pdbs).set { filter_seq_count }
        countPdbFiles(analysis_input_pdbs).set { filter_pred_count }
    }

    PublishResults(
        published_final_structures,
        projected_design_metadata,
        rfd_count,
        filter_rfd_count,
        seq_count,
        filter_seq_count,
        filter_pred_count,
    )
    final_structures = final_pdbs

    if (params.get('run_frustratometer', false) == true) {
        if (!params.job_id) error('PyTorch Frustratometer parent execution requires --job_id')
        def settingsText = (params.get('frustratometer_settings', null) ?: '{}').toString()
        def settingsBase64 = settingsText.getBytes('UTF-8').encodeBase64().toString()
        FrustratometerParentFanout(
            terminal_designs,
            Channel.value(params.job_id.toString()),
            Channel.value('protein_design'),
            Channel.value(settingsBase64),
        )
        frustratometer_results = FrustratometerParentFanout.out.receipt
    }
    else {
        frustratometer_results = Channel.empty()
    }
    workflow.onComplete {
        def logFile = file('.nextflow.log')
        def outputDir = file(outputDirectory)
        if (logFile.exists()) {
            logFile.copyTo(outputDir.resolve('nextflow.log'))
        }
    }

    emit:
    final_structures
    terminal_designs
    frustratometer_results
}

def collectInputFiles(params) {
    def inputs = []

    if (params.rfd_mode in [
        'binder_denovo',
        'binder_foldcond',
        'binder_motifscaff',
        'binder_partialdiff',
        'monomer_motifscaff',
        'monomer_partialdiff',
    ]) {
        if (params.rfd_input_pdb) {
            inputs << file(params.rfd_input_pdb)
        }
    }

    if (params.rfd_mode in ['binder_foldcond', 'monomer_foldcond']) {
        if (params.rfd_scaffold_dir) {
            inputs << file(params.rfd_scaffold_dir)
        }
    }
    if (params.rfd_mode == 'binder_foldcond') {
        if (params.rfd_target_ss) {
            inputs << file(params.rfd_target_ss)
        }
        if (params.rfd_target_adj) {
            inputs << file(params.rfd_target_adj)
        }
    }

    return inputs
}

def parseJsonFile(rawPath) {
    return new groovy.json.JsonSlurper().parse(file(rawPath))
}

def rebatchTuples(inputChannel, batchSize = 50) {
    return inputChannel
        .transpose()
        .buffer(size: batchSize, remainder: true)
        .map { pairs ->
            def firstElements = pairs.collect { pair -> pair[0] }
            def secondElements = pairs.collect { pair -> pair[1] }
            [firstElements, secondElements]
        }
}

def partitionGpuBatches(allPdbs, gpus) {
    def totalSize = allPdbs.size()
    if (totalSize == 0) {
        return []
    }
    def batchCount = Math.max(1, Math.min((gpus ?: 1) as int, totalSize))
    def batchSize = (totalSize / batchCount).doubleValue()
    def index = 0
    def batches = allPdbs.collect { pdb ->
        def position = index
        index = index + 1
        def batchId = (position / batchSize).intValue()
        [batchId, pdb]
    }
    return batches
}

def countResidues(pdbFile) {
    def residueSet = new HashSet()

    pdbFile.eachLine { line ->
        if (line.startsWith("ATOM  ") || line.startsWith("HETATM")) {
            if (line.length() >= 26) {
                def chainId = line.substring(21, 22)
                def residueNumber = line.substring(22, 26).trim()
                def residueName = line.substring(17, 20).trim()
                residueSet.add("${chainId}_${residueNumber}_${residueName}")
            }
        }
    }

    return residueSet.size()
}

def partitionGpuBatchesByNumRes(allPdbs, gpus) {
    def sortedPdbs = allPdbs.sort { pdb -> countResidues(pdb) }
    return partitionGpuBatches(sortedPdbs, gpus)
}

def countPdbFiles(inputChannel) {
    return inputChannel
        .flatten()
        .collect()
        .map { files ->
            files.findAll { fileObj ->
                def name = fileObj.toString()
                name.endsWith('.pdb') || name.endsWith('.cif.gz') || name.endsWith('.cif')
            }.size()
        }
        .ifEmpty(0)
}

// Direct entry point for the legacy/core protein-design workflow.
workflow {
    PROTEIN_DESIGN()
}
