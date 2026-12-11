/**
 * NGS module extracted from the legacy aggregate Dorado module.
 * Process names are preserved to avoid behavior-changing call-site churn.
 */

def shellQuote(value) {
    String text = value == null ? '' : value.toString()
    return "'${text.replace("'", "'\"'\"'")}'"
}

include { ngsResultPublishMode } from './publication'

process DoradoAlign {
    label 'dorado_cpu'
    publishDir "${params.out_dir}/align", mode: "${ngsResultPublishMode(workflow.workDir, params.out_dir)}", saveAs: { name -> name in ['aligned.bam', 'aligned.bam.bai', 'reference.fasta', 'reference.fasta.fai'] ? name : null }
    publishDir "${params.out_dir}/align", mode: 'copy', saveAs: { name -> name in ['aligned.bam', 'aligned.bam.bai', 'reference.fasta', 'reference.fasta.fai', 'qc_manifest.json'] ? null : name }
    publishDir "${params.out_dir}", mode: 'copy', pattern: 'qc_manifest.json'
    tag "align"

    input:
    path bam
    path reference

    output:
    tuple path("aligned.bam"), path("aligned.bam.bai"), emit: aligned
    path "reference.fasta", emit: reference_copy
    path "reference.fasta.fai", emit: reference_index
    path "align.log", emit: log
    path "qc_manifest.json", emit: primary_manifest, optional: true
    path "read_report.json", emit: read_report, optional: true

    script:

    def retainedReference = (params.managed_reference_snapshot_sha256 || params.molbio_revision_binding?.binding_source in ['server_consumed_receipt', 'pooled_reference_set_receipt'] || params.comparison_panel_binding?.binding_source == 'server_approved_panel_receipt') ? 'true' : 'false'
    def retainedBam = params.source_external_move_registration_receipt_id ? 'true' : 'false'
    def rawBamMinMapq = (params.bam_min_mapq ?: '0').toString().trim()
    if (!(rawBamMinMapq ==~ /[0-9]+/)) {
        throw new IllegalArgumentException('bam_min_mapq must be an integer between 0 and 255')
    }
    def parsedBamMinMapq = rawBamMinMapq.toBigInteger()
    if (parsedBamMinMapq < 0 || parsedBamMinMapq > 255) {
        throw new IllegalArgumentException('bam_min_mapq must be an integer between 0 and 255')
    }
    def bamMinMapq = parsedBamMinMapq.toString()
    def declaredSourceSha256 = params.bam_source_sha256?.toString()?.trim()?.toLowerCase() ?: ''
    def declaredReferenceSha256 = params.reference_sequence_sha256?.toString()?.trim()?.toLowerCase() ?: ''
    def codeRoot = params.code_root ?: projectDir
    def manifestJobIdArg = shellQuote(params.job_id)
    def referenceSequenceSha256Arg = shellQuote(declaredReferenceSha256)
    def workflowIdArg = shellQuote(params.ont_workflow_id ?: params.workflow_id ?: '')
    def inputModeArg = shellQuote(params.ont_input_mode ?: params.input_mode ?: '')
    def referenceTopologyArg = shellQuote(params.reference_topology ?: '')
    def moleculeType = ((params.ont_molecule_type ?: params.molecule_type ?: ((params.ont_workflow_id ?: params.workflow_id ?: '').toString().trim() == 'ont_basecall_rna' ? 'rna' : '')) as String).trim().toLowerCase()
    def moleculeTypeArg = shellQuote(moleculeType)
    def alignPreset = (params.dorado_align_preset ?: (moleculeType == 'rna' ? ((params.rna_align_mode ?: 'genome').toString().trim().toLowerCase() == 'transcriptome' ? 'map-ont' : 'splice') : '')).toString().trim()
    def mm2Opts = (params.dorado_mm2_opts ?: (alignPreset == 'splice' ? '-x splice -uf -k14' : (alignPreset ? "-x ${alignPreset}" : ''))).toString().trim()
    def mm2OptsArg = mm2Opts ? "--mm2-opts ${shellQuote(mm2Opts)}" : ''
    def emitPrimaryManifest = (
        (params.ont_input_mode ?: params.input_mode ?: '').toString().trim() == 'bam'
        && params.run_fastq_qc == false
        && params.source_external_move_registration_receipt_id?.toString()?.trim()
        && declaredReferenceSha256
    ) ? 'true' : 'false'
    if (declaredSourceSha256 && !(declaredSourceSha256 ==~ /[0-9a-f]{64}/)) {
        throw new IllegalArgumentException('bam_source_sha256 must be exactly 64 hexadecimal characters')
    }
    if (declaredReferenceSha256 && !(declaredReferenceSha256 ==~ /[0-9a-f]{64}/)) {
        throw new IllegalArgumentException('reference_sequence_sha256 must be exactly 64 hexadecimal characters')
    }
    """
    set -euo pipefail
    source "${params.code_root ?: projectDir}/scripts/ngs_input_snapshot.sh"

    # Nextflow may stage the input as a symlink to a caller-writable result.
    # Authenticate one task-local copy and consume only that copy so mutation
    # and restoration of the source cannot race the aligner.
    ngs_input_snapshot "${bam}" source.snapshot.bam ${retainedBam}
    source_version_before="\$(stat -Lc '%s:%.9Y:%.9Z' source.snapshot.bam)"
    source_sha256_before="\$(sha256sum source.snapshot.bam | awk '{print \$1}')"
    if [[ -n "${declaredSourceSha256}" && "\${source_sha256_before}" != "${declaredSourceSha256}" ]]; then
        echo "ERROR: task-local source BAM snapshot does not match authorized bam_source_sha256." >&2
        exit 98
    fi

    # Snapshot, authenticate, align against, and publish the same reference bytes.
    ngs_input_snapshot "${reference}" reference.snapshot.fasta ${retainedReference}
    reference_version_before="\$(stat -Lc '%s:%.9Y:%.9Z' reference.snapshot.fasta)"
    reference_raw_sha256_before="\$(sha256sum reference.snapshot.fasta | awk '{print \$1}')"
    # Validate FASTA (supports single-contig plasmids and multi-contig genomes/transcriptomes;
    # normalizes RNA uracil U->T for minimap2/Dorado alignment and accepts IUPAC symbols).
    awk '
      BEGIN { records=0; seq_len=0; has_seq=0 }
      {
        line=\$0
        sub(/^[[:space:]]+/, "", line); sub(/[[:space:]]+\$/, "", line)
        if (line == "") next
        if (substr(line,1,1) == ">") {
          if (records > 0 && !has_seq) exit 93
          records++; has_seq=0
          print line > "reference.align.fasta"
          next
        }
        if (records < 1) exit 92
        up=toupper(line)
        gsub(/U/, "T", up)
        if (up !~ /^[ACGTRYSWKMBDHVN]+\$/) exit 97
        has_seq=1; seq_len += length(up)
        print up > "reference.align.fasta"
        printf "%s", up > "reference.norm.seq"
      }
      END { if (records < 1 || !has_seq || seq_len == 0) exit 93 }
    ' reference.snapshot.fasta || { rc=\$?; echo "ERROR: reference FASTA validation failed (rc=\${rc})." >&2; exit 96; }
    reference_sequence_sha256="\$(sha256sum reference.norm.seq | awk '{print \$1}')"
    rm -f reference.norm.seq
    if [[ -n "${declaredReferenceSha256}" && "\${reference_sequence_sha256}" != "${declaredReferenceSha256}" ]]; then
        echo "ERROR: task-local reference snapshot does not match authorized reference_sequence_sha256." >&2
        exit 95
    fi

    # Sort and align; preserve MM/ML methylation tags (and apply RNA spliced preset when molecule=rna).
    if [[ ${bamMinMapq} -gt 0 ]]; then
        dorado aligner \\
            ${mm2OptsArg} \\
            reference.align.fasta \\
            source.snapshot.bam \\
            --threads ${task.cpus} \\
            2>align.log \\
            | samtools view -h -q ${bamMinMapq} - \\
            | samtools sort -@ ${task.cpus} -o aligned.bam
        echo "Applied MAPQ filter: >= ${bamMinMapq}" >> align.log
    else
        dorado aligner \\
            ${mm2OptsArg} \\
            reference.align.fasta \\
            source.snapshot.bam \\
            --threads ${task.cpus} \\
            2>align.log \\
            | samtools sort -@ ${task.cpus} -o aligned.bam
    fi

    samtools index aligned.bam
    chmod 0444 aligned.bam aligned.bam.bai
    rm -f -- reference.fasta
    ngs_input_snapshot reference.snapshot.fasta reference.fasta true true
    samtools faidx reference.fasta
    chmod 0444 reference.fasta.fai

    input_records=\$(samtools view -c source.snapshot.bam)
    output_records=\$(samtools view -c aligned.bam)
    # The snapshot is hashed again only if it is no longer the version hashed above.
    source_sha256_after="\$(ngs_snapshot_sha256_after source.snapshot.bam "\${source_version_before}" "\${source_sha256_before}")"
    if [[ "\${source_sha256_before}" != "\${source_sha256_after}" ]]; then
        echo "ERROR: task-local source BAM snapshot changed during alignment." >&2
        exit 97
    fi
    reference_raw_sha256_after="\$(ngs_snapshot_sha256_after reference.snapshot.fasta "\${reference_version_before}" "\${reference_raw_sha256_before}")"
    if [[ "\${reference_raw_sha256_before}" != "\${reference_raw_sha256_after}" ]]; then
        echo "ERROR: task-local reference snapshot changed during alignment." >&2
        exit 94
    fi
    {
        echo "source_sha256_before=\${source_sha256_before}"
        echo "source_sha256_after=\${source_sha256_after}"
        echo "source_immutable=true"
        echo "reference_raw_sha256_before=\${reference_raw_sha256_before}"
        echo "reference_raw_sha256_after=\${reference_raw_sha256_after}"
        echo "reference_sequence_sha256=\${reference_sequence_sha256}"
        echo "reference_immutable=true"
        echo "bam_min_mapq=${bamMinMapq}"
        echo "input_records=\${input_records}"
        echo "output_records=\${output_records}"
    } >> align.log

    if command -v python3 >/dev/null 2>&1 && [[ -f "${codeRoot}/scripts/build_ont_read_report.py" ]]; then
        if python3 "${codeRoot}/scripts/build_ont_read_report.py" \\
            --bam aligned.bam \\
            --output read_report.json \\
            --artifact-kind alignment_bam \\
            --molecule-type ${moleculeTypeArg} >> align.log 2>&1; then
            chmod 0444 read_report.json
        else
            rm -f read_report.json
        fi
    fi

    if ${emitPrimaryManifest}; then
        bash "${codeRoot}/scripts/build_primary_alignment_session_manifest.sh" \\
            ${manifestJobIdArg} \\
            ${referenceSequenceSha256Arg} \\
            ${workflowIdArg} \\
            ${inputModeArg} \\
            qc_manifest.json \\
            ${referenceTopologyArg}
    fi
    """
}
