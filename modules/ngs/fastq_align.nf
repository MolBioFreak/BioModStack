/**
 * NGS module extracted from the legacy aggregate Dorado module.
 * Process names are preserved to avoid behavior-changing call-site churn.
 */

include { ngsResultPublishMode } from './publication'

process FastqAlign {
    label 'dorado_cpu'
    publishDir "${params.out_dir}/align", mode: "${ngsResultPublishMode(workflow.workDir, params.out_dir)}", pattern: '*.{bam,bai,fasta,fai}'
    publishDir "${params.out_dir}/align", mode: 'copy', saveAs: { name -> name ==~ /.*\.(bam|bai|fasta|fai)$/ ? null : name }
    tag "fastq_align"

    input:
    path fastq
    path reference

    output:
    tuple path("aligned.bam"), path("aligned.bam.bai"), emit: aligned
    path "reference.fasta", emit: reference_copy
    path "reference.fasta.fai", emit: reference_index
    path "fastq_align.log", emit: log
    path "read_report.json", emit: read_report, optional: true

    script:

    def codeRoot = params.code_root ?: projectDir
    def minReadLength = (params.min_fastq_read_length ?: 0) as Integer
    if (minReadLength < 0) {
        throw new IllegalArgumentException('min_fastq_read_length must be >= 0')
    }
    def rawMoleculeType = ((params.ont_molecule_type ?: params.molecule_type ?: '') as String).trim().toLowerCase()
    def minimapPreset = ((params.fastq_minimap2_preset ?: (rawMoleculeType == 'rna' ? 'splice' : 'map-ont')) as String).trim()
    def moleculeType = (rawMoleculeType in ['dna', 'rna']) ? rawMoleculeType : ((minimapPreset == 'splice' || minimapPreset.startsWith('splice:')) ? 'rna' : 'dna')
    def retainedReference = (params.managed_reference_snapshot_sha256 || params.molbio_revision_binding?.binding_source in ['server_consumed_receipt', 'pooled_reference_set_receipt'] || params.comparison_panel_binding?.binding_source == 'server_approved_panel_receipt') ? 'true' : 'false'
    def allowSecondary = (params.fastq_minimap2_allow_secondary == true) ? 'true' : 'false'
    def declaredReferenceSha256 = params.reference_sequence_sha256?.toString()?.trim()?.toLowerCase() ?: ''
    if (declaredReferenceSha256 && !(declaredReferenceSha256 ==~ /[0-9a-f]{64}/)) {
        throw new IllegalArgumentException('reference_sequence_sha256 must be exactly 64 hexadecimal characters')
    }
    """
    set -euo pipefail
    source "${params.code_root ?: projectDir}/scripts/ngs_input_snapshot.sh"

    # Snapshot and authenticate the reference before alignment.
    ngs_input_snapshot "${reference}" reference.snapshot.fasta ${retainedReference}
    reference_version_before="\$(stat -Lc '%s:%.9Y:%.9Z' reference.snapshot.fasta)"
    reference_raw_sha256_before="\$(sha256sum reference.snapshot.fasta | awk '{print \$1}')"
    normalized_reference="\$(awk '
      BEGIN { records=0; sequence="" }
      /^>/ {
        records++
        next
      }
      {
        line=\$0
        sub(/^[[:space:]]+/, "", line)
        sub(/[[:space:]]+\$/, "", line)
        if (line != "") sequence=sequence toupper(line)
      }
      END { if (records != 1 || sequence == "") exit 93; print sequence }
    ' reference.snapshot.fasta)" || { echo 'ERROR: reference FASTA must contain exactly one non-empty record.' >&2; exit 96; }
    [[ "\${normalized_reference}" =~ ^[ACGTN]+\$ ]] || { echo 'ERROR: reference FASTA contains unsupported symbols.' >&2; exit 96; }
    reference_sequence_sha256="\$(printf '%s' "\${normalized_reference}" | sha256sum | awk '{print \$1}')"
    if [[ -n "${declaredReferenceSha256}" && "\${reference_sequence_sha256}" != "${declaredReferenceSha256}" ]]; then
        echo "ERROR: task-local reference snapshot does not match authorized reference_sequence_sha256." >&2
        exit 95
    fi

    # Align FASTQ reads to the authenticated reference with minimap2.
    MM2_ARGS=(-a -x "${minimapPreset}" -t ${task.cpus})
    if [[ "${allowSecondary}" != "true" ]]; then
        MM2_ARGS+=(--secondary=no)
    fi

    align_fastq="${fastq}"
    if [[ ${minReadLength} -gt 0 ]]; then
        if [[ "${fastq}" == *.gz ]]; then
            reader="zcat"
        else
            reader="cat"
        fi
        \${reader} "${fastq}" | awk -v minlen=${minReadLength} '
            NR % 4 == 1 { h = \$0 }
            NR % 4 == 2 { s = \$0 }
            NR % 4 == 3 { p = \$0 }
            NR % 4 == 0 {
                q = \$0
                if (length(s) >= minlen) {
                    printf "%s\\n%s\\n%s\\n%s\\n", h, s, p, q
                }
            }
            END {
                if (NR > 0 && NR % 4 != 0) exit 86
            }
        ' > filtered_reads.fastq
        align_fastq="filtered_reads.fastq"
    fi

    minimap2 "\${MM2_ARGS[@]}" \\
        reference.snapshot.fasta "\${align_fastq}" 2>fastq_align.log \\
        | samtools sort -@ ${task.cpus} -o aligned.bam
    rm -f -- filtered_reads.fastq

    samtools quickcheck -v aligned.bam 2>>fastq_align.log
    samtools index aligned.bam
    chmod 0444 aligned.bam aligned.bam.bai
    if command -v python3 >/dev/null 2>&1 && [[ -f "${codeRoot}/scripts/build_ont_read_report.py" ]]; then
        if python3 "${codeRoot}/scripts/build_ont_read_report.py" \\
            --bam aligned.bam \\
            --output read_report.json \\
            --artifact-kind alignment_bam \\
            --molecule-type "${moleculeType}" >> fastq_align.log 2>&1; then
            chmod 0444 read_report.json
        else
            rm -f read_report.json
        fi
    fi
    samtools idxstats aligned.bam > /dev/null 2>>fastq_align.log
    reference_raw_sha256_after="\$(ngs_snapshot_sha256_after reference.snapshot.fasta "\${reference_version_before}" "\${reference_raw_sha256_before}")"
    if [[ "\${reference_raw_sha256_before}" != "\${reference_raw_sha256_after}" ]]; then
        echo "ERROR: task-local reference snapshot changed during alignment." >&2
        exit 94
    fi
    ngs_reference_index "${reference}" reference.fasta ${retainedReference} true || samtools faidx reference.snapshot.fasta
    rm -f -- "${reference}"
    ngs_input_snapshot reference.snapshot.fasta reference.fasta true true
    if [[ ! -f reference.fasta.fai ]]; then
        mv reference.snapshot.fasta.fai reference.fasta.fai
        chmod 0444 reference.fasta.fai
    fi
    """
}
