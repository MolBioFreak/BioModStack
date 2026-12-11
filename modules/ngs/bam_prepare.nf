/**
 * NGS module extracted from the legacy aggregate Dorado module.
 * Process names are preserved to avoid behavior-changing call-site churn.
 */

include { ngsResultPublishMode } from './publication'

// Pure-Groovy SAMv1 BGZF BAM header check (zero external binaries):
// returns true iff the file is a valid BAM with n_ref == 0 (unaligned uBAM).
def isUnalignedBam(bamFile) {
    try {
        def path = (bamFile instanceof java.nio.file.Path) ? bamFile : java.nio.file.Paths.get(bamFile.toString())
        if (!java.nio.file.Files.isRegularFile(path)) return false
        java.nio.file.Files.newInputStream(path).withCloseable { raw ->
            new java.io.BufferedInputStream(raw).withCloseable { bis ->
                new java.util.zip.GZIPInputStream(bis).withCloseable { gz ->
                    def dis = new java.io.DataInputStream(gz)
                    byte[] magic = new byte[4]
                    dis.readFully(magic)
                    if (magic[0] != 66 || magic[1] != 65 || magic[2] != 77 || magic[3] != 1) {
                        return false
                    }
                    byte[] lenBytes = new byte[4]
                    dis.readFully(lenBytes)
                    long lText = (lenBytes[0] & 0xFFL) | ((lenBytes[1] & 0xFFL) << 8) | ((lenBytes[2] & 0xFFL) << 16) | ((lenBytes[3] & 0xFFL) << 24)
                    byte[] skipBuf = new byte[4096]
                    long remaining = lText
                    while (remaining > 0L) {
                        int n = dis.read(skipBuf, 0, (int) Math.min(4096L, remaining))
                        if (n < 0) return false
                        remaining -= n
                    }
                    byte[] nRefBytes = new byte[4]
                    dis.readFully(nRefBytes)
                    long nRef = (nRefBytes[0] & 0xFFL) | ((nRefBytes[1] & 0xFFL) << 8) | ((nRefBytes[2] & 0xFFL) << 16) | ((nRefBytes[3] & 0xFFL) << 24)
                    return nRef == 0L
                }
            }
        }
    } catch (Exception _ignored) {
        return false
    }
}

