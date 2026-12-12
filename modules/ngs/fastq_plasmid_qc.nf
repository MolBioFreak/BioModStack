/**
 * NGS module extracted from the legacy aggregate Dorado module.
 * Process names are preserved to avoid behavior-changing call-site churn.
 */

def shellQuote(value) {
    String text = value == null ? '' : value.toString()
    return "'${text.replace("'", "'\"'\"'")}'"
}

include { ngsResultPublishMode } from './publication'

process FastqPlasmidQC {
    label 'fastq_qc_cpu'
    publishDir "${params.out_dir}/fastq_qc", mode: "${ngsResultPublishMode(workflow.workDir, params.out_dir)}", saveAs: { name -> name ==~ /.*\.(bam|bai|fasta|fai|fastq)(\.gz)?$/ ? name : null }
    publishDir "${params.out_dir}/fastq_qc", mode: 'copy', saveAs: { name -> name == 'construct_verification_input' || name ==~ /.*\.(bam|bai|fasta|fai|fastq)(\.gz)?$/ ? null : name }
    tag "fastq_qc"

    input:
    tuple path(bam, stageAs: 'source-aligned.bam'), path(bai, stageAs: 'source-aligned.bam.bai')
    path reference, stageAs: 'expected-reference-source.fasta'
    path fastq

    output:
    path "aligned.bam", emit: alignment_bam
    path "aligned.bam.bai", emit: alignment_bai
    path "read_lengths.tsv", emit: lengths
    path "fastq_qc_summary.tsv", emit: summary
    path "fastq_alignment_stats.tsv", emit: alignment_stats
    path "fastq_coverage.tsv", emit: coverage
    path "per_base_support.tsv", emit: per_base_support
    path "qc_manifest.json", emit: qc_manifest
    env published_directory, emit: verification_input
    path "construct_verification_input/**", type: 'file', hidden: true, emit: publication_files
    path "reference_qc.fasta", emit: reference
    path "reference_qc.fasta.fai", emit: reference_index
    path "igv_coverage_depth.bedgraph", emit: igv_coverage_depth
    path "igv_position_gradient.bedgraph", emit: igv_position_gradient
    path "igv_gc_content.bedgraph", emit: igv_gc_content
    path "igv_gc_zscore.bedgraph", emit: igv_gc_zscore
    path "igv_split_read_density.bedgraph", emit: igv_split_density
    path "igv_softclip_density.bedgraph", emit: igv_softclip_density
    path "igv_junction_hotspots.bed", emit: igv_hotspots
    path "igv_report_sites.bed", emit: igv_report_sites_bed
    path "igv_report_sites.tsv", emit: igv_report_sites_tsv
    path "igv_track_config.json", emit: igv_track_config
    path "igv_report.html", emit: igv_report, optional: true
    path "igv_report.log", emit: igv_report_log
    path "fastq_consensus.fasta", emit: consensus
    path "fastq_consensus.fasta.fai", emit: consensus_index
    path "fastq_consensus.log", emit: consensus_log
    path "consensus_pileup.ab1", emit: pileup_chromatogram, optional: true
    path "plasmid_summary/*", emit: plasmid_summary, optional: true
    path "fastq_qc.log", emit: log

    script:

    def retainedReference = (params.managed_reference_snapshot_sha256 || params.molbio_revision_binding?.binding_source in ['server_consumed_receipt', 'pooled_reference_set_receipt'] || params.comparison_panel_binding?.binding_source == 'server_approved_panel_receipt') ? 'true' : 'false'
    def retainedReadsArg = (params.ont_input_provenance?.source == 'managed_fastq_launch_snapshot' || params.pooled_assignment_target_binding?.binding_source == 'reviewed_pooled_assignment_summary' || (params.ont_input_mode ?: params.input_mode ?: '').toString() == 'bam') ? '--retained-source-reads' : ''
    def expectedSize = params.expected_plasmid_size == null ? '' : (params.expected_plasmid_size as Integer).toString()
    def minReadLength = (params.min_fastq_read_length ?: 0) as Integer
    if (minReadLength < 0) {
        throw new IllegalArgumentException('min_fastq_read_length must be >= 0')
    }
    def minimapPreset = ((params.fastq_minimap2_preset ?: 'map-ont') as String).trim()
    def minimapAllowSecondary = (params.fastq_minimap2_allow_secondary == true) ? 'true' : 'false'
    def igvTrackWindowBp = (params.igv_track_window_bp ?: 100) as Integer
    def igvReportMaxSites = (params.igv_report_max_sites ?: 40) as Integer
    def igvReportFlankingBp = (params.igv_report_flanking_bp ?: 200) as Integer
    def igvMinClipBp = (params.igv_min_clip_bp ?: 15) as Integer
    def perBaseMinDepth = (params.per_base_min_depth ?: 10) as Integer
    def consensusConfig = params.samtools_consensus_config == null ? '' : "--config ${shellQuote(params.samtools_consensus_config.toString())}"
    def codeRoot = params.code_root ?: projectDir
    def manifestJobId = ((params.job_id ?: 'local') as String).trim() ?: 'local'
    def declaredReferenceSha256 = params.reference_sequence_sha256?.toString()?.trim()?.toLowerCase() ?: ''
    if (declaredReferenceSha256 && !(declaredReferenceSha256 ==~ /[0-9a-f]{64}/)) {
        throw new IllegalArgumentException('reference_sequence_sha256 must be exactly 64 hexadecimal characters')
    }
    def workflowId = ((params.workflow_id ?: params.ont_workflow_id ?: 'ont_fastq_qc') as String).trim()
    if (!(workflowId in ['ont_fastq_qc', 'ont_plasmid_qc', 'ont_construct_screening', 'wf_clone_validation', 'ont_basecall_dna'])) {
        error('FASTQ plasmid QC requires a canonical workflow_id')
    }
    def workflowIdArg = shellQuote(workflowId)
    def inputMode = ((params.input_mode ?: params.ont_input_mode ?: 'fastq') as String).trim()
    if (!(inputMode in ['fastq', 'bam', 'pod5'])) {
        error('FASTQ plasmid QC requires a canonical input_mode')
    }
    def inputModeArg = shellQuote(inputMode)
    def allowSourceReadCountFallback = (inputMode != 'fastq') ? 'true' : 'false'
    """
    set -euo pipefail
    export published_directory="\$PWD/construct_verification_input"
    source "${params.code_root ?: projectDir}/scripts/ngs_input_snapshot.sh"

    if ! command -v samtools >/dev/null 2>&1; then
        echo "CRITICAL_FAILURE: SAMTOOLS_RUNTIME_UNAVAILABLE" >&2
        exit 127
    fi
    SAMTOOLS_CMD=(samtools)

    if ! command -v python3 >/dev/null 2>&1; then
        echo "CRITICAL_FAILURE: PYTHON_RUNTIME_UNAVAILABLE" >&2
        exit 127
    fi
    PYTHON_CMD=(python3)

    printf "read_id\\tlength_bp\\n" > read_lengths.tsv

    if [[ "${fastq}" == *.gz ]]; then
        reader="zcat"
    else
        reader="cat"
    fi

    \${reader} "${fastq}" | awk -v minlen=${minReadLength} '
        NR % 4 == 1 {
            id = substr(\$0, 2)
            split(id, parts, /[ \\t]/)
            read_id = parts[1]
        }
        NR % 4 == 2 {
            len = length(\$0)
            if (len >= minlen) print read_id "\\t" len
        }
        END {
            print (NR == 0 || NR % 4 != 0 ? "invalid" : NR / 4) > "fastq.accounting.tmp"
        }
    ' >> read_lengths.tsv

    read -r source_total_reads < fastq.accounting.tmp
    rm -f fastq.accounting.tmp
    [[ "\${source_total_reads}" != invalid ]] || { echo "CRITICAL_FAILURE: FASTQ_RECORD_ACCOUNTING_INVALID" >&2; exit 86; }
    reads_passing_length_filter=\$(awk 'NR > 1 {c++} END {print c + 0}' read_lengths.tsv)
    total_reads="\${source_total_reads}"
    total_bases=0
    read -r total_bases mean_read_length median_read_length n50_read_length < <("\${PYTHON_CMD[@]}" -c '
import sys
lengths = []
with open(sys.argv[1], encoding="utf-8") as fh:
    next(fh, None)
    for line in fh:
        parts = line.rstrip("\\n").split("\\t")
        if len(parts) >= 2 and parts[1].isdigit():
            lengths.append(int(parts[1]))
if not lengths:
    print("0 0 0 0")
else:
    lengths.sort()
    total = sum(lengths)
    n = len(lengths)
    mean = f"{total / n:.2f}"
    med = str(lengths[n // 2]) if n % 2 == 1 else f"{(lengths[n // 2 - 1] + lengths[n // 2]) / 2:.2f}"
    half = total / 2.0
    cum = 0
    n50 = 0
    for val in reversed(lengths):
        cum += val
        if cum >= half:
            n50 = val
            break
    print(f"{total} {mean} {med} {n50}")
' read_lengths.tsv)

    ngs_input_snapshot "${reference}" reference.snapshot.fasta ${retainedReference}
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
    ' reference.snapshot.fasta)" || { echo 'CRITICAL_FAILURE: REFERENCE_FASTA_INVALID' >&2; exit 96; }
    [[ "\${normalized_reference}" =~ ^[ACGTN]+\$ ]] || { echo 'CRITICAL_FAILURE: REFERENCE_FASTA_SYMBOL_INVALID' >&2; exit 96; }
    reference_sequence_sha256="\$(printf '%s' "\${normalized_reference}" | sha256sum | awk '{print \$1}')"
    if [[ -n "${declaredReferenceSha256}" && "\${reference_sequence_sha256}" != "${declaredReferenceSha256}" ]]; then
        echo "CRITICAL_FAILURE: REFERENCE_DIGEST_MISMATCH" >&2
        exit 95
    fi
    effective_reference_sha256="${declaredReferenceSha256}"
    if [[ -z "\${effective_reference_sha256}" ]]; then
        effective_reference_sha256="\${reference_sequence_sha256}"
    fi
    ngs_input_snapshot reference.snapshot.fasta reference_qc.fasta true true
    ngs_reference_index "${reference}" reference_qc.fasta ${retainedReference} true || "\${SAMTOOLS_CMD[@]}" faidx reference_qc.fasta
    reference_raw_sha256_after="\$(sha256sum reference.snapshot.fasta | awk '{print \$1}')"
    if [[ "\${reference_raw_sha256_before}" != "\${reference_raw_sha256_after}" ]]; then
        echo "CRITICAL_FAILURE: REFERENCE_SNAPSHOT_CHANGED" >&2
        exit 94
    fi
    reference_name=\$(head -n1 reference_qc.fasta.fai | cut -f1)
    reference_length=\$(head -n1 reference_qc.fasta.fai | cut -f2)

    expected_size="${expectedSize}"
    expected_size="\${expected_size:-\${reference_length}}"
    dimer_cutoff=\$(awk -v expected="\${expected_size}" 'BEGIN { printf "%d", int(expected * 1.5 + 0.5) }')
    trimer_cutoff=\$(awk -v expected="\${expected_size}" 'BEGIN { printf "%d", int(expected * 2.5 + 0.5) }')
    # Preliminary FASTQ-length cohort values before alignment accounting; overwritten below
    # with primary plasmid-mapped read counts so unmapped host/contaminant reads are separated.
    read -r dimer_like_reads trimer_plus_reads < <(awk -v d="\${dimer_cutoff}" -v t="\${trimer_cutoff}" '
        NR > 1 {
            len = \$2 + 0
            if (len >= d && len < t) dc++
            else if (len >= t) tc++
        }
        END { printf "%.0f %.0f\\n", dc + 0, tc + 0 }
    ' read_lengths.tsv)
    mean_read_to_reference_length_ratio=\$(awk -v mean="\${mean_read_length}" -v expected="\${expected_size}" 'BEGIN {
        if (expected > 0) printf "%.4f", mean / expected
        else printf "0"
    }')
    estimated_copy_number_mean="\${mean_read_to_reference_length_ratio}"
    allow_unfiltered_bam_accounting="${allowSourceReadCountFallback}"

    # Decode the BAM once for all flag counts and primary plasmid-mapped multimer metrics.
    # Keep independent secondary and supplementary bits, including records with both bits set;
    # flagstat's mutually exclusive categories are not equivalent to the original filters.
    "\${SAMTOOLS_CMD[@]}" view "${bam}" | awk -F '\t' -v d="\${dimer_cutoff:-0}" -v t="\${trimer_cutoff:-0}" '
        function cigar_qlen(cigar,   i, ch, num, q) {
            num = ""; q = 0
            for (i = 1; i <= length(cigar); i++) {
                ch = substr(cigar, i, 1)
                if (ch ~ /[0-9]/) { num = num ch; continue }
                if (num == "") continue
                if (ch ~ /[MIS=XH]/) q += (num + 0)
                num = ""
            }
            return q
        }
        {
            unmapped = int(\$2 / 4) % 2
            secondary = int(\$2 / 256) % 2
            supplementary = int(\$2 / 2048) % 2
            if (unmapped) u++; else m++
            if (!secondary && !supplementary) {
                rlen = (\$10 != "*" && \$10 != "") ? length(\$10) : cigar_qlen(\$6)
                if (unmapped) {
                    pu++
                    if (rlen >= d) ulong++
                } else {
                    pm++
                    pm_bases += rlen
                    if (rlen >= d && rlen < t) pdimer++
                    else if (rlen >= t) ptrimer++
                }
            }
            s += secondary; x += supplementary
        }
        END {
            pm_mean = (pm > 0) ? (pm_bases / pm) : 0
            printf "%.0f %.0f %.0f %.0f %.0f %.0f %.0f %.0f %.0f %.2f\\n", m + 0, u + 0, pm + 0, pu + 0, s + 0, x + 0, pdimer + 0, ptrimer + 0, ulong + 0, pm_mean
        }
    ' > bam.accounting.tmp
    read -r mapped_alignment_records unmapped_alignment_records mapped_reads unmapped_reads secondary_alignments supplementary_alignments dimer_like_reads trimer_plus_reads unmapped_long_reads mean_mapped_read_length < bam.accounting.tmp
    rm -f bam.accounting.tmp
    mean_read_to_reference_length_ratio=\$(awk -v mean="\${mean_mapped_read_length:-0}" -v expected="\${expected_size:-0}" -v mapped="\${mapped_reads:-0}" 'BEGIN {
        if (expected > 0 && mapped > 0) printf "%.4f", mean / expected
        else printf "0"
    }')
    estimated_copy_number_mean="\${mean_read_to_reference_length_ratio}"
    primary_mapped_reads="\${mapped_reads}"
    total_alignment_records=\$((mapped_alignment_records + unmapped_alignment_records))
    logical_read_records=\$((mapped_reads + unmapped_reads))
    expected_bam_reads="\${reads_passing_length_filter}"
    if [[ "\${allow_unfiltered_bam_accounting:-false}" == "true" && "\${logical_read_records}" -eq "\${source_total_reads}" ]]; then
        expected_bam_reads="\${source_total_reads}"
    fi
    if [[ "\${logical_read_records}" -ne "\${expected_bam_reads}" ]]; then
        echo "CRITICAL_FAILURE: FASTQ_BAM_READ_ACCOUNTING_MISMATCH expected=\${expected_bam_reads} source=\${source_total_reads} primary_records=\${logical_read_records}" >&2
        exit 86
    fi
    mapping_rate_pct=\$(awk -v mapped="\${mapped_reads}" -v total="\${expected_bam_reads}" 'BEGIN {
        if (total > 0) printf "%.4f", (100.0 * mapped) / total
        else printf "0"
    }')
    primary_mapping_rate_pct="\${mapping_rate_pct}"

    printf "reference\\tposition\\tdepth\\n" > fastq_coverage.tsv
    "\${SAMTOOLS_CMD[@]}" depth -aa "${bam}" | awk 'BEGIN { OFS="\\t" } { print \$1, \$2, \$3 }' >> fastq_coverage.tsv
    read -r coverage_positions covered_positions mean_coverage median_coverage < <("\${PYTHON_CMD[@]}" -c '
import sys
depths = []
with open(sys.argv[1], encoding="utf-8") as fh:
    next(fh, None)
    for line in fh:
        parts = line.rstrip("\\n").split("\\t")
        if len(parts) >= 3:
            try:
                depths.append(int(float(parts[2])))
            except ValueError:
                pass
if not depths:
    print("0 0 0 0")
else:
    depths.sort()
    n = len(depths)
    covered = sum(1 for v in depths if v > 0)
    mean = f"{sum(depths) / n:.4f}"
    med = str(depths[n // 2]) if n % 2 == 1 else f"{(depths[n // 2 - 1] + depths[n // 2]) / 2:.4f}"
    print(f"{n} {covered} {mean} {med}")
' fastq_coverage.tsv)
    covered_fraction_pct=\$(awk -v covered="\${covered_positions}" -v total="\${reference_length}" 'BEGIN {
        if (total > 0) printf "%.4f", (100.0 * covered) / total
        else printf "0"
    }')

    has_called_consensus_base() {
        awk '
            BEGIN { headers = 0; called = 0 }
            /^>/ { headers++; next }
            {
                line = toupper(\$0)
                if (line ~ /[ACGT]/) called = 1
            }
            END { exit(headers == 1 && called ? 0 : 1) }
        ' "\$1"
    }

    consensus_status="not_run"
    workflow_status="completed"
    verification_reason_code="phase1_manual_review_required"
    rm -f fastq_consensus.fasta fastq_consensus.fasta.fai
    if ! "\${SAMTOOLS_CMD[@]}" consensus --mode bayesian ${consensusConfig} -f fasta "${bam}" > fastq_consensus.fasta 2> fastq_consensus.log; then
        echo "CRITICAL_FAILURE: SAMTOOLS_CONSENSUS_FAILED" | tee -a fastq_consensus.log >&2
        rm -f fastq_consensus.fasta fastq_consensus.fasta.fai
        exit 86
    fi
    if ! has_called_consensus_base fastq_consensus.fasta; then
        echo "CRITICAL_FAILURE: SAMTOOLS_CONSENSUS_EMPTY" | tee -a fastq_consensus.log >&2
        rm -f fastq_consensus.fasta fastq_consensus.fasta.fai
        exit 86
    fi
    consensus_status="ok"

    if ! "\${SAMTOOLS_CMD[@]}" faidx fastq_consensus.fasta >> fastq_consensus.log 2>&1; then
        echo "CRITICAL_FAILURE: SAMTOOLS_CONSENSUS_INDEX_FAILED" | tee -a fastq_consensus.log >&2
        rm -f fastq_consensus.fasta fastq_consensus.fasta.fai
        exit 86
    fi
    consensus_name=\$(awk 'NR == 1 {gsub(/^>/, "", \$0); print \$0; exit}' fastq_consensus.fasta)
    consensus_length=\$(awk 'NR > 1 {gsub(/\\r/, "", \$0); s += length(\$0)} END {print s + 0}' fastq_consensus.fasta)
    igv_report_status="not_generated"
    igv_report_cli_available=0

    if [[ ! -f "${codeRoot}/scripts/build_fastq_igv_tracks.py" ]]; then
        echo "Missing parser script: ${codeRoot}/scripts/build_fastq_igv_tracks.py" >&2
        exit 1
    fi
    if [[ ! -f "${codeRoot}/scripts/build_fastq_support_tables.py" ]]; then
        echo "Missing parser script: ${codeRoot}/scripts/build_fastq_support_tables.py" >&2
        exit 1
    fi
    if [[ ! -f "${codeRoot}/scripts/build_sequence_qc_manifest.py" ]]; then
        echo "Missing parser script: ${codeRoot}/scripts/build_sequence_qc_manifest.py" >&2
        exit 1
    fi

    "\${PYTHON_CMD[@]}" "${codeRoot}/scripts/build_fastq_igv_tracks.py" \\
        --bam "${bam}" \\
        --reference-fasta reference_qc.fasta \\
        --coverage-tsv fastq_coverage.tsv \\
        --samtools-cmd "\${SAMTOOLS_CMD[@]}" \\
        --window-bp ${igvTrackWindowBp} \\
        --hotspot-max ${igvReportMaxSites} \\
        --min-clip-bp ${igvMinClipBp} \\
        --out-coverage-depth igv_coverage_depth.bedgraph \\
        --out-position-gradient igv_position_gradient.bedgraph \\
        --out-gc-content igv_gc_content.bedgraph \\
        --out-gc-zscore igv_gc_zscore.bedgraph \\
        --out-split-read-density igv_split_read_density.bedgraph \\
        --out-softclip-density igv_softclip_density.bedgraph \\
        --out-junction-hotspots-bed igv_junction_hotspots.bed \\
        --out-report-sites-bed igv_report_sites.bed \\
        --out-report-sites-tsv igv_report_sites.tsv

    "\${PYTHON_CMD[@]}" "${codeRoot}/scripts/build_fastq_support_tables.py" \\
        --bam "${bam}" \\
        --reference-fasta reference_qc.fasta \\
        --out-per-base-support per_base_support.tsv \\
        --min-depth ${perBaseMinDepth} \\
        --samtools-cmd "\${SAMTOOLS_CMD[@]}"

    bam_local=\$(basename "${bam}")
    bai_local=\$(basename "${bai}")
    if [[ "\${bam_local}" != "aligned.bam" ]]; then
        ngs_input_snapshot "${bam}" aligned.bam true true
        bam_local="aligned.bam"
    fi
    if [[ "\${bai_local}" != "aligned.bam.bai" ]]; then
        ngs_input_snapshot "${bai}" aligned.bam.bai true true
        bai_local="aligned.bam.bai"
    fi

    if [[ ! -f "${codeRoot}/scripts/build_small_igv_report_inputs.py" ]]; then
        echo "Missing report input builder: ${codeRoot}/scripts/build_small_igv_report_inputs.py" >&2
        exit 1
    fi
    if [[ ! -f "${codeRoot}/scripts/validate_standalone_igv_report.py" ]]; then
        echo "Missing standalone report validator: ${codeRoot}/scripts/validate_standalone_igv_report.py" >&2
        exit 1
    fi
    "\${PYTHON_CMD[@]}" "${codeRoot}/scripts/build_small_igv_report_inputs.py" \
        --job-id "${manifestJobId}" \
        --mode primary \
        --reference-fasta reference_qc.fasta \
        --reference-index reference_qc.fasta.fai \
        --alignment-bam "\${bam_local}" \
        --alignment-bai "\${bai_local}" \
        --coverage-depth igv_coverage_depth.bedgraph \
        --position-gradient igv_position_gradient.bedgraph \
        --gc-content igv_gc_content.bedgraph \
        --gc-zscore igv_gc_zscore.bedgraph \
        --split-read-density igv_split_read_density.bedgraph \
        --soft-clip-density igv_softclip_density.bedgraph \
        --junction-hotspots igv_junction_hotspots.bed \
        --out-track-config igv_track_config.json \
        --out-standalone-track-config igv_standalone_track_config.json \
        --out-reference-config igv_reference_config.json

    : > igv_report.log

    # The standalone page is an extra download. When it cannot be made the reason is
    # recorded and the QC result goes on; the integrated IGV view reads the BAM directly.
    igv_report_cli_available=1
    igv_report_status="created"
    igv_export_unavailable() {
        echo "IGV_REPORT_UNAVAILABLE: \$1" | tee -a igv_report.log >&2
        rm -f igv_report.html
        igv_report_status="unavailable_\${1%% *}"
    }
    rm -f igv_report.html
    if ! command -v create_report >/dev/null 2>&1; then
        igv_report_cli_available=0
        igv_export_unavailable CREATE_REPORT_UNAVAILABLE
    elif ! create_report igv_report_sites.bed \
        --fasta reference_qc.fasta \
        --track-config igv_standalone_track_config.json \
        --flanking ${igvReportFlankingBp} \
        --title "FASTQ Plasmid QC IGV Report (Portable)" \
        --subsample 0.002 \
        --template /opt/bms/igv-reports/igv_variant_standalone.html \
        --standalone \
        --output igv_report.html >> igv_report.log 2>&1; then
        igv_export_unavailable CREATE_REPORT_FAILED
    elif [[ ! -s igv_report.html ]]; then
        igv_export_unavailable ARTIFACT_EMPTY
    elif ! "\${PYTHON_CMD[@]}" "${codeRoot}/scripts/validate_standalone_igv_report.py" \
        --report igv_report.html \
        --template /opt/bms/igv-reports/igv_variant_standalone.html \
        --igv-js /opt/bms/igv-reports/igv.min.js \
        --max-bytes 100663296 >> igv_report.log 2>&1; then
        igv_export_unavailable VALIDATE_FAILED
    elif [[ "\$(wc -c < igv_report.html)" -gt 100663296 ]]; then
        igv_export_unavailable "ARTIFACT_OVERSIZED max_bytes=100663296"
    fi

    {
        echo "igv_report_cli_available=\${igv_report_cli_available}"
        echo "igv_report_status=\${igv_report_status}"
    } >> igv_report.log

    {
        echo -e "metric\\tvalue"
        echo -e "reference_name\\t\${reference_name}"
        echo -e "reference_length\\t\${reference_length}"
        echo -e "expected_plasmid_size\\t\${expected_size}"
        echo -e "min_fastq_read_length\\t${minReadLength}"
        echo -e "fastq_minimap2_preset\\t${minimapPreset}"
        echo -e "fastq_minimap2_allow_secondary\\t${minimapAllowSecondary}"
        echo -e "total_reads\\t\${total_reads}"
        echo -e "reads_passing_length_filter\\t\${reads_passing_length_filter}"
        echo -e "total_bases\\t\${total_bases}"
        echo -e "mean_read_length_bp\\t\${mean_read_length}"
        echo -e "mean_mapped_read_length_bp\\t\${mean_mapped_read_length}"
        echo -e "median_read_length_bp\\t\${median_read_length}"
        echo -e "n50_read_length_bp\\t\${n50_read_length}"
        echo -e "mean_read_to_reference_length_ratio\\t\${mean_read_to_reference_length_ratio}"
        echo -e "estimated_copy_number_mean\\t\${estimated_copy_number_mean}"
        echo -e "dimer_like_reads\\t\${dimer_like_reads}"
        echo -e "trimer_plus_reads\\t\${trimer_plus_reads}"
        echo -e "unmapped_long_reads\\t\${unmapped_long_reads}"
        echo -e "mapped_reads\\t\${mapped_reads}"
        echo -e "unmapped_reads\\t\${unmapped_reads}"
        echo -e "logical_read_records\\t\${logical_read_records}"
        echo -e "mapped_alignment_records\\t\${mapped_alignment_records}"
        echo -e "unmapped_alignment_records\\t\${unmapped_alignment_records}"
        echo -e "total_alignment_records\\t\${total_alignment_records}"
        echo -e "mapping_rate_pct\\t\${mapping_rate_pct}"
        echo -e "primary_mapped_reads\\t\${primary_mapped_reads}"
        echo -e "primary_mapping_rate_pct\\t\${primary_mapping_rate_pct}"
        echo -e "secondary_alignments\\t\${secondary_alignments}"
        echo -e "supplementary_alignments\\t\${supplementary_alignments}"
        echo -e "coverage_positions\\t\${coverage_positions}"
        echo -e "covered_positions\\t\${covered_positions}"
        echo -e "covered_fraction_pct\\t\${covered_fraction_pct}"
        echo -e "mean_coverage_depth\\t\${mean_coverage}"
        echo -e "median_coverage_depth\\t\${median_coverage}"
        echo -e "consensus_status\\t\${consensus_status}"
        echo -e "consensus_name\\t\${consensus_name}"
        echo -e "consensus_length\\t\${consensus_length}"
        echo -e "igv_track_window_bp\\t${igvTrackWindowBp}"
        echo -e "igv_report_max_sites\\t${igvReportMaxSites}"
        echo -e "igv_report_flanking_bp\\t${igvReportFlankingBp}"
        echo -e "igv_report_cli_available\\t\${igv_report_cli_available}"
        echo -e "igv_report_status\\t\${igv_report_status}"
    } > fastq_alignment_stats.tsv

    {
        echo -e "metric\\tvalue"
        echo -e "reference_name\\t\${reference_name}"
        echo -e "reference_length\\t\${reference_length}"
        echo -e "reads_considered\\t\${reads_passing_length_filter}"
        echo -e "mapped_reads\\t\${mapped_reads}"
        echo -e "mapping_rate_pct\\t\${mapping_rate_pct}"
        echo -e "fastq_minimap2_preset\\t${minimapPreset}"
        echo -e "fastq_minimap2_allow_secondary\\t${minimapAllowSecondary}"
        echo -e "mean_read_length_bp\\t\${mean_read_length}"
        echo -e "mean_mapped_read_length_bp\\t\${mean_mapped_read_length}"
        echo -e "n50_read_length_bp\\t\${n50_read_length}"
        echo -e "mean_read_to_reference_length_ratio\\t\${mean_read_to_reference_length_ratio}"
        echo -e "estimated_copy_number_mean\\t\${estimated_copy_number_mean}"
        echo -e "dimer_like_reads\\t\${dimer_like_reads}"
        echo -e "trimer_plus_reads\\t\${trimer_plus_reads}"
        echo -e "unmapped_long_reads\\t\${unmapped_long_reads}"
        echo -e "mean_coverage_depth\\t\${mean_coverage}"
        echo -e "covered_fraction_pct\\t\${covered_fraction_pct}"
        echo -e "consensus_status\\t\${consensus_status}"
        echo -e "consensus_length\\t\${consensus_length}"
        echo -e "igv_report_status\\t\${igv_report_status}"
    } > fastq_qc_summary.tsv

    {
        echo "FASTQ plasmid QC complete"
        echo "Reference: \${reference_name} (\${reference_length} bp)"
        echo "Reads considered: \${reads_passing_length_filter} (source total: \${source_total_reads}); mapped: \${mapped_reads} (rate \${mapping_rate_pct}%)"
        echo "Read length mean/N50: \${mean_read_length}/\${n50_read_length} bp"
        echo "Coverage mean/median: \${mean_coverage}/\${median_coverage}"
        echo "Consensus: \${consensus_status} (\${consensus_length} bp)"
    } > fastq_qc.log

    if [[ -f fastq_consensus.fasta ]]; then chmod 0444 fastq_consensus.fasta; fi
    # Read-pileup chromatogram for sequence viewers. It is an extra download:
    # when it cannot be written the QC result is unchanged.
    igv_report_args=(--igv-report-unavailable "\${igv_report_status}")
    if [[ -f igv_report.html ]]; then igv_report_args=(--igv-report igv_report.html); fi
    pileup_args=()
    if [[ -f fastq_consensus.fasta ]] && "\${PYTHON_CMD[@]}" "${codeRoot}/scripts/write_pileup_ab1.py" \\
        --per-base-support per_base_support.tsv \\
        --consensus-fasta fastq_consensus.fasta \\
        --out consensus_pileup.ab1 \\
        --sample "${manifestJobId}" \\
        --reads "${fastq}" \\
        --minimap2-preset "${minimapPreset}" \\
        --threads ${task.cpus} \\
        --samtools-cmd "\${SAMTOOLS_CMD[@]}" >> fastq_qc.log 2>&1; then
        pileup_args=(--pileup-chromatogram consensus_pileup.ab1)
    else
        rm -f consensus_pileup.ab1
    fi
    "\${PYTHON_CMD[@]}" "${codeRoot}/scripts/build_construct_verification_input.py" \\
        --reference-fasta reference_qc.fasta \\
        --expected-reference-sha256 "\${effective_reference_sha256}" \\
        --source-reads "${fastq}" \\
        --consensus-fasta fastq_consensus.fasta \\
        --retained-consensus ${retainedReadsArg} \\
        --consensus-method samtools_consensus \\
        --out-dir construct_verification_input

    # Summary page files, restated from the outputs above; an extra, never a completion condition.
    # Run BEFORE build_sequence_qc_manifest.py so fastq_qc.log is finalized before its digest is recorded.
    if [[ -f fastq_consensus.fasta ]]; then
        "\${PYTHON_CMD[@]}" "${codeRoot}/scripts/build_plasmid_summary.py" \\
            --sample "${manifestJobId}" \\
            --consensus-fasta fastq_consensus.fasta \\
            --per-base-support per_base_support.tsv \\
            --alignment-stats fastq_alignment_stats.tsv \\
            --read-lengths read_lengths.tsv \\
            --coordinates reference --expected-sequence-provided \\
            --out-dir plasmid_summary >> fastq_qc.log 2>&1 || rm -rf plasmid_summary
    fi

    "\${PYTHON_CMD[@]}" "${codeRoot}/scripts/build_sequence_qc_manifest.py" \\
        --out qc_manifest.json \\
        --job-id "${manifestJobId}" \\
        --workflow-id ${workflowIdArg} \\
        --input-mode ${inputModeArg} \\
        --sample-name "fastq_plasmid_qc" \\
        --reference-fasta reference_qc.fasta \\
        --expected-sha256 "\${effective_reference_sha256}" \\
        --reference-index reference_qc.fasta.fai \\
        --summary fastq_qc_summary.tsv \\
        --read-lengths read_lengths.tsv \\
        --alignment-stats fastq_alignment_stats.tsv \\
        --coverage fastq_coverage.tsv \\
        --per-base-support per_base_support.tsv \\
        --consensus fastq_consensus.fasta \\
        --consensus-index fastq_consensus.fasta.fai \\
        --consensus-log fastq_consensus.log \\
        --consensus-status "\${consensus_status}" \\
        --workflow-status "\${workflow_status}" \\
        --verification-status review_required \\
        --verification-reason-code "\${verification_reason_code}" \\
        --alignment-bam "\${bam_local}" \\
        --alignment-bai "\${bai_local}" \\
        --igv-coverage-depth igv_coverage_depth.bedgraph \\
        --igv-position-gradient igv_position_gradient.bedgraph \\
        --igv-gc-content igv_gc_content.bedgraph \\
        --igv-gc-zscore igv_gc_zscore.bedgraph \\
        --igv-split-read-density igv_split_read_density.bedgraph \\
        --igv-softclip-density igv_softclip_density.bedgraph \\
        --igv-junction-hotspots igv_junction_hotspots.bed \\
        --igv-report-sites-bed igv_report_sites.bed \\
        --igv-report-sites-tsv igv_report_sites.tsv \\
        --igv-track-config igv_track_config.json \\
        "\${igv_report_args[@]}" \\
        --igv-report-log igv_report.log \\
        "\${pileup_args[@]}" \\
        --log fastq_qc.log
    # Native writers are finished; metadata/logs remain private publications.
    for completed in aligned.bam aligned.bam.bai reference_qc.fasta reference_qc.fasta.fai fastq_consensus.fasta fastq_consensus.fasta.fai; do
        if [[ -f "\${completed}" && ! -L "\${completed}" ]] && (( (8#\$(stat -c %a "\${completed}") & 8#222) != 0 )); then chmod 0444 "\${completed}"; fi
    done
    """
}
