/** Lock-driven EPI2ME Labs workflow runner and BMS canonical output adapter. */

def shellQuote(value) {
    String text = value == null ? '' : value.toString()
    return "'${text.replace("'", "'\"'\"'")}'"
}

include { ngsResultPublishMode } from './publication'

process RunEpi2meWorkflow {
    label 'wf_clone'
    publishDir "${params.out_dir}/epi2me", mode: "${ngsResultPublishMode(workflow.workDir, params.out_dir)}", saveAs: { name -> name ==~ /.*\.(bam|bai|vcf|fasta|fa|fna|fastq|fq)(\.gz)?$/ ? name : null }
    publishDir "${params.out_dir}/epi2me", mode: 'copy', saveAs: { name -> name == 'epi2me_out' || name ==~ /.*\.(bam|bai|vcf|fasta|fa|fna|fastq|fq)(\.gz)?$/ ? null : name }
    tag { "epi2me_${workflow_id}" }

    input:
    val workflow_id
    path reads_input
    val input_format
    val reference_fasta

    output:
    env published_directory, emit: out
    path "epi2me_out/**", type: 'file', hidden: true, emit: publication_files
    path "epi2me.log", emit: log
    path "runtime_provenance.json", emit: runtime_provenance

    script:
    def wfId = workflow_id.toString().trim()
    def codeRoot = params.code_root ?: projectDir
    def lockPath = (params.epi2me_runtime_lock ?: "${codeRoot}/config/ngs/epi2me/${wfId}.lock.json").toString()
    def runtimeLock = new groovy.json.JsonSlurper().parse(new File(lockPath))
    def apiPython = shellQuote(params.api_python ?: System.getenv("BMS_API_PYTHON") ?: "python3")
    def validator = shellQuote("${codeRoot}/scripts/validate_epi2me_runtime.py")
    def lock = shellQuote(lockPath)
    def nxfHome = (params.epi2me_nxf_home ?: params.wf_clone_nxf_home ?: System.getenv("NXF_HOME") ?: "${System.getenv('HOME')}/.nextflow").toString()
    def nestedMemory = task.memory ? "-executor.memory ${shellQuote(task.memory.toString())}" : ''
    def sampleName = (params.epi2me_sample ?: params.name ?: (params.job_id ? "nanopore_${params.job_id}" : "nanopore"))
        .toString()
        .replaceAll(/[^A-Za-z0-9._-]/, "_")
    def includeOptFlag = params.epi2me_include_optional_containers == true ? '--include-optional' : ''
    def fmt = input_format.toString().trim().toLowerCase()
    if (wfId == 'wf_somatic_variation' && fmt != 'bam') {
        throw new IllegalArgumentException('wf_somatic_variation requires aligned BAM input (--bam_tumor); FASTQ is not supported')
    }
    def readsFlag = (wfId == 'wf_somatic_variation') ? "--bam_tumor ${shellQuote(reads_input.toString())}" : (fmt == 'bam' ? "--bam ${shellQuote(reads_input.toString())}" : "--fastq ${shellQuote(reads_input.toString())}")
    def refPath = reference_fasta ? reference_fasta.toString().trim() : ''

    def wfArgs = []
    if (wfId == 'wf_bacterial_genomes') {
        if (params.epi2me_isolate != false) { wfArgs << '--isolate' }
        if (params.epi2me_run_prokka == true) { wfArgs << '--run_prokka' }
        if (params.epi2me_run_bakta == true) { wfArgs << '--run_bakta' }
        if (params.epi2me_run_amr == true) { wfArgs << '--amr' }
        if (params.epi2me_run_mlst == true) { wfArgs << '--mlst' }
        if (params.epi2me_flye_genome_size) { wfArgs << "--flye_genome_size ${shellQuote(params.epi2me_flye_genome_size)}" }
        if (refPath) { wfArgs << "--reference ${shellQuote(refPath)}" }
    } else if (wfId == 'wf_amplicon') {
        if (params.epi2me_min_len != null) { wfArgs << "--min_len ${params.epi2me_min_len}" }
        if (params.epi2me_max_len != null) { wfArgs << "--max_len ${params.epi2me_max_len}" }
        if (params.epi2me_min_qscore != null) { wfArgs << "--min_qscore ${params.epi2me_min_qscore}" }
        if (params.epi2me_variant_calling == false) { wfArgs << '--variant_calling false' }
        if (params.epi2me_medaka_model) { wfArgs << "--medaka_model ${shellQuote(params.epi2me_medaka_model)}" }
        if (refPath) { wfArgs << "--reference ${shellQuote(refPath)}" }
    } else if (wfId == 'wf_aav_qc') {
        if (refPath) { wfArgs << "--ref_transgene_plasmid ${shellQuote(refPath)}" }
        if (params.epi2me_ref_host) { wfArgs << "--ref_host ${shellQuote(params.epi2me_ref_host)}" }
        if (params.epi2me_ref_helper) { wfArgs << "--ref_helper ${shellQuote(params.epi2me_ref_helper)}" }
        if (params.epi2me_ref_rep_cap) { wfArgs << "--ref_rep_cap ${shellQuote(params.epi2me_ref_rep_cap)}" }
        if (params.epi2me_itr1_start != null) { wfArgs << "--itr1_start ${params.epi2me_itr1_start}" }
        if (params.epi2me_itr1_end != null) { wfArgs << "--itr1_end ${params.epi2me_itr1_end}" }
        if (params.epi2me_itr2_start != null) { wfArgs << "--itr2_start ${params.epi2me_itr2_start}" }
        if (params.epi2me_itr2_end != null) { wfArgs << "--itr2_end ${params.epi2me_itr2_end}" }
    } else if (wfId == 'wf_metagenomics') {
        if (params.epi2me_classifier) { wfArgs << "--classifier ${shellQuote(params.epi2me_classifier)}" }
        if (params.epi2me_database_set) { wfArgs << "--database_set ${shellQuote(params.epi2me_database_set)}" }
        if (params.epi2me_database_dir) { wfArgs << "--database ${shellQuote(params.epi2me_database_dir)}" }
        if (params.epi2me_run_amr == true) { wfArgs << '--amr' }
        if (refPath) { wfArgs << "--reference ${shellQuote(refPath)}" }
    } else if (wfId == 'wf_16s') {
        if (params.epi2me_classifier) { wfArgs << "--classifier ${shellQuote(params.epi2me_classifier)}" }
        if (params.epi2me_database_set) { wfArgs << "--database_set ${shellQuote(params.epi2me_database_set)}" }
        if (params.epi2me_database_dir) { wfArgs << "--database ${shellQuote(params.epi2me_database_dir)}" }
        if (refPath) { wfArgs << "--reference ${shellQuote(refPath)}" }
    } else if (wfId == 'wf_transcriptomes') {
        if (refPath) { wfArgs << "--ref_genome ${shellQuote(refPath)}" }
        if (params.epi2me_ref_annotation) { wfArgs << "--ref_annotation ${shellQuote(params.epi2me_ref_annotation)}" }
        if (params.epi2me_direct_rna == true) { wfArgs << '--direct_rna' }
    } else if (wfId == 'wf_single_cell') {
        if (params.epi2me_database_dir) {
            wfArgs << "--ref_genome_dir ${shellQuote(params.epi2me_database_dir)}"
        } else if (refPath) {
            if (!new File(refPath).isDirectory()) {
                throw new IllegalArgumentException("wf_single_cell requires --epi2me_database_dir pointing to a CellRanger/10x reference directory, not a single FASTA file: ${refPath}")
            }
            wfArgs << "--ref_genome_dir ${shellQuote(refPath)}"
        }
        if (params.epi2me_ref_annotation) { wfArgs << "--ref_annotation ${shellQuote(params.epi2me_ref_annotation)}" }
        if (params.epi2me_kit_name) { wfArgs << "--kit_name ${shellQuote(params.epi2me_kit_name)}" }
        if (params.epi2me_kit_version) { wfArgs << "--kit_version ${shellQuote(params.epi2me_kit_version)}" }
        if (params.epi2me_expected_cells != null) { wfArgs << "--expected_cells ${params.epi2me_expected_cells}" }
    } else if (wfId == 'wf_human_variation') {
        if (refPath) { wfArgs << "--ref ${shellQuote(refPath)}" }
        if (params.epi2me_snp == true) { wfArgs << '--snp' }
        if (params.epi2me_sv == true) { wfArgs << '--sv' }
        if (params.epi2me_cnv == true) { wfArgs << '--cnv' }
        if (params.epi2me_str == true) { wfArgs << '--str' }
        if (params.epi2me_mod == true) { wfArgs << '--mod' }
    } else if (wfId == 'wf_somatic_variation') {
        if (refPath) { wfArgs << "--ref ${shellQuote(refPath)}" }
        if (params.epi2me_bam_normal) { wfArgs << "--bam_normal ${shellQuote(params.epi2me_bam_normal)}" }
        if (params.epi2me_tumor_only == true) { wfArgs << '--tumor_only' }
        if (params.epi2me_sv == true) { wfArgs << '--sv' }
        if (params.epi2me_mod == true) { wfArgs << '--mod' }
    }
    def extraWfArgs = wfArgs.join(' ')
    def maxMemArg = task.memory ? "--max-memory ${shellQuote(task.memory.toString())}" : ''

    """
    set -euo pipefail
    export published_directory="\$PWD/epi2me_out"
    export NXF_OFFLINE=true
    export NXF_DISABLE_CHECK_LATEST=true
    export NXF_DOCKER_ENABLED=false
    export NXF_SINGULARITY_ENABLED=true
    export NXF_APPTAINER_ENABLED=false
    export NXF_HOME=${shellQuote(nxfHome)}
    export NXF_VER=${shellQuote(runtimeLock.nextflow.version)}
    export NXF_DIST="\${NXF_HOME}/framework"
    mkdir -p "\${NXF_HOME}" epi2me_out

    # Single validator invocation: validates lock, writes provenance + container config in one pass.
    ${apiPython} ${validator} \
        --lock ${lock} \
        ${includeOptFlag} \
        --max-cpus ${task.cpus} \
        ${maxMemArg} \
        --emit-container-config epi2me-container.config \
        --output runtime_provenance.json

    export NXF_SINGULARITY_CACHEDIR="\$(jq -r '.containers.cache_dir' runtime_provenance.json)"
    resolved_nextflow="\$(jq -r '.nextflow.executable' runtime_provenance.json)"
    resolved_source="\$(jq -r '.source.path' runtime_provenance.json)"

    set +e
    "\${BMS_NEXTFLOW_EXECUTABLE:-\${resolved_nextflow}}" -log epi2me.log run "\${resolved_source}" \
        -offline \
        -executor.cpus ${task.cpus} ${nestedMemory} \
        -profile singularity \
        -c "\$PWD/epi2me-container.config" \
        -w epi2me_work \
        --disable_ping \
        --threads ${task.cpus} \
        --sample ${shellQuote(sampleName)} \
        --out_dir epi2me_out \
        ${readsFlag} \
        ${extraWfArgs}
    epi2me_rc=\$?
    set -e
    if [[ \${epi2me_rc} -ne 0 ]]; then
        if [[ -f epi2me.log ]]; then
            echo "=== epi2me.log (last 80 lines) ===" >&2
            tail -n 80 epi2me.log >&2 || true
        fi
        printf 'EPI2ME workflow %s failed (exit=%s)\n' "${wfId}" "\${epi2me_rc}" >&2
        exit "\${epi2me_rc}"
    fi
    """
}

