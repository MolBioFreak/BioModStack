import { useCallback, useEffect, useMemo, useState } from 'react';
import type { Data, Layout } from 'plotly.js';

import type { Job } from '../../../lib/api';
import type { OntMultimerBinCategory, OntMultimerSummary } from '../../../lib/ontFastqQcResult';
import { useThemeColors, useThemePlotlyLayout } from '../../../components/useThemeColors';
import { parseFastaRecords } from './methylationParser';
import {
    fetchTextRange,
    isFetchNotFoundError,
    parseMultimerCandidates,
    parseNumericMetricsFromSummaryTable,
    parseReadLengths,
    parseSummaryTable,
    summaryTableLookup,
} from './reportParsers';
import {
    DIMER_CONSENSUS_MAX_BYTES,
    DIMER_CONSENSUS_PREVIEW_CHARS,
    MULTIMER_CANDIDATES_MAX_BYTES,
    MULTIMER_LENGTHS_MAX_BYTES,
    MULTIMER_SUMMARY_MAX_BYTES,
    REFERENCE_FASTA_MAX_BYTES,
    type MultimerArtifacts,
    type MultimerCandidateRow,
    type MultimerReportData,
    type SummaryTable,
} from './types';

interface UseMultimerAnalysisParams {
    selectedJob: Job | null;
    selectedJobParams: Record<string, unknown>;
    isCanonicalFastqQcRun: boolean;
    shouldShowMultimerInspector: boolean;
    multimerArtifacts: MultimerArtifacts;
    selectedReferenceFastaUrl: string | null;
    toDownloadHref: (path: string, jobId?: string) => string | null;
    authoritativeSummary?: OntMultimerSummary | null;
}

const CATEGORY_META: Record<OntMultimerBinCategory, { label: string; colorKey: 'sub' | 'monomer' | 'dimer' | 'multimer' | 'unclassified' }> = {
    sub_monomer: { label: 'Sub-monomer / fragment', colorKey: 'sub' },
    monomer_band: { label: 'Monomer band', colorKey: 'monomer' },
    dimer_band: { label: 'Dimer band', colorKey: 'dimer' },
    multimer_band: { label: 'Multimer band', colorKey: 'multimer' },
    unclassified: { label: 'Unclassified', colorKey: 'unclassified' },
};

export function classifyReadLengthFallback(
    value: number,
    cutoffs: { subMonomerCutoff: number | null; dimerCutoff: number | null; trimerCutoff: number | null; tetramerCutoff: number | null },
): OntMultimerBinCategory {
    if (Number.isFinite(cutoffs.subMonomerCutoff as number) && value < (cutoffs.subMonomerCutoff as number)) {
        return 'sub_monomer';
    }
    if (Number.isFinite(cutoffs.dimerCutoff as number) && value < (cutoffs.dimerCutoff as number)) {
        return 'monomer_band';
    }
    if (Number.isFinite(cutoffs.trimerCutoff as number) && value < (cutoffs.trimerCutoff as number)) {
        return 'dimer_band';
    }
    if (Number.isFinite(cutoffs.trimerCutoff as number) || Number.isFinite(cutoffs.tetramerCutoff as number)) {
        return 'multimer_band';
    }
    return 'unclassified';
}

