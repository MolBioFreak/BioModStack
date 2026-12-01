/** Immutable P3 wrapper and adapter for the pinned wf-clone-validation runtime. */

def shellQuote(value) {
    String text = value == null ? '' : value.toString()
    return "'${text.replace("'", "'\"'\"'")}'"
}

include { ngsResultPublishMode } from './publication'

process RunCloneValidation {
    label 'wf_clone'
    publishDir "${params.out_dir}/assembly", mode: "${ngsResultPublishMode(workflow.workDir, params.out_dir)}", saveAs: { name -> name ==~ /.*\.(bam|bai|fasta|fa|fastq|fq)(\.gz)?$/ ? name : null }
    publishDir "${params.out_dir}/assembly", mode: 'copy', saveAs: { name -> name == 'wf_clone_out' || name ==~ /.*\.(bam|bai|fasta|fa|fastq|fq)(\.gz)?$/ ? null : name }
    tag "clone_validation"

    input:
    tuple path(bam), val(reference_fasta)

    output:
    env published_directory, emit: out
    path "wf_clone_out/**", type: 'file', hidden: true, emit: publication_files
    path "wf_clone.log", emit: log
    path "runtime_provenance.json", emit: runtime_provenance
    path "input_model_provenance.json", emit: input_model_provenance
    path "wf_clone_out/wf-clone-validation-report.html", emit: report
    path "wf_clone_out/sample_status.txt", emit: sample_status

    script:
    def sampleName = (params.wf_clone_sample ?: params.name ?: (params.job_id ? "nanopore_${params.job_id}" : "nanopore"))
        .toString()
        .replaceAll(/[^A-Za-z0-9._-]/, "_")
    def approxSize = (params.wf_clone_approx_size ?: 7000) as Integer
    def assmCoverage = (params.wf_clone_assm_coverage ?: 60) as Integer
    def minQuality = (params.wf_clone_min_quality != null ? params.wf_clone_min_quality : 9) as Integer
    def trimLength = (params.wf_clone_trim_length ?: 0) as Integer
    def assemblyTool = (params.wf_clone_assembly_tool ?: 'flye').toString().trim()
    def codeRoot = params.code_root ?: projectDir
    def lockPath = (params.wf_clone_runtime_lock ?: "${codeRoot}/config/ngs/wf_clone_validation_v1.8.4.lock.json").toString()
    def runtimeLock = new groovy.json.JsonSlurper().parse(new File(lockPath))
    def basecallerModel = (params.wf_clone_basecaller_model ?: runtimeLock.models.default).toString().trim()
    def allowedAssemblyTools = ['flye', 'canu'] as Set
    def allowedModels = runtimeLock.models.accepted_upstream_ids as Set
    if (!allowedAssemblyTools.contains(assemblyTool)) {
        error("Unsupported --wf_clone_assembly_tool '${assemblyTool}'. Supported exact values: ${allowedAssemblyTools.join(', ')}")
    }
    if (!allowedModels.contains(basecallerModel)) {
        error("Unsupported --wf_clone_basecaller_model '${basecallerModel}'. Supported exact identities: ${allowedModels.join(', ')}")
    }
    def largeConstruct = params.wf_clone_large_construct ? '--large_construct' : ''
    def flyeQuality = (params.wf_clone_flye_quality ?: 'nano-hq').toString().trim()
    def allowedFlyeQualities = ['nano-hq', 'nano-corr', 'nano-raw'] as Set
    if (!allowedFlyeQualities.contains(flyeQuality)) {
        error("Unsupported --wf_clone_flye_quality '${flyeQuality}'.")
    }
    def nonUniformCoverage = params.wf_clone_non_uniform_coverage ? '--non_uniform_coverage' : ''
    def canuFast = params.wf_clone_canu_fast ? '--canu_fast' : ''
    def cutsiteMismatch = (params.wf_clone_cutsite_mismatch != null ? params.wf_clone_cutsite_mismatch : 1) as Integer
    def primerMismatch = (params.wf_clone_primer_mismatch != null ? params.wf_clone_primer_mismatch : 2) as Integer
    def expectedCoverage = (params.wf_clone_expected_coverage != null ? params.wf_clone_expected_coverage : 95) as BigDecimal
    def expectedIdentity = (params.wf_clone_expected_identity != null ? params.wf_clone_expected_identity : 99) as BigDecimal
    if (cutsiteMismatch < 0 || cutsiteMismatch > 10 || primerMismatch < 0 || primerMismatch > 10 || expectedCoverage < 0 || expectedCoverage > 100 || expectedIdentity < 0 || expectedIdentity > 100) {
        error('wf_clone thresholds are out of range: mismatch counts must be 0–10; coverage and identity must be 0–100')
    }
    def primersPath = (params.wf_clone_primers ?: '').toString().trim()
    def insertReferencePath = (params.wf_clone_insert_reference ?: '').toString().trim()
    def hostReferencePath = (params.wf_clone_host_reference ?: '').toString().trim()
    def regionsBedfilePath = (params.wf_clone_regions_bedfile ?: '').toString().trim()
    def primersArg = primersPath ? "--primers ${shellQuote(primersPath)}" : ''
    def insertReferenceArg = insertReferencePath ? "--insert_reference ${shellQuote(insertReferencePath)}" : ''
    def hostReferenceArg = hostReferencePath ? "--host_reference ${shellQuote(hostReferencePath)}" : ''
    def regionsBedfileArg = regionsBedfilePath ? "--regions_bedfile ${shellQuote(regionsBedfilePath)}" : ''
    def referencePath = reference_fasta ? reference_fasta.toString().trim() : ''
    // Without an expected sequence the pipeline assembles and annotates only.
    def fullReferenceArg = referencePath ? "--full_reference ${shellQuote(referencePath)}" : ''
    def assemblyOnly = referencePath ? 'false' : 'true'
    def apiPython = shellQuote(params.api_python ?: System.getenv("BMS_API_PYTHON") ?: "python3")
    // The nested executor consumes this task's existing scheduler allocation;
    // it must not independently guess host memory/CPU or reserve another slot.
    def nestedMemory = task.memory ? "-executor.memory ${shellQuote(task.memory.toString())}" : ''
    def modelValidator = shellQuote("${codeRoot}/scripts/validate_clone_input_model.py")
    def validator = shellQuote("${codeRoot}/scripts/validate_wf_clone_runtime.py")
    def lock = shellQuote(lockPath)
    def wfCloneSingularityCache = "\$(${apiPython} ${validator} --lock ${lock} --resolve containers.cache_dir)"
    def wfCloneNxfHome = (params.wf_clone_nxf_home ?: System.getenv("NXF_HOME") ?: "${System.getenv('HOME')}/.nextflow").toString()
    """
    set -euo pipefail
    export published_directory="\$PWD/wf_clone_out"
    export NXF_OFFLINE=true
    export NXF_DISABLE_CHECK_LATEST=true
    export NXF_DOCKER_ENABLED=false
    export NXF_SINGULARITY_CACHEDIR="${wfCloneSingularityCache}"
    export NXF_HOME=${shellQuote(wfCloneNxfHome)}
    export NXF_VER=${shellQuote(runtimeLock.nextflow.version)}
    export NXF_DIST="\${NXF_HOME}/framework"
    mkdir -p "\${NXF_HOME}"

    ${apiPython} ${validator} \
        --lock ${lock} \
        --model "${basecallerModel}" \
        --assembly-tool "${assemblyTool}" \
        --output runtime_provenance.json

    # The explicit profile is a declaration, never fabricated input provenance.
    ${apiPython} ${modelValidator} \
        --bam "${bam}" \
        --runtime-lock ${lock} \
        --expected-model "${basecallerModel}" \
        --output input_model_provenance.json

    export NXF_SINGULARITY_ENABLED=true
    export NXF_APPTAINER_ENABLED=false
    ${apiPython} - ${shellQuote(codeRoot)} ${lock} ${shellQuote(assemblyTool)} ${shellQuote(task.cpus)} ${shellQuote(task.memory ? task.memory.toString() : '')} <<'PY'
import sys
from pathlib import Path
sys.path.insert(0, sys.argv[1])
from scripts.lib.component_adapter import wf_clone_container_config
max_cpus = int(sys.argv[4]) if len(sys.argv) > 4 and sys.argv[4].strip() else None
max_memory = sys.argv[5].strip() if len(sys.argv) > 5 and sys.argv[5].strip() else None
Path('wf-clone-container.config').write_text(
    wf_clone_container_config(sys.argv[2], sys.argv[3], max_cpus=max_cpus, max_memory=max_memory)
)
PY
    runtime_args=(-profile singularity -c "\$PWD/wf-clone-container.config")

    mkdir -p wf_clone_out
    set +e
    "\${BMS_NEXTFLOW_EXECUTABLE:-\$(${apiPython} ${validator} --lock ${lock} --resolve nextflow.executable)}" -log wf_clone.log run "\$(${apiPython} ${validator} --lock ${lock} --resolve patched_source.path)" \
        -offline \
        -executor.cpus ${task.cpus} ${nestedMemory} \
        --threads ${task.cpus} \
        --disable_ping \
        "\${runtime_args[@]}" \
        -w wf_clone_work \
        --bam "${bam}" \
        --sample "${sampleName}" \
        --out_dir wf_clone_out \
        --approx_size ${approxSize} \
        --assm_coverage ${assmCoverage} \
        --min_quality ${minQuality} \
        --trim_length ${trimLength} \
        --assembly_tool "${assemblyTool}" \
        --flye_quality "${flyeQuality}" \
        --cutsite_mismatch ${cutsiteMismatch} \
        --primer_mismatch ${primerMismatch} \
        --expected_coverage ${expectedCoverage} \
        --expected_identity ${expectedIdentity} \
        ${nonUniformCoverage} \
        ${canuFast} \
        --override_basecaller_cfg "${basecallerModel}" \
        ${fullReferenceArg} \
        ${primersArg} \
        ${insertReferenceArg} \
        ${hostReferenceArg} \
        ${regionsBedfileArg} \
        ${largeConstruct}
    wf_clone_rc=\$?
    set -e
    if [[ \${wf_clone_rc} -ne 0 ]]; then
        if [[ -f wf_clone.log ]]; then
            echo "=== wf_clone.log (last 80 lines) ===" >&2
            tail -n 80 wf_clone.log >&2 || true
        fi
        printf 'wf-clone-validation failed (assembly_tool=%s, exit=%s)\n' "${assemblyTool}" "\${wf_clone_rc}" >&2
        exit "\${wf_clone_rc}"
    fi
    if ${assemblyOnly} && ! compgen -G 'wf_clone_out/*.final.fasta' > /dev/null; then
        # The pipeline records its own reason when a sample yields no assembly.
        echo "clone assembly did not complete: \$(tail -n +2 wf_clone_out/sample_status.txt 2>/dev/null | head -n 3 | tr '\\n' ' ')" >&2
        exit 1
    fi
    # All nested writers have joined; metadata/logs remain private copies.
    find wf_clone_out -type f \\( -name '*.bam' -o -name '*.bai' -o -name '*.fasta' -o -name '*.fa' -o -name '*.fastq' -o -name '*.fq' -o -name '*.fasta.gz' -o -name '*.fa.gz' -o -name '*.fastq.gz' -o -name '*.fq.gz' \\) -exec chmod 0444 {} +
    """
}

