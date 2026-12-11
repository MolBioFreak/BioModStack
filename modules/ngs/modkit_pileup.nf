/**
 * NGS module extracted from the legacy aggregate Dorado module.
 * Process names are preserved to avoid behavior-changing call-site churn.
 */

include { ngsResultPublishMode } from './publication'

process ValidateModifiedBaseBam {
    label 'dorado_cpu'
    publishDir "${params.out_dir}/methylation", mode: "${ngsResultPublishMode(workflow.workDir, params.out_dir)}", pattern: '*.{bam,bai}'
    publishDir "${params.out_dir}/methylation", mode: 'copy', saveAs: { name -> name ==~ /.*\.(bam|bai)$/ ? null : name }
    tag "modified_base_tag_check"

    input:
    tuple path(bam, stageAs: 'modified-base-source.bam'), path(bai, stageAs: 'modified-base-source.bam.bai')

    output:
    tuple path("modified_base_input.bam"), path("modified_base_input.bam.bai"), emit: bam
    path "modified_base_tag_check.log", emit: log

    script:
    """
    set -euo pipefail

    samtools quickcheck -v "${bam}"
    # Count total and mapped records from the BAM index in O(contigs) instead of scanning the BAM twice.
    read -r total_records mapped_records < <(samtools idxstats "${bam}" | awk -F '\\t' '
        {
            if (\$1 != "*") mapped += (\$3 + 0)
            total += (\$3 + 0) + (\$4 + 0)
        }
        END { printf "%.0f %.0f\\n", total + 0, mapped + 0 }
    ')

    # Single pass over mapped reads (-F 4): match any valid MM/Mm block (including multi-mod
    # 5mC_5hmC headers like C+h?;C+m?,5,12; and zero-delta implicit blocks) + ML/Ml tags.
    tagged_records=\$(samtools view -F 4 "${bam}" | awk -F '\\t' '
        {
            has_mm = 0
            has_ml = 0
            has_implicit_mm = 0
            for (i = 12; i <= NF; i++) {
                if (\$i ~ /^M[Mm]:Z:/ && \$i ~ /[ACGTUN][+-][^,;]+/) {
                    has_mm = 1
                    if (\$i ~ /[ACGTUN][+-][^,;]*\\.;/) has_implicit_mm = 1
                }
                if (\$i ~ /^M[Ll]:B:[cCsSiI](,[0-9]+)*\$/) has_ml = 1
            }
            if ((has_mm && has_ml) || has_implicit_mm) c++
        }
        END { print c + 0 }
    ')
    {
        echo "total_records=\${total_records}"
        echo "mapped_records=\${mapped_records}"
        echo "modified_base_tagged_records=\${tagged_records}"
    } > modified_base_tag_check.log

    if [[ "\${mapped_records}" -eq 0 ]]; then
        echo "ERROR: BAM contains no mapped reads for modkit; reference alignment is required." >&2
        exit 1
    fi

    if [[ "\${tagged_records}" -eq 0 ]]; then
        echo "ERROR: BAM has no valid mapped MM/ML (or Mm/Ml) modified-base tags required by modkit." >&2
        echo "Basecall POD5 with --modified-bases or provide a BAM containing MM/ML tags." >&2
        exit 1
    fi

    # Zero-copy link to validated alignment products (avoids duplicating multi-GB BAMs on disk).
    ln -sf "\$(realpath "${bam}")" modified_base_input.bam
    ln -sf "\$(realpath "${bai}")" modified_base_input.bam.bai
    """
}
process ModkitPileup {
    label 'dorado_cpu'
    publishDir "${params.out_dir}/methylation", mode: 'copy'
    tag "pileup"

    input:
    tuple path(bam, stageAs: 'modkit-input.bam'), path(bai, stageAs: 'modkit-input.bam.bai')
    path reference, stageAs: 'modkit-reference.fasta'

    output:
    path "methylation.bed", emit: bed
    path "pileup.log", emit: log

    script:
    def filterThreshold = ''
    if (params.modkit_filter_threshold != null && params.modkit_filter_threshold.toString().trim() != '') {
        BigDecimal threshold
        try {
            threshold = new BigDecimal(params.modkit_filter_threshold.toString().trim())
        } catch (NumberFormatException exc) {
            throw new IllegalArgumentException('modkit_filter_threshold must be numeric')
        }
        if (threshold < 0 || threshold > 1) {
            throw new IllegalArgumentException('modkit_filter_threshold must be between 0 and 1')
        }
        filterThreshold = "--filter-threshold ${threshold.toPlainString()}"
    }
    """
    set -o pipefail
    modkit pileup \\
        "${bam}" \\
        methylation.bed \\
        --ref "${reference}" \\
        ${filterThreshold} \\
        --threads ${task.cpus} \\
        2>&1 | tee pileup.log
    """
}
