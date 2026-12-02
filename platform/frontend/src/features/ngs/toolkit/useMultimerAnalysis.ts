import { useCallback, useEffect, useMemo, useState } from 'react';
import type { Data, Layout } from 'plotly.js';

import type { Job } from '../../../lib/api';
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
}

export function useMultimerAnalysis({
    selectedJob,
    selectedJobParams,
    isCanonicalFastqQcRun,
    shouldShowMultimerInspector,
    multimerArtifacts,
    selectedReferenceFastaUrl,
    toDownloadHref,
}: UseMultimerAnalysisParams) {
    const themeColors = useThemeColors();
    const basePlotlyLayout = useThemePlotlyLayout();
    const [multimerLoading, setMultimerLoading] = useState(false);
    const [multimerError, setMultimerError] = useState<string | null>(null);
    const [multimerReport, setMultimerReport] = useState<MultimerReportData | null>(null);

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

    const multimerMetrics = useMemo(() => multimerReport?.metrics || {}, [multimerReport?.metrics]);
    const expectedPlasmidSize = Number.isFinite(multimerMetrics.expected_plasmid_size)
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
    const multimerClassCounts = useMemo(() => ({
        monomer: Math.max(0, Math.round(readMultimerMetric(['monomer_like_reads', 'monomer_reads']))),
        dimer: Math.max(0, Math.round(readMultimerMetric(['dimer_candidate_reads', 'dimer_reads']))),
        trimer: Math.max(0, Math.round(readMultimerMetric(['trimer_reads']))),
        highOrder: Math.max(0, Math.round(readMultimerMetric(['multimer_candidate_reads', 'tetramer_plus_reads']))),
    }), [readMultimerMetric]);
    const totalClassifiedReads = useMemo(
        () => multimerClassCounts.monomer + multimerClassCounts.dimer + multimerClassCounts.trimer + multimerClassCounts.highOrder,
        [multimerClassCounts],
    );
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
        (multimerReport?.readLengths?.length || 0) > 0
        || (multimerReport?.candidates?.length || 0) > 0
        || totalClassifiedReads > 0
        || multimerReport?.summary
        || multimerReport?.dimerSummary
        || consensusPreview,
    ), [multimerReport?.readLengths, multimerReport?.candidates, totalClassifiedReads, multimerReport?.summary, multimerReport?.dimerSummary, consensusPreview]);

    const multimerClassLegendItems = useMemo(() => ([
        { label: 'Monomer-like', value: multimerClassCounts.monomer, color: themeColors.success },
        { label: 'Dimer candidate', value: multimerClassCounts.dimer, color: themeColors.warning },
        { label: 'Trimer candidate', value: multimerClassCounts.trimer, color: themeColors.error },
        { label: 'Higher-order', value: multimerClassCounts.highOrder, color: themeColors.accentPrimary },
    ]).filter((row) => Number.isFinite(row.value) && row.value > 0), [
        multimerClassCounts.monomer, multimerClassCounts.dimer, multimerClassCounts.trimer, multimerClassCounts.highOrder,
        themeColors.success, themeColors.warning, themeColors.error, themeColors.accentPrimary,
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
        const dimerCutoff = readMetric(['dimer_cutoff']) ?? (expected ? expected * 1.5 : null);
        const trimerCutoff = readMetric(['trimer_cutoff', 'multimer_cutoff']) ?? (expected ? expected * 2.5 : null);
        const tetramerCutoff = readMetric(['tetramer_cutoff']) ?? (expected ? expected * 3.5 : null);
        return { dimerCutoff, trimerCutoff, tetramerCutoff };
    }, [multimerMetrics, expectedPlasmidSize]);

    const multimerHistogramPlotData = useMemo<Data[]>(() => {
        const lengths = multimerReport?.readLengths || [];
        if (lengths.length === 0) return [];
        const { dimerCutoff, trimerCutoff, tetramerCutoff } = multimerHistogramCutoffs;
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
        const classifyLength = (value: number): { label: string; color: string } => {
            if (Number.isFinite(dimerCutoff as number) && value < (dimerCutoff as number)) return { label: 'Monomer-like', color: themeColors.success };
            if (Number.isFinite(trimerCutoff as number) && value < (trimerCutoff as number)) return { label: 'Dimer candidate', color: themeColors.warning };
            if (Number.isFinite(tetramerCutoff as number) && value < (tetramerCutoff as number)) return { label: 'Trimer candidate', color: themeColors.error };
            if (Number.isFinite(tetramerCutoff as number)) return { label: 'Higher-order', color: themeColors.accentPrimary };
            return { label: 'Unclassified', color: themeColors.link };
        };
        const classes = centers.map((center) => classifyLength(center));
        return [{
            type: 'bar',
            x: centers,
            y: counts,
            marker: {
                color: classes.map((entry) => entry.color),
                line: { color: themeColors.textPrimary, width: 0.6 },
            },
            customdata: classes.map((entry) => [entry.label]),
            hovertemplate: 'Length bin center: %{x:.0f} bp<br>Reads: %{y}<br>Class: %{customdata[0]}<extra></extra>',
        }];
    }, [
        multimerReport?.readLengths, multimerHistogramCutoffs,
        themeColors.success, themeColors.warning, themeColors.error, themeColors.accentPrimary, themeColors.link, themeColors.textPrimary,
    ]);

    const multimerHistogramLayout = useMemo<Partial<Layout>>(() => {
        const shapes: NonNullable<Layout['shapes']> = [];
        const { dimerCutoff, trimerCutoff, tetramerCutoff } = multimerHistogramCutoffs;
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
                    summary, metrics, readLengths, candidates, dimerSummary,
                    dimerJunctionRows: [], dimerJunctionClusters: [], dimerBreakpointScreenRows: [], dimerReadJunctions: [],
                    dimerConsensusPreview, dominantDimerConsensusPreview, dominantDimerConsensusMetadata: null,
                    referenceName, referenceLength, referenceSequence,
                });
                setMultimerError(warnings.length > 0 ? warnings.join(' • ') : null);
            } finally {
                if (!cancelled) setMultimerLoading(false);
            }
        };
        void loadMultimerReport();
        return () => { cancelled = true; };
    }, [selectedJob?.id, isCanonicalFastqQcRun, shouldShowMultimerInspector, multimerArtifacts.summaryUrl, multimerArtifacts.lengthsUrl, multimerArtifacts.candidatesUrl, multimerArtifacts.dimerSummaryUrl, multimerArtifacts.dimerConsensusUrl, multimerArtifacts.dominantDimerConsensusUrl, selectedReferenceFastaUrl, multimerArtifacts.missingReason, selectedJob]);

    return {
        multimerLoading, multimerError, multimerReport,
        expectedPlasmidSize, multimerClassCounts, totalClassifiedReads, alignedReadCount,
        consensusStatus, consensusPreview, topMultimerCandidates, hasFastqQcDetails,
        multimerClassLegendItems, multimerHistogramPlotData, multimerHistogramLayout, multimerPlotConfig,
        multimerSummaryDownloadHref, multimerLengthsDownloadHref, multimerCandidatesDownloadHref,
        fastqAlignmentSummaryDownloadHref, fastqConsensusDownloadHref, fastqQcLogDownloadHref,
    };
}