process CloneValidationAdapter {
    label 'fastq_qc_cpu'
    publishDir "${params.out_dir}/assembly/adapter", mode: "${ngsResultPublishMode(workflow.workDir, params.out_dir)}", saveAs: { name -> name ==~ /.*\.(fasta|fastq)(\.gz)?$/ ? name : null }
    publishDir "${params.out_dir}/assembly/adapter", mode: 'copy', saveAs: { name -> name == 'verification_input' || name ==~ /.*\.(fasta|fastq)(\.gz)?$/ ? null : name }
    tag "clone_validation_adapter"

    input:
    path result_root
    path runtime_provenance
    tuple path(aligned_bam), path(aligned_bai)
    path reference, stageAs: 'authoritative_reference.fasta'

    output:
    path "adapter_manifest.json", emit: manifest
    env published_directory, emit: verification_input
    path "verification_input/**", type: 'file', hidden: true, optional: true, emit: publication_files
    path "per_base_support.tsv", emit: per_base_support
    path "consensus_pileup.ab1", emit: pileup_chromatogram, optional: true
    path "plasmid_summary/*", emit: plasmid_summary, optional: true
    path "alignment_stats.tsv", emit: alignment_stats
    path "dimer_breakpoint_call.tsv", emit: breakpoint_call
    path "dimer_secondary_summary.tsv", emit: secondary_summary

    script:
    def sampleName = (params.wf_clone_sample ?: params.name ?: (params.job_id ? "nanopore_${params.job_id}" : "nanopore"))
        .toString()
        .replaceAll(/[^A-Za-z0-9._-]/, "_")
    def codeRoot = params.code_root ?: projectDir
    def adapter = shellQuote("${codeRoot}/scripts/adapt_wf_clone_validation.py")
    def inputBuilder = shellQuote("${codeRoot}/scripts/build_construct_verification_input.py")
    def supportBuilder = shellQuote("${codeRoot}/scripts/build_fastq_support_tables.py")
    def pileupWriter = shellQuote("${codeRoot}/scripts/write_pileup_ab1.py")
    def summaryBuilder = shellQuote("${codeRoot}/scripts/build_plasmid_summary.py")
    // Without an expected sequence the staged reference is the assembled consensus:
    // read support is counted against it and no expected-sequence bundle is built.
    def hasExpected = (params.reference_fasta && params.reference_fasta.toString().trim()) ? 'true' : 'false'
    def fullReferenceFlag = hasExpected == 'true' ? '--full-reference-provided' : ''

    """
    set -euo pipefail
    export published_directory="\$PWD/verification_input"
    if command -v samtools >/dev/null 2>&1; then
        SAMTOOLS_CMD=(samtools)
    else
        echo "samtools missing from the selected NGS runtime" >&2
        exit 127
    fi

    "\${SAMTOOLS_CMD[@]}" fastq -F 2304 -n "${aligned_bam}" > source_reads.fastq
    test -s source_reads.fastq
    chmod 0444 source_reads.fastq

    python3 ${adapter} \
        --result-root "\$(realpath ${result_root})" \
        --runtime-provenance "\$(realpath ${runtime_provenance})" \
        --sample "${sampleName}" \
        --execution-exit-code 0 \
        ${fullReferenceFlag} \
        --source-bam "\$(realpath ${aligned_bam})" \
        --source-bai "\$(realpath ${aligned_bai})" \
        --output adapter_manifest.json

    if ${hasExpected}; then
    python3 ${inputBuilder} \
        --reference-fasta authoritative_reference.fasta \
        --expected-reference-sha256 "${params.reference_sequence_sha256 ?: ''}" \
        --source-reads source_reads.fastq --retained-source-reads --retained-consensus \
        --consensus-fasta "${result_root}/${sampleName}.final.fasta" \
        --consensus-method wf_clone_validation_final_assembly \
        --out-dir verification_input
    fi

    python3 ${supportBuilder} \
        --bam "${aligned_bam}" \
        --reference-fasta authoritative_reference.fasta \
        --out-per-base-support per_base_support.tsv \
        --samtools-cmd "\${SAMTOOLS_CMD[@]}"

    # Read-pileup chromatogram of the assembled consensus; an extra download only.
    python3 ${pileupWriter} \
        --per-base-support per_base_support.tsv \
        --consensus-fasta "${result_root}/${sampleName}.final.fasta" \
        --out consensus_pileup.ab1 \
        --sample "${sampleName}" \
        --reads source_reads.fastq \
        --threads ${task.cpus} \
        --samtools-cmd "\${SAMTOOLS_CMD[@]}" || rm -f consensus_pileup.ab1
    total_reads=\$("\${SAMTOOLS_CMD[@]}" view -c -F 2304 "${aligned_bam}")
    unmapped_reads=\$("\${SAMTOOLS_CMD[@]}" view -c -f 4 -F 2304 "${aligned_bam}")
    # Every primary read is either mapped or unmapped, so the mapped count needs no third pass.
    mapped_reads=\$((total_reads - unmapped_reads))
    {
        printf 'metric\tvalue\n'
        printf 'total_reads\t%s\n' "\${total_reads}"
        printf 'mapped_reads\t%s\n' "\${mapped_reads}"
        printf 'unmapped_reads\t%s\n' "\${unmapped_reads}"
    } > alignment_stats.tsv
    # Summary page files, restated from the outputs above; an extra, never a completion condition.
    summary_args=(--coordinates consensus)
    if ${hasExpected}; then summary_args=(--coordinates reference --expected-sequence-provided); fi
    annotations="${result_root}/${sampleName}.annotations.bed"
    if [[ -f "\${annotations}" ]]; then summary_args+=(--annotations-bed "\${annotations}"); fi
    python3 ${summaryBuilder} \
        --sample "${sampleName}" \
        --consensus-fasta "${result_root}/${sampleName}.final.fasta" \
        --per-base-support per_base_support.tsv \
        --alignment-stats alignment_stats.tsv \
        --reads-fastq source_reads.fastq \
        "\${summary_args[@]}" \
        --out-dir plasmid_summary || rm -rf plasmid_summary
    printf 'breakpoint_status\tconfidence\tprimary_breakpoint_in_boundary_window\n' > dimer_breakpoint_call.tsv
    printf 'aligned_dimer_reads\tnon_boundary_split_reads\n' > dimer_secondary_summary.tsv
    """
}

