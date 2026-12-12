/**
 * NGS module extracted from the legacy aggregate Dorado module.
 * Process names are preserved to avoid behavior-changing call-site churn.
 */

process ModkitSummary {
    label 'dorado_cpu'
    publishDir "${params.out_dir}/methylation", mode: 'copy'
    tag "summary"

    input:
    tuple path(bam), path(bai)

    output:
    path "modkit_summary.tsv", emit: summary
    path "summary.log", emit: log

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
    def samplingArgs = '--no-sampling'
    if (params.modkit_summary_num_reads != null && params.modkit_summary_num_reads.toString().trim() != '') {
        def numReads = params.modkit_summary_num_reads as Integer
        def seed = (params.modkit_summary_seed ?: 42) as Integer
        if (numReads > 0) {
            samplingArgs = "--num-reads ${numReads} --seed ${seed}"
        }
    }
    """
    modkit summary \\
        "${bam}" \\
        --tsv \\
        --threads ${task.cpus} \\
        ${filterThreshold} \\
        ${samplingArgs} \\
        > modkit_summary.tsv \\
        2>summary.log
    """
}