export function useMultimerAnalysis({
    selectedJob,
    selectedJobParams,
    isCanonicalFastqQcRun,
    shouldShowMultimerInspector,
    multimerArtifacts,
    selectedReferenceFastaUrl,
    toDownloadHref,
    authoritativeSummary,
}: UseMultimerAnalysisParams) {
    const themeColors = useThemeColors();
    const basePlotlyLayout = useThemePlotlyLayout();
    const [multimerLoading, setMultimerLoading] = useState(false);
    const [multimerError, setMultimerError] = useState<string | null>(null);
    const [multimerReport, setMultimerReport] = useState<MultimerReportData | null>(null);

    const categoryColor = useCallback((category: OntMultimerBinCategory): string => {
        const key = CATEGORY_META[category].colorKey;
        if (key === 'sub') return themeColors.textSecondary;
        if (key === 'monomer') return themeColors.success;
        if (key === 'dimer') return themeColors.warning;
        if (key === 'multimer') return themeColors.error;
        return themeColors.link;
    }, [themeColors.error, themeColors.link, themeColors.success, themeColors.textSecondary, themeColors.warning]);

    const multimerSummaryDownloadHref = multimerArtifacts.summaryPath
        ? toDownloadHref(multimerArtifacts.summaryPath, selectedJob?.id || undefined)
        : null;
    const multimerLengthsDownloadHref = multimerArtifacts.lengthsPath
        ? toDownloadHref(multimerArtifacts.lengthsPath, selectedJob?.id || undefined)
        : null;
    const multimerCandidatesDownloadHref = multimerArtifacts.candidatesPath
        ? toDownloadHref(multimerArtifacts.candidatesPath, selectedJob?.id || undefined)
        : null;
    const fastqAlignmentSummaryDownloadHref = multimerArtifacts.dimerSummaryPath
        ? toDownloadHref(multimerArtifacts.dimerSummaryPath, selectedJob?.id || undefined)
        : null;
    const fastqConsensusDownloadHref = (multimerArtifacts.dominantDimerConsensusPath || multimerArtifacts.dimerConsensusPath)
        ? toDownloadHref(
            multimerArtifacts.dominantDimerConsensusPath || multimerArtifacts.dimerConsensusPath || '',
            selectedJob?.id || undefined,
        )
        : null;
    const fastqQcLogDownloadHref = multimerArtifacts.logPath
        ? toDownloadHref(multimerArtifacts.logPath, selectedJob?.id || undefined)
        : null;

    const authSummary = multimerReport?.authoritativeSummary ?? null;
    const multimerMetrics = useMemo(() => multimerReport?.metrics || {}, [multimerReport?.metrics]);
    const expectedPlasmidSize = authSummary?.reference_length_bp != null && Number.isFinite(authSummary.reference_length_bp)
        ? authSummary.reference_length_bp
        : Number.isFinite(multimerMetrics.expected_plasmid_size)
            ? multimerMetrics.expected_plasmid_size
            : Number.parseFloat(String(selectedJobParams.expected_plasmid_size ?? ''));
    const multimerSummaryLookup = useMemo(() => summaryTableLookup(multimerReport?.summary), [multimerReport?.summary]);
    const readMultimerMetric = useCallback((keys: string[]): number => {
        for (const key of keys) {
            const fromMetrics = multimerMetrics[key];
            if (Number.isFinite(fromMetrics)) return Number(fromMetrics);
            const raw = multimerSummaryLookup.get(key.toLowerCase());
            if (raw == null) continue;
            const fromSummary = Number.parseFloat(raw);
            if (Number.isFinite(fromSummary)) return fromSummary;
        }
        return 0;
    }, [multimerMetrics, multimerSummaryLookup]);

    const multimerClassCounts = useMemo(() => {
        if (authSummary && authSummary.source_mode !== 'unavailable' && authSummary.bins.length > 0) {
            const counts = { subMonomer: 0, monomer: 0, dimer: 0, trimer: 0, highOrder: 0, unclassified: 0 };
            for (const bin of authSummary.bins) {
                const n = Math.max(0, Math.round(bin.count));
                if (bin.category === 'sub_monomer') counts.subMonomer += n;
                else if (bin.category === 'monomer_band') counts.monomer += n;
                else if (bin.category === 'dimer_band') counts.dimer += n;
                else if (bin.category === 'multimer_band') counts.highOrder += n;
                else counts.unclassified += n;
            }
            return counts;
        }
        return {
            subMonomer: Math.max(0, Math.round(readMultimerMetric(['sub_monomer_reads', 'short_fragment_reads']))),
            monomer: Math.max(0, Math.round(readMultimerMetric(['monomer_like_reads', 'monomer_reads']))),
            dimer: Math.max(0, Math.round(readMultimerMetric(['dimer_candidate_reads', 'dimer_reads']))),
            trimer: Math.max(0, Math.round(readMultimerMetric(['trimer_reads']))),
            highOrder: Math.max(0, Math.round(readMultimerMetric(['multimer_candidate_reads', 'tetramer_plus_reads']))),
            unclassified: 0,
        };
    }, [authSummary, readMultimerMetric]);

    const totalClassifiedReads = useMemo(() => {
        if (authSummary && authSummary.source_mode !== 'unavailable') {
            return Math.max(0, Math.round(authSummary.total_reads));
        }
        return multimerClassCounts.subMonomer + multimerClassCounts.monomer + multimerClassCounts.dimer + multimerClassCounts.trimer + multimerClassCounts.highOrder;
    }, [authSummary, multimerClassCounts]);

    const dimerSplitFraction = useMemo(() => {
        const raw = authSummary?.dimer_split_fraction;
        if (typeof raw !== 'number' || !Number.isFinite(raw)) return null;
        return Math.min(1, Math.max(0, raw));
    }, [authSummary?.dimer_split_fraction]);

    const alignmentSummaryLookup = useMemo(() => summaryTableLookup(multimerReport?.dimerSummary), [multimerReport?.dimerSummary]);
    const readAlignmentMetric = useCallback((keys: string[]): number | null => {
        for (const key of keys) {
            const raw = alignmentSummaryLookup.get(key.toLowerCase());
            if (raw == null) continue;
            const parsed = Number.parseFloat(raw);
            if (Number.isFinite(parsed)) return parsed;
        }
        return null;
    }, [alignmentSummaryLookup]);
    const alignedReadCount = useMemo(() => {
        const preferred = readAlignmentMetric(['aligned_reads', 'aligned_dimer_reads', 'mapped_reads']);
        if (preferred != null) return Math.max(0, Math.round(preferred));
        const fallback = readMultimerMetric(['aligned_reads']);
        return fallback > 0 ? Math.max(0, Math.round(fallback)) : null;
    }, [readAlignmentMetric, readMultimerMetric]);
    const consensusStatus = alignmentSummaryLookup.get('consensus_status') || null;
    const consensusPreview = multimerReport?.dominantDimerConsensusPreview
        || multimerReport?.dimerConsensusPreview
        || null;
    const topMultimerCandidates = useMemo(
        () => (multimerReport?.candidates || []).slice(0, 40),
        [multimerReport?.candidates],
    );
    const hasFastqQcDetails = useMemo(() => Boolean(
        (authSummary && authSummary.source_mode !== 'unavailable' && (authSummary.bins.length > 0 || authSummary.total_reads > 0))
        || (multimerReport?.readLengths?.length || 0) > 0
        || (multimerReport?.candidates?.length || 0) > 0
        || totalClassifiedReads > 0
        || multimerReport?.summary
        || multimerReport?.dimerSummary
        || consensusPreview,
    ), [authSummary, multimerReport?.readLengths, multimerReport?.candidates, totalClassifiedReads, multimerReport?.summary, multimerReport?.dimerSummary, consensusPreview]);

    const multimerClassLegendItems = useMemo(() => ([
        { label: 'Sub-monomer / fragment', value: multimerClassCounts.subMonomer, color: themeColors.textSecondary },
        { label: 'Monomer band', value: multimerClassCounts.monomer, color: themeColors.success },
        { label: 'Dimer band', value: multimerClassCounts.dimer, color: themeColors.warning },
        { label: 'Multimer / higher-order', value: multimerClassCounts.trimer + multimerClassCounts.highOrder, color: themeColors.error },
        { label: 'Unclassified', value: multimerClassCounts.unclassified, color: themeColors.link },
    ]).filter((row) => Number.isFinite(row.value) && row.value > 0), [
        multimerClassCounts,
        themeColors.textSecondary, themeColors.success, themeColors.warning, themeColors.error, themeColors.link,
    ]);

    const multimerHistogramCutoffs = useMemo(() => {
        const readMetric = (keys: string[]): number | null => {
            for (const key of keys) {
                const value = multimerMetrics[key];
                if (Number.isFinite(value)) return Number(value);
            }
            return null;
        };
        const expected = Number.isFinite(expectedPlasmidSize) && expectedPlasmidSize > 0 ? expectedPlasmidSize : null;
        const subMonomerCutoff = readMetric(['monomer_min_bp', 'sub_monomer_cutoff']) ?? (expected ? expected * 0.75 : null);
        const dimerCutoff = readMetric(['dimer_cutoff']) ?? (expected ? expected * 1.5 : null);
        const trimerCutoff = readMetric(['trimer_cutoff', 'multimer_cutoff']) ?? (expected ? expected * 2.5 : null);
        const tetramerCutoff = readMetric(['tetramer_cutoff']) ?? (expected ? expected * 3.5 : null);
        return { subMonomerCutoff, dimerCutoff, trimerCutoff, tetramerCutoff };
    }, [multimerMetrics, expectedPlasmidSize]);

    const multimerHistogramPlotData = useMemo<Data[]>(() => {
        if (authSummary && authSummary.source_mode !== 'unavailable' && authSummary.bins.length > 0) {
            const centers = authSummary.bins.map((bin) => (bin.start_bp + bin.end_bp) / 2);
            const widths = authSummary.bins.map((bin) => Math.max(1, bin.end_bp - bin.start_bp));
            const counts = authSummary.bins.map((bin) => bin.count);
            const colors = authSummary.bins.map((bin) => categoryColor(bin.category));
            const labels = authSummary.bins.map((bin) => [CATEGORY_META[bin.category].label, `${bin.start_bp}-${bin.end_bp} bp`]);
            return [{
                type: 'bar',
                x: centers,
                y: counts,
                width: widths,
                marker: {
                    color: colors,
                    line: { color: themeColors.textPrimary, width: 0.6 },
                },
                customdata: labels,
                hovertemplate: 'Range: %{customdata[1]}<br>Reads: %{y}<br>Band: %{customdata[0]}<extra></extra>',
            }];
        }
        const lengths = multimerReport?.readLengths || [];
        if (lengths.length === 0) return [];
        const minLen = Math.min(...lengths);
        const maxLen = Math.max(...lengths);
        const span = Math.max(1, maxLen - minLen);
        const binCount = Math.min(80, Math.max(20, Math.round(Math.sqrt(lengths.length))));
        const binWidth = Math.max(1, Math.ceil(span / binCount));
        const counts = new Array(binCount).fill(0);
        for (const len of lengths) {
            const idx = Math.max(0, Math.min(binCount - 1, Math.floor((len - minLen) / binWidth)));
            counts[idx] += 1;
        }
        const centers = counts.map((_, idx) => minLen + (idx * binWidth) + (binWidth / 2));
        const categories = centers.map((center) => classifyReadLengthFallback(center, multimerHistogramCutoffs));
        return [{
            type: 'bar',
            x: centers,
            y: counts,
            marker: {
                color: categories.map((cat) => categoryColor(cat)),
                line: { color: themeColors.textPrimary, width: 0.6 },
            },
            customdata: categories.map((cat) => [CATEGORY_META[cat].label]),
            hovertemplate: 'Length bin center: %{x:.0f} bp<br>Reads: %{y}<br>Band: %{customdata[0]}<extra></extra>',
        }];
    }, [authSummary, categoryColor, multimerReport?.readLengths, multimerHistogramCutoffs, themeColors.textPrimary]);

    const multimerHistogramLayout = useMemo<Partial<Layout>>(() => {
        const shapes: NonNullable<Layout['shapes']> = [];
        const { subMonomerCutoff, dimerCutoff, trimerCutoff, tetramerCutoff } = multimerHistogramCutoffs;
        const addCutoff = (x: number | null, color: string, dash: 'dot' | 'dash' | 'solid', label: string) => {
            if (!Number.isFinite(x as number)) return;
            shapes.push({
                type: 'line',
                x0: x as number,
                x1: x as number,
                y0: 0,
                y1: 1,
                yref: 'paper',
                line: { color, width: 1.2, dash },
                name: label,
            });
        };
        addCutoff(subMonomerCutoff, themeColors.textSecondary, 'dot', 'monomer min');
        addCutoff(dimerCutoff, themeColors.warning, 'dot', 'dimer cutoff');
        addCutoff(trimerCutoff, themeColors.error, 'dash', 'trimer cutoff');
        addCutoff(tetramerCutoff, themeColors.accentPrimary, 'solid', 'tetramer cutoff');
        return {
            ...basePlotlyLayout,
            margin: { l: 44, r: 12, t: 20, b: 48 },
            showlegend: false,
            shapes,
            xaxis: {
                title: { text: 'Read Length (bp)', font: { color: themeColors.textSecondary } },
                tickfont: { color: themeColors.textSecondary },
                gridcolor: `${themeColors.borderPrimary}55`,
            },
            yaxis: {
                title: { text: 'Read Count', font: { color: themeColors.textSecondary } },
                tickfont: { color: themeColors.textSecondary },
                gridcolor: `${themeColors.borderPrimary}66`,
                rangemode: 'tozero',
            },
        };
    }, [basePlotlyLayout, multimerHistogramCutoffs, themeColors]);
    const multimerPlotConfig = useMemo(() => ({ responsive: true, displaylogo: false, scrollZoom: true }), []);

    useEffect(() => {
        let cancelled = false;
        const loadMultimerReport = async () => {
            if (!selectedJob) {
                setMultimerLoading(false);
                setMultimerError('Select a run to inspect multimer QC outputs.');
                setMultimerReport(null);
                return;
            }
            const hasAuthoritative = Boolean(authoritativeSummary && authoritativeSummary.source_mode !== 'unavailable');
            if (hasAuthoritative && authoritativeSummary) {
                setMultimerLoading(false);
                setMultimerError(null);
                setMultimerReport({
                    authoritativeSummary,
                    summary: null,
                    metrics: {},
                    readLengths: [],
                    candidates: [],
                    dimerSummary: null,
                    dimerConsensusPreview: null,
                    dominantDimerConsensusPreview: null,
                    referenceName: null,
                    referenceLength: authoritativeSummary.reference_length_bp,
                    referenceSequence: null,
                });
                return;
            }
            if (isCanonicalFastqQcRun) {
                setMultimerLoading(false);
                setMultimerError(null);
                setMultimerReport(null);
                return;
            }
            if (!shouldShowMultimerInspector) {
                setMultimerLoading(false);
                setMultimerError('FASTQ input is required for multimer QC.');
                setMultimerReport(null);
                return;
            }
            const hasAnyMultimerOutput = Boolean(
                multimerArtifacts.summaryUrl || multimerArtifacts.lengthsUrl || multimerArtifacts.candidatesUrl
                || multimerArtifacts.dimerSummaryUrl || multimerArtifacts.dimerConsensusUrl || multimerArtifacts.dominantDimerConsensusUrl,
            );
            if (!hasAnyMultimerOutput) {
                setMultimerLoading(false);
                setMultimerError(multimerArtifacts.missingReason);
                setMultimerReport(null);
                return;
            }
            setMultimerLoading(true);
            setMultimerError(null);
            try {
                let summary: SummaryTable | null = null;
                let metrics: Record<string, number> = {};
                let readLengths: number[] = [];
                let candidates: MultimerCandidateRow[] = [];
                let dimerSummary: SummaryTable | null = null;
                let dimerConsensusPreview: string | null = null;
                let dominantDimerConsensusPreview: string | null = null;
                let referenceName: string | null = null;
                let referenceLength: number | null = null;
                let referenceSequence: string | null = null;
                const warnings: string[] = [];
                if (multimerArtifacts.summaryUrl) {
                    try {
                        const summaryText = await fetchTextRange(multimerArtifacts.summaryUrl, MULTIMER_SUMMARY_MAX_BYTES);
                        summary = parseSummaryTable(summaryText);
                        metrics = parseNumericMetricsFromSummaryTable(summary);
                    } catch (err) {
                        warnings.push(`Summary unavailable (${err instanceof Error ? err.message : String(err)})`);
                    }
                }
                if (multimerArtifacts.lengthsUrl) {
                    try {
                        const lengthsText = await fetchTextRange(multimerArtifacts.lengthsUrl, MULTIMER_LENGTHS_MAX_BYTES);
                        readLengths = parseReadLengths(lengthsText);
                    } catch (err) {
                        warnings.push(`Read-length table unavailable (${err instanceof Error ? err.message : String(err)})`);
                    }
                }
                if (multimerArtifacts.candidatesUrl) {
                    try {
                        const candidatesText = await fetchTextRange(multimerArtifacts.candidatesUrl, MULTIMER_CANDIDATES_MAX_BYTES);
                        candidates = parseMultimerCandidates(candidatesText, 500);
                    } catch (err) {
                        warnings.push(`Candidate table unavailable (${err instanceof Error ? err.message : String(err)})`);
                    }
                }
                if (multimerArtifacts.dimerSummaryUrl) {
                    try {
                        const dimerSummaryText = await fetchTextRange(multimerArtifacts.dimerSummaryUrl, MULTIMER_SUMMARY_MAX_BYTES);
                        dimerSummary = parseSummaryTable(dimerSummaryText);
                    } catch (err) {
                        if (!isFetchNotFoundError(err)) warnings.push(`Dimer summary unavailable (${err instanceof Error ? err.message : String(err)})`);
                    }
                }
                if (multimerArtifacts.dimerConsensusUrl) {
                    try {
                        const consensusText = await fetchTextRange(multimerArtifacts.dimerConsensusUrl, DIMER_CONSENSUS_MAX_BYTES);
                        const trimmed = consensusText.trim();
                        if (trimmed.length > 0) {
                            dimerConsensusPreview = trimmed.length > DIMER_CONSENSUS_PREVIEW_CHARS
                                ? `${trimmed.slice(0, DIMER_CONSENSUS_PREVIEW_CHARS)}\n... (truncated preview)`
                                : trimmed;
                        }
                    } catch (err) {
                        if (!isFetchNotFoundError(err)) warnings.push(`Dimer consensus unavailable (${err instanceof Error ? err.message : String(err)})`);
                    }
                }
                if (multimerArtifacts.dominantDimerConsensusUrl) {
                    try {
                        const dominantConsensusText = await fetchTextRange(multimerArtifacts.dominantDimerConsensusUrl, DIMER_CONSENSUS_MAX_BYTES);
                        const trimmed = dominantConsensusText.trim();
                        if (trimmed.length > 0) {
                            dominantDimerConsensusPreview = trimmed.length > DIMER_CONSENSUS_PREVIEW_CHARS
                                ? `${trimmed.slice(0, DIMER_CONSENSUS_PREVIEW_CHARS)}\n... (truncated preview)`
                                : trimmed;
                        }
                    } catch (err) {
                        if (!isFetchNotFoundError(err)) warnings.push(`Dominant dimer consensus unavailable (${err instanceof Error ? err.message : String(err)})`);
                    }
                }
                if (selectedReferenceFastaUrl) {
                    try {
                        const fastaText = await fetchTextRange(selectedReferenceFastaUrl, REFERENCE_FASTA_MAX_BYTES);
                        const fastaRecords = parseFastaRecords(fastaText);
                        if (fastaRecords.length > 0) {
                            referenceName = fastaRecords[0].id;
                            referenceSequence = fastaRecords[0].sequence;
                            referenceLength = fastaRecords[0].sequence.length;
                        }
                    } catch (err) {
                        if (!isFetchNotFoundError(err)) warnings.push(`Reference context unavailable (${err instanceof Error ? err.message : String(err)})`);
                    }
                }
                if (cancelled) return;
                setMultimerReport({
                    authoritativeSummary: null,
                    summary, metrics, readLengths, candidates, dimerSummary,
                    dimerConsensusPreview, dominantDimerConsensusPreview,
                    referenceName, referenceLength, referenceSequence,
                });
                setMultimerError(warnings.length > 0 ? warnings.join(' • ') : null);
            } finally {
                if (!cancelled) setMultimerLoading(false);
            }
        };
        void loadMultimerReport();
        return () => { cancelled = true; };
    }, [
        selectedJob?.id, isCanonicalFastqQcRun, shouldShowMultimerInspector, authoritativeSummary,
        multimerArtifacts.summaryUrl, multimerArtifacts.lengthsUrl, multimerArtifacts.candidatesUrl,
        multimerArtifacts.dimerSummaryUrl, multimerArtifacts.dimerConsensusUrl, multimerArtifacts.dominantDimerConsensusUrl,
        selectedReferenceFastaUrl, multimerArtifacts.missingReason, selectedJob,
    ]);

    return {
        multimerLoading, multimerError, multimerReport, authSummary,
        expectedPlasmidSize, multimerClassCounts, totalClassifiedReads, dimerSplitFraction, alignedReadCount,
        consensusStatus, consensusPreview, topMultimerCandidates, hasFastqQcDetails,
        multimerClassLegendItems, multimerHistogramPlotData, multimerHistogramLayout, multimerPlotConfig,
        multimerSummaryDownloadHref, multimerLengthsDownloadHref, multimerCandidatesDownloadHref,
        fastqAlignmentSummaryDownloadHref, fastqConsensusDownloadHref, fastqQcLogDownloadHref,
    };
}