process Epi2meWorkflowAdapter {
    label 'fastq_qc_cpu'
    publishDir "${params.out_dir}/epi2me/adapter", mode: 'copy'
    tag { "epi2me_adapter_${workflow_id}" }

    input:
    val workflow_id
    path result_root
    path runtime_provenance
    val source_bam
    val source_bai
    val reference_fasta
    val input_mode

    output:
    path "epi2me_adapter_summary.json", emit: summary
    path "sequence_qc_manifest.json", emit: sequence_qc_manifest
    path "qc_manifest.json", emit: qc_manifest
    path "igv_track_config.json", emit: igv_track_config
    path "epi2me_artifacts/**", optional: true, emit: staged_artifacts

    script:
    def wfId = workflow_id.toString().trim()
    def codeRoot = params.code_root ?: projectDir
    def adapter = shellQuote("${codeRoot}/scripts/adapt_epi2me_workflow.py")
    def sampleName = (params.epi2me_sample ?: params.name ?: (params.job_id ? "nanopore_${params.job_id}" : "nanopore"))
        .toString()
        .replaceAll(/[^A-Za-z0-9._-]/, "_")
    def jobId = (params.job_id ?: 'local').toString()
    def pod5Arg = params.pod5_dir ? "--pod5-dir ${shellQuote(params.pod5_dir)}" : ''
    def blow5Arg = params.blow5_path ? "--blow5-path ${shellQuote(params.blow5_path)}" : ''
    def slow5Arg = params.slow5_path ? "--slow5-path ${shellQuote(params.slow5_path)}" : ''
    def bamArg = source_bam ? "--source-bam ${shellQuote(source_bam)}" : ''
    def baiArg = source_bai ? "--source-bai ${shellQuote(source_bai)}" : ''
    def refArg = reference_fasta ? "--reference-fasta ${shellQuote(reference_fasta)}" : ''

    """
    set -euo pipefail
    python3 ${adapter} \
        --workflow-id ${shellQuote(wfId)} \
        --result-root "\$(realpath ${result_root})" \
        --output-dir "\$PWD" \
        --runtime-provenance "\$(realpath ${runtime_provenance})" \
        --sample ${shellQuote(sampleName)} \
        --job-id ${shellQuote(jobId)} \
        --input-mode ${shellQuote(input_mode)} \
        ${pod5Arg} \
        ${blow5Arg} \
        ${slow5Arg} \
        ${bamArg} \
        ${baiArg} \
        ${refArg}
    """
}