process PrepareBamForAnalysis {
    label 'dorado_cpu'
    publishDir "${params.out_dir}/align", mode: "${ngsResultPublishMode(workflow.workDir, params.out_dir)}", pattern: '*.{bam,bai,fasta,fai}'
    publishDir "${params.out_dir}/align", mode: 'copy', saveAs: { name -> name ==~ /.*\.(bam|bai|fasta|fai)$/ ? null : name }
    tag "bam_prepare"

    input:
    path bam, stageAs: 'source.bam'

    output:
    tuple path("aligned.bam"), path("aligned.bam.bai"), emit: aligned
    path "bam_prepare.log", emit: log

    script:

    def retainedBam = params.source_external_move_registration_receipt_id ? 'true' : 'false'
    def bamMinMapq = Math.max((params.bam_min_mapq ?: 0) as Integer, 0)
    def declaredSourceSha256 = params.bam_source_sha256?.toString()?.trim()?.toLowerCase() ?: ''
    if (declaredSourceSha256 && !(declaredSourceSha256 ==~ /[0-9a-f]{64}/)) {
        throw new IllegalArgumentException('bam_source_sha256 must be exactly 64 hexadecimal characters')
    }
    """
    set -euo pipefail

    source "${params.code_root ?: projectDir}/scripts/ngs_input_snapshot.sh"
    # Retained inputs keep their version; legacy mutable inputs get a snapshot.
    ngs_input_snapshot "${bam}" source.snapshot.bam ${retainedBam}
    source_version_before="\$(stat -Lc '%s:%.9Y:%.9Z' source.snapshot.bam)"
    source_sha256_before="\$(sha256sum source.snapshot.bam | awk '{print \$1}')"
    if [[ -n "${declaredSourceSha256}" && "\${source_sha256_before}" != "${declaredSourceSha256}" ]]; then
        echo "ERROR: task-local source BAM snapshot does not match authorized bam_source_sha256." >&2
        exit 98
    fi
    samtools quickcheck -v source.snapshot.bam 2> bam_prepare.log
    input_sort_order=\$(samtools view -H source.snapshot.bam | awk -F '\\t' '
        /^@HD/ { for (i=1; i<=NF; i++) if (\$i ~ /^SO:/) { sub(/^SO:/, "", \$i); print \$i; exit } }
    ')
    echo "input_sort_order=\${input_sort_order:-unknown}" >> bam_prepare.log

    # Preserve MM/ML tags while enforcing coordinate-sorted BAM + index for modkit.
    if [[ ${bamMinMapq} -gt 0 ]]; then
        samtools view -h -q ${bamMinMapq} source.snapshot.bam 2>> bam_prepare.log \\
            | samtools sort -@ ${task.cpus} -o aligned.bam
        echo "Applied MAPQ filter: >= ${bamMinMapq}" >> bam_prepare.log
    else
        samtools sort -@ ${task.cpus} -o aligned.bam source.snapshot.bam 2>> bam_prepare.log
    fi
    samtools index aligned.bam 2>> bam_prepare.log
    samtools quickcheck -v aligned.bam 2>> bam_prepare.log
    # Use O(contigs) idxstats instead of 3 full samtools view -c BAM scans.
    read -r output_records mapped_records < <(samtools idxstats aligned.bam 2>> bam_prepare.log | awk -F '\\t' '
        {
            if (\$1 != "*") mapped += (\$3 + 0)
            total += (\$3 + 0) + (\$4 + 0)
        }
        END { printf "%.0f %.0f\\n", total + 0, mapped + 0 }
    ')
    input_records="\${output_records}"
    if [[ ${bamMinMapq} -gt 0 ]]; then
        input_records=\$(samtools view -c source.snapshot.bam)
    fi
    if [[ "\${output_records}" -eq 0 ]]; then
        echo "ERROR: prepared BAM contains zero reads." >&2
        exit 1
    fi
    bam_alignment_state="aligned"
    if [[ "\${mapped_records}" -eq 0 ]]; then
        bam_alignment_state="unaligned"
        echo "WARNING: prepared BAM contains no mapped reads (unaligned uBAM retained)." >> bam_prepare.log
    fi
    # The snapshot is hashed again only if it is no longer the version hashed above.
    source_sha256_after="\$(ngs_snapshot_sha256_after source.snapshot.bam "\${source_version_before}" "\${source_sha256_before}")"
    if [[ "\${source_sha256_before}" != "\${source_sha256_after}" ]]; then
        echo "ERROR: task-local source BAM snapshot changed during preparation." >&2
        exit 97
    fi
    {
        echo "source_sha256_before=\${source_sha256_before}"
        echo "source_sha256_after=\${source_sha256_after}"
        echo "source_immutable=true"
        echo "bam_min_mapq=${bamMinMapq}"
        echo "input_records=\${input_records}"
        echo "output_records=\${output_records}"
        echo "mapped_records=\${mapped_records}"
    } >> bam_prepare.log
    chmod 0444 aligned.bam aligned.bam.bai
    """
}
process ValidateMappedBam {
    label 'dorado_cpu'
    tag "bam_mapped_check"

    input:
    tuple path(bam, stageAs: 'validated-source.bam'), path(bai, stageAs: 'validated-source.bam.bai')
    path reference, stageAs: 'expected-reference.fasta'

    output:
    tuple path("aligned.bam"), path("aligned.bam.bai"), emit: aligned
    path "bam_mapped_check.log", emit: log

    script:
    def declaredReferenceSha256 = params.bam_reference_sha256?.toString()?.trim()?.toLowerCase() ?: ''
    def declaredSourceSha256 = params.bam_source_sha256?.toString()?.trim()?.toLowerCase() ?: ''
    if (declaredReferenceSha256 && !(declaredReferenceSha256 ==~ /[0-9a-f]{64}/)) {
        error("bam_reference_sha256 must be exactly 64 hexadecimal characters")
    }
    if (declaredSourceSha256 && !(declaredSourceSha256 ==~ /[0-9a-f]{64}/)) {
        error("bam_source_sha256 must be exactly 64 hexadecimal characters")
    }
    """
    set -euo pipefail

    samtools quickcheck -v "${bam}" 2> bam_mapped_check.log
    read -r total_reads mapped_reads < <(samtools idxstats "${bam}" 2>> bam_mapped_check.log | awk -F '\\t' '
        {
            if (\$1 != "*") mapped += (\$3 + 0)
            total += (\$3 + 0) + (\$4 + 0)
        }
        END { printf "%.0f %.0f\\n", total + 0, mapped + 0 }
    ')
    samtools faidx "${reference}"

    if [[ "\${mapped_reads}" -eq 0 ]]; then
        echo "ERROR: BAM has zero mapped reads." >&2
        echo "Provide --reference_fasta so the workflow can align BAM input before modkit/wf-clone-validation." >&2
        exit 1
    fi

    samtools idxstats "${bam}" | awk -F '\\t' '\$1 != "*" && \$3 > 0 { print \$1 "\\t" \$2 }' | sort -u > bam.mapped_contigs
    cut -f1,2 "${reference}.fai" | sort -u > reference.contigs
    incompatible_contigs=\$(comm -23 bam.mapped_contigs reference.contigs || true)
    if [[ -n "\${incompatible_contigs}" ]]; then
        echo "ERROR: BAM and reference contigs do not overlap; mapped contig names/lengths are incompatible." >&2
        echo "\${incompatible_contigs}" >&2
        exit 1
    fi

    samtools view -H "${bam}" | awk -F '\\t' '
        /^@SQ/ {
            sn = ""; ln = ""; m5 = ""
            for (i = 2; i <= NF; i++) {
                if (\$i ~ /^SN:/) { sn = substr(\$i, 4) }
                else if (\$i ~ /^LN:/) { ln = substr(\$i, 4) }
                else if (\$i ~ /^M5:/) { m5 = tolower(substr(\$i, 4)) }
            }
            if (sn != "") { print sn "\\t" ln "\\t" m5 }
        }
    ' > bam.header_contigs

    missing_m5=0
    while IFS=\$'\\t' read -r contig contig_length; do
        bam_m5=\$(awk -F '\\t' -v target="\${contig}" '\$1 == target { print \$3; exit }' bam.header_contigs)
        if [[ -z "\${bam_m5}" ]]; then
            missing_m5=1
            continue
        fi
        reference_m5=\$(samtools faidx "${reference}" "\${contig}" \\
            | awk 'NR > 1 { gsub(/[[:space:]]/, ""); printf "%s", toupper(\$0) }' \\
            | md5sum | cut -d ' ' -f1)
        if [[ "\${bam_m5,,}" != "\${reference_m5}" ]]; then
            echo "ERROR: BAM @SQ M5 does not match expected reference for mapped contig \${contig}." >&2
            echo "bam_m5=\${bam_m5,,} expected_reference_m5=\${reference_m5}" >&2
            exit 1
        fi
    done < bam.mapped_contigs

    if [[ "\${missing_m5}" -eq 1 ]]; then
        if [[ -n "${declaredReferenceSha256}" ]]; then
            expected_reference_sha256=\$(awk '!/^>/ { gsub(/[[:space:]]/, ""); printf "%s", toupper(\$0) }' "${reference}" \\
                | sha256sum | cut -d ' ' -f1)
            if [[ "${declaredReferenceSha256}" != "\${expected_reference_sha256}" ]]; then
                echo "ERROR: bam_reference_sha256 does not match normalized expected reference sequence." >&2
                exit 1
            fi
            echo "validated_reference_sha256=\${expected_reference_sha256}" >> bam_mapped_check.log
        fi
        echo "reference_identity=bam_sq_sn_ln" >> bam_mapped_check.log
    else
        echo "reference_identity=bam_sq_m5" >> bam_mapped_check.log
    fi
    {
        echo "total_reads=\${total_reads}"
        echo "mapped_reads=\${mapped_reads}"
    } >> bam_mapped_check.log

    # These channels are completed PrepareBamForAnalysis products.
    source "${params.code_root ?: projectDir}/scripts/ngs_input_snapshot.sh"
    ngs_input_snapshot "${bam}" aligned.bam true
    ngs_input_snapshot "${bai}" aligned.bam.bai true
    """
}
process FastqToUnalignedBam {
    label 'dorado_cpu'
    tag "fastq_to_unaligned_bam"
    input:
    path fastq
    output:
    path "reads.unaligned.bam", emit: bam
    script:
    """
    set -euo pipefail
    # Reference-free assembly takes the reads as an unaligned BAM.
    samtools import -@ ${task.cpus} -T '*' -0 "${fastq}" -o reads.unaligned.bam
    if [[ "\$(samtools view -c reads.unaligned.bam)" -eq 0 ]]; then
        echo "ERROR: FASTQ contains no reads." >&2
        exit 1
    fi
    chmod 0444 reads.unaligned.bam
    """
}
process BamToFastqForQC {
    label 'dorado_cpu'
    publishDir "${params.out_dir}/fastq_qc", mode: 'copy'
    tag "bam_to_fastq_for_qc"

    input:
    tuple path(bam), path(bai)

    output:
    path "reads_for_qc.fastq", emit: fastq
    path "bam_to_fastq_for_qc.log", emit: log

    script:
    """
    set -euo pipefail

    samtools fastq -@ ${task.cpus} "${bam}" > reads_for_qc.fastq 2> bam_to_fastq_for_qc.log
    read_count=\$(awk 'NR % 4 == 1 {c++} END {print c + 0}' reads_for_qc.fastq)
    echo "reads_written=\${read_count}" >> bam_to_fastq_for_qc.log
    if [[ "\${read_count}" -eq 0 ]]; then
        echo "ERROR: BAM-to-FASTQ conversion produced zero reads." >&2
        exit 1
    fi
    chmod 0444 reads_for_qc.fastq
    """
}
process PrepareReferenceForIGV {
    label 'dorado_cpu'
    publishDir "${params.out_dir}/align", mode: "${ngsResultPublishMode(workflow.workDir, params.out_dir)}", pattern: '*.{bam,bai,fasta,fai}'
    publishDir "${params.out_dir}/align", mode: 'copy', saveAs: { name -> name ==~ /.*\.(bam|bai|fasta|fai)$/ ? null : name }
    tag "reference_prepare"

    input:
    path reference, stageAs: 'expected-reference-source.fasta'

    output:
    path "reference.fasta", emit: reference_copy
    path "reference.fasta.fai", emit: reference_index
    path "reference_prepare.log", emit: log

    script:
    """
    set -euo pipefail
    source "${params.code_root ?: projectDir}/scripts/ngs_input_snapshot.sh"
    ngs_input_snapshot "${reference}" reference.fasta ${ (params.managed_reference_snapshot_sha256 || params.molbio_revision_binding?.binding_source in ['server_consumed_receipt', 'pooled_reference_set_receipt'] || params.comparison_panel_binding?.binding_source == 'server_approved_panel_receipt') ? 'true' : 'false' } true
    if ! ngs_reference_index "${reference}" reference.fasta ${ (params.managed_reference_snapshot_sha256 || params.molbio_revision_binding?.binding_source in ['server_consumed_receipt', 'pooled_reference_set_receipt'] || params.comparison_panel_binding?.binding_source == 'server_approved_panel_receipt') ? 'true' : 'false' } true; then
        samtools faidx reference.fasta > /dev/null 2>&1
        chmod 0444 reference.fasta.fai
    fi
    echo "Prepared reference.fasta and reference.fasta.fai for IGV" > reference_prepare.log
    """
}