process HostComposition {
    label 'fastq_qc_cpu'
    publishDir "${params.out_dir}/assembly/adapter/plasmid_summary", mode: 'copy'
    tag "host_composition"
    input:
    tuple path(aligned_bam), path(aligned_bai)
    path host_reference, stageAs: 'host_reference.fasta'
    output:
    path "host_composition.json", emit: composition, optional: true
    script:
    def sampleName = (params.wf_clone_sample ?: params.name ?: (params.job_id ? "nanopore_${params.job_id}" : "nanopore"))
        .toString()
        .replaceAll(/[^A-Za-z0-9._-]/, "_")
    def codeRoot = params.code_root ?: projectDir
    def builder = shellQuote("${codeRoot}/scripts/build_host_composition.py")
    """
    set -uo pipefail
    # Every read of the run, counted once: plasmid, host, ambiguous or unclassified.
    # An extra figure for the summary page, never a completion condition.
    (
        samtools fastq -F 2304 -n "${aligned_bam}" > population.fastq &&
        samtools view -h -F 4 "${aligned_bam}" | cut -f 1-6 > plasmid.sam &&
        minimap2 -a -x map-ont --secondary=no -t ${task.cpus} host_reference.fasta population.fastq 2> host_alignment.log | cut -f 1-6 > host.sam &&
        python3 ${builder} \
            --sample "${sampleName}" \
            --reads-fastq population.fastq \
            --plasmid-sam plasmid.sam \
            --host-sam host.sam \
            --out host_composition.json
    ) || rm -f host_composition.json
    rm -f population.fastq plasmid.sam host.sam
    """
}
process ComparePlasmidConsensus {
    label 'fastq_qc_cpu'
    publishDir "${params.out_dir}/assembly/comparison", mode: "${ngsResultPublishMode(workflow.workDir, params.out_dir)}", saveAs: { name -> name ==~ /.*\.(fasta|fastq)(\.gz)?$/ ? name : null }
    publishDir "${params.out_dir}/assembly/comparison", mode: 'copy', saveAs: { name -> name == 'compared_verification_input' || name ==~ /.*\.(fasta|fastq)(\.gz)?$/ ? null : name }
    tag 'compare_plasmid_consensus'

    input:
    path verification_input
    path read_consensus

    output:
    env published_directory, emit: verification_input
    path "compared_verification_input/**", type: 'file', hidden: true, emit: publication_files
    path 'compared_verification_input/consensus_comparison.json', emit: comparison

    script:
    def codeRoot = params.code_root ?: projectDir
    def comparator = shellQuote("${codeRoot}/scripts/compare_plasmid_consensus.py")
    """
    set -euo pipefail
    export published_directory="\$PWD/compared_verification_input"
    python3 ${comparator} \
        --bundle "${verification_input}" \
        --read-consensus "${read_consensus}" \
        --out-dir compared_verification_input
    """
}
