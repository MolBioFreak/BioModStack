import { useCallback, useEffect, useMemo, useState } from 'react';
import type { Data, Layout, PlotMouseEvent } from 'plotly.js';

import type { Job } from '../../../lib/api';
import type { OntMethylationCodeSummary, OntMethylationSummary } from '../../../lib/ontFastqQcResult';
import { useThemeColors, useThemePlotlyLayout } from '../../../components/useThemeColors';
import {
    aggregateMethylationSeries,
    buildDamDcmCalls,
    buildSequenceRows,
    clampNumber,
    formatSequenceContext,
    modificationCodeLabel,
    normalizeModCode,
    parseModkitBedRecords,
    type ParsedBedRecord,
} from './methylationParser';
import { fetchTextRange, parseBedTopLoci, parseSummaryTable } from './reportParsers';
import {
    DEFAULT_MOTIF_MIN_COVERAGE,
    METHYLATION_BED_MAX_BYTES,
    METHYLATION_STRAND_FILTERS,
    METHYLATION_SUMMARY_MAX_BYTES,
    MOTIF_CONCORDANCE_DELTA_PERCENT,
    REFERENCE_FASTA_MAX_BYTES,
    REFERENCE_SEQUENCE_LINE_WIDTH,
    type MethylationArtifacts,
    type MethylationLocus,
    type MethylationReportData,
    type MethylationSeries,
    type MotifSiteCall,
    type SelectedMotifPoint,
    type SequenceBaseHighlight,
    type SummaryTable,
} from './types';

interface UseMethylationAnalysisParams {
    selectedJob: Job | null;
    shouldShowMethylationInspector: boolean;
    methylationArtifacts: MethylationArtifacts;
    activeIgvFastaUrl: string | null;
    toDownloadHref: (path: string, jobId?: string) => string | null;
    authoritativeSummary?: OntMethylationSummary | null;
}

function summarizeCodesFromRecords(records: ParsedBedRecord[]): OntMethylationCodeSummary[] {
    const byCode = new Map<string, { cov: number; modCalls: number; pctWeighted: number; pctWeight: number; plus: number; minus: number }>();
    for (const rec of records) {
        const code = rec.code || 'unknown';
        let acc = byCode.get(code);
        if (!acc) {
            acc = { cov: 0, modCalls: 0, pctWeighted: 0, pctWeight: 0, plus: 0, minus: 0 };
            byCode.set(code, acc);
        }
        const cov = rec.coverage && rec.coverage > 0 ? rec.coverage : 0;
        acc.cov += cov;
        if (rec.percentModified != null) {
            const weight = cov > 0 ? cov : 1;
            acc.pctWeighted += rec.percentModified * weight;
            acc.pctWeight += weight;
            acc.modCalls += Math.round((rec.percentModified / 100) * cov);
        }
        if (rec.strand === '+') acc.plus += 1;
        if (rec.strand === '-') acc.minus += 1;
    }
    const baseMap: Record<string, string> = { a: 'A', m: 'C', h: 'C', f: 'C', c: 'C', '21839': 'C', '17596': 'A', '17802': 'U', '19227': 'U', '19228': 'C', '19229': 'G', '69426': 'A' };
    return Array.from(byCode.entries()).map(([code, acc]) => ({
        code,
        label: modificationCodeLabel(code),
        canonical_base: baseMap[code] || '?',
        total_valid_cov: Math.round(acc.cov),
        modified_calls: acc.modCalls,
        mean_percent_modified: acc.pctWeight > 0 ? acc.pctWeighted / acc.pctWeight : 0,
        strands: {
            ...(acc.plus > 0 ? { plus: acc.plus } : {}),
            ...(acc.minus > 0 ? { minus: acc.minus } : {}),
        },
    })).sort((a, b) => a.label.localeCompare(b.label));
}

export function useMethylationAnalysis({
    selectedJob,
    shouldShowMethylationInspector,
    methylationArtifacts,
    activeIgvFastaUrl,
    toDownloadHref,
    authoritativeSummary,
}: UseMethylationAnalysisParams) {
    const themeColors = useThemeColors();
    const basePlotlyLayout = useThemePlotlyLayout();
    const [methylationLoading, setMethylationLoading] = useState(false);
    const [methylationError, setMethylationError] = useState<string | null>(null);
    const [methylationReport, setMethylationReport] = useState<MethylationReportData | null>(null);
    const [fallbackCodeSummaries, setFallbackCodeSummaries] = useState<OntMethylationCodeSummary[]>([]);
    const [showRawTopLoci, setShowRawTopLoci] = useState(false);
    const [selectedMotifPoint, setSelectedMotifPoint] = useState<SelectedMotifPoint | null>(null);
    const [strandFilter, setStrandFilter] = useState<(typeof METHYLATION_STRAND_FILTERS)[number]>('both');
    const [motifMinCoverage, setMotifMinCoverage] = useState<number>(DEFAULT_MOTIF_MIN_COVERAGE);
    const [requireStrandConcordance, setRequireStrandConcordance] = useState(true);

    useEffect(() => {
        setShowRawTopLoci(false);
    }, [selectedJob?.id]);

    useEffect(() => {
        setSelectedMotifPoint(null);
    }, [selectedJob?.id, strandFilter, motifMinCoverage, requireStrandConcordance]);

    const methylationSummaryDownloadHref = methylationArtifacts.summaryPath
        ? toDownloadHref(methylationArtifacts.summaryPath, selectedJob?.id || undefined)
        : null;
    const methylationBedDownloadHref = methylationArtifacts.bedPath
        ? toDownloadHref(methylationArtifacts.bedPath, selectedJob?.id || undefined)
        : null;

    const modificationCodes = useMemo<OntMethylationCodeSummary[]>(() => {
        const auth = methylationReport?.authoritativeSummary;
        if (auth && auth.source_mode !== 'unavailable' && auth.codes.length > 0) {
            return auth.codes;
        }
        return fallbackCodeSummaries;
    }, [fallbackCodeSummaries, methylationReport?.authoritativeSummary]);

    const motifAllSites = useMemo(() => {
        const all = [
            ...(methylationReport?.damSites || []),
            ...(methylationReport?.dcmSites || []),
        ];
        return all.sort((a, b) => {
            if (a.motif !== b.motif) return a.motif.localeCompare(b.motif);
            if (a.position !== b.position) return a.position - b.position;
            return a.strand.localeCompare(b.strand);
        });
    }, [methylationReport]);

    const motifSitesPassingCoverage = useMemo(
        () => motifAllSites.filter(
            (site) => site.percentModified != null
                && (motifMinCoverage <= 0 || (site.coverage != null && site.coverage >= motifMinCoverage)),
        ),
        [motifAllSites, motifMinCoverage],
    );

    const concordantPairKeys = useMemo(() => {
        if (!requireStrandConcordance) return null;
        const pairMap = new Map<string, { plus: number | null; minus: number | null }>();
        for (const site of motifSitesPassingCoverage) {
            if (!pairMap.has(site.pairKey)) {
                pairMap.set(site.pairKey, { plus: null, minus: null });
            }
            const row = pairMap.get(site.pairKey)!;
            if (site.strand === '+') row.plus = site.percentModified;
            if (site.strand === '-') row.minus = site.percentModified;
        }
        const allowed = new Set<string>();
        for (const [pairKey, row] of pairMap.entries()) {
            if (row.plus == null || row.minus == null) continue;
            if (Math.abs(row.plus - row.minus) <= MOTIF_CONCORDANCE_DELTA_PERCENT) {
                allowed.add(pairKey);
            }
        }
        return allowed;
    }, [motifSitesPassingCoverage, requireStrandConcordance]);

    const passesConcordance = useCallback(
        (site: MotifSiteCall) => !requireStrandConcordance || Boolean(concordantPairKeys?.has(site.pairKey)),
        [requireStrandConcordance, concordantPairKeys],
    );

    const filteredDamSites = useMemo(
        () => (methylationReport?.damSites || [])
            .filter((site) => site.percentModified != null)
            .filter((site) => motifMinCoverage <= 0 || (site.coverage != null && site.coverage >= motifMinCoverage))
            .filter(passesConcordance)
            .filter((site) => strandFilter === 'both' || site.strand === strandFilter)
            .sort((a, b) => a.position - b.position),
        [methylationReport, strandFilter, motifMinCoverage, passesConcordance],
    );
    const filteredDamAllSites = useMemo(
        () => (methylationReport?.damSites || [])
            .filter(passesConcordance)
            .filter((site) => strandFilter === 'both' || site.strand === strandFilter),
        [methylationReport, strandFilter, passesConcordance],
    );
    const filteredDcmSites = useMemo(
        () => (methylationReport?.dcmSites || [])
            .filter((site) => site.percentModified != null)
            .filter((site) => motifMinCoverage <= 0 || (site.coverage != null && site.coverage >= motifMinCoverage))
            .filter(passesConcordance)
            .filter((site) => strandFilter === 'both' || site.strand === strandFilter)
            .sort((a, b) => a.position - b.position),
        [methylationReport, strandFilter, motifMinCoverage, passesConcordance],
    );
    const filteredDcmAllSites = useMemo(
        () => (methylationReport?.dcmSites || [])
            .filter(passesConcordance)
            .filter((site) => strandFilter === 'both' || site.strand === strandFilter),
        [methylationReport, strandFilter, passesConcordance],
    );

    const methylationPlotData = useMemo<Data[]>(() => {
        const traces: Data[] = [];
        const referenceSequence = methylationReport?.referenceSequence || null;
        const barColors = {
            damPlus: themeColors.accentPrimary,
            damMinus: themeColors.link,
            dcmPlus: themeColors.success,
            dcmMinus: themeColors.error,
        };
        const sequenceSnippetForPosition = (position: number): string => {
            if (!referenceSequence || position <= 0) return 'n/a';
            const snippet = formatSequenceContext(referenceSequence, position, 12);
            return `${snippet.start}-${snippet.end} ${snippet.text}`;
        };

        const addBarTrace = (label: string, sites: MotifSiteCall[], color: string, motif: 'Dam' | 'Dcm', strand: '+' | '-') => {
            if (sites.length === 0) return;
            traces.push({
                type: 'bar',
                name: `${label} ${strand}`,
                x: sites.map((site) => site.position),
                y: sites.map((site) => site.percentModified),
                marker: {
                    color,
                    line: { color: themeColors.textPrimary, width: 1 },
                    pattern: strand === '-'
                        ? { shape: '/', fgcolor: themeColors.textPrimary, solidity: 0.2 }
                        : undefined,
                },
                opacity: 1,
                customdata: sites.map((site) => [
                    site.strand,
                    site.context,
                    site.coverage ?? 0,
                    site.chrom,
                    motif,
                    sequenceSnippetForPosition(site.position),
                    site.pairKey,
                ]),
                hovertemplate: [
                    `<b>${label}</b>`,
                    'Position: %{x}',
                    'Strand: %{customdata[0]}',
                    'Context: %{customdata[1]}',
                    'Observed: %{y:.2f}%',
                    'Coverage: %{customdata[2]:.0f}',
                    'Sequence: %{customdata[5]}',
                    '<extra></extra>',
                ].join('<br>'),
            });
        };

        addBarTrace('Dam (GATC)', filteredDamSites.filter((site) => site.strand === '+'), barColors.damPlus, 'Dam', '+');
        addBarTrace('Dam (GATC)', filteredDamSites.filter((site) => site.strand === '-'), barColors.damMinus, 'Dam', '-');
        addBarTrace('Dcm (CCWGG)', filteredDcmSites.filter((site) => site.strand === '+'), barColors.dcmPlus, 'Dcm', '+');
        addBarTrace('Dcm (CCWGG)', filteredDcmSites.filter((site) => site.strand === '-'), barColors.dcmMinus, 'Dcm', '-');

        return traces;
    }, [
        filteredDamSites,
        filteredDcmSites,
        methylationReport?.referenceSequence,
        themeColors.accentPrimary,
        themeColors.link,
        themeColors.success,
        themeColors.error,
        themeColors.textPrimary,
    ]);

    const allCodesPlotData = useMemo<Data[]>(() => {
        const series = methylationReport?.series || [];
        if (series.length === 0) return [];
        const palette = [themeColors.accentPrimary, themeColors.success, themeColors.warning, themeColors.link, themeColors.error];
        return series.map((entry, idx) => ({
            type: 'scatter' as const,
            mode: 'markers' as const,
            name: `${entry.label} (${entry.code})`,
            x: entry.points.map((pt) => pt.position),
            y: entry.points.map((pt) => pt.percentModified ?? 0),
            marker: { color: palette[idx % palette.length], size: 6 },
            hovertemplate: `<b>${entry.label} (${entry.code})</b><br>Position: %{x}<br>Modified: %{y:.2f}%<extra></extra>`,
        }));
    }, [methylationReport?.series, themeColors.accentPrimary, themeColors.error, themeColors.link, themeColors.success, themeColors.warning]);

    const methylationPlotLayout = useMemo<Partial<Layout>>(() => ({
        ...basePlotlyLayout,
        margin: { l: 44, r: 16, t: 26, b: 48 },
        barmode: 'group',
        bargap: 0.22,
        showlegend: true,
        legend: {
            orientation: 'h',
            x: 0,
            xanchor: 'left',
            y: 1.02,
            yanchor: 'bottom',
            font: { color: themeColors.textSecondary, size: 11 },
        },
        xaxis: {
            title: { text: 'Reference Position (bp)', font: { color: themeColors.textSecondary } },
            tickfont: { color: themeColors.textSecondary },
            gridcolor: `${themeColors.borderPrimary}66`,
            zeroline: false,
            showline: true,
            linecolor: themeColors.borderPrimary,
            ticks: 'outside',
            tickcolor: themeColors.borderPrimary,
        },
        yaxis: {
            title: { text: 'Percent Modified', font: { color: themeColors.textSecondary } },
            tickfont: { color: themeColors.textSecondary },
            range: [0, 100],
            gridcolor: `${themeColors.borderPrimary}66`,
            zeroline: false,
            showline: true,
            linecolor: themeColors.borderPrimary,
            ticksuffix: '%',
        },
        hovermode: 'closest',
        hoverlabel: {
            bgcolor: themeColors.bgSecondary,
            bordercolor: themeColors.borderPrimary,
            font: { color: themeColors.textPrimary, size: 11 },
        },
    }), [basePlotlyLayout, themeColors]);
    const methylationPlotConfig = useMemo(
        () => ({ responsive: true, displaylogo: false, scrollZoom: true }),
        [],
    );

    const filteredMotifAllSites = useMemo(
        () => [...filteredDamAllSites, ...filteredDcmAllSites].sort((a, b) => a.position - b.position),
        [filteredDamAllSites, filteredDcmAllSites],
    );
    const filteredMotifCalledSites = useMemo(
        () => [...filteredDamSites, ...filteredDcmSites].sort((a, b) => a.position - b.position),
        [filteredDamSites, filteredDcmSites],
    );
    const filteredMotifHighSites = useMemo(
        () => filteredMotifCalledSites.filter((site) => (site.percentModified ?? 0) > 5),
        [filteredMotifCalledSites],
    );
    const referenceSequenceRows = useMemo(
        () => buildSequenceRows(methylationReport?.referenceSequence || '', REFERENCE_SEQUENCE_LINE_WIDTH),
        [methylationReport?.referenceSequence],
    );
    const referenceSiteHighlightsByPosition = useMemo(() => {
        const highlights = new Map<number, SequenceBaseHighlight>();
        const addSite = (site: MotifSiteCall, color: string) => {
            if (site.percentModified == null) return;
            const percentModified = clampNumber(site.percentModified, 0, 100);
            const candidate: SequenceBaseHighlight = { motif: site.motif, strand: site.strand, percentModified, color };
            const existing = highlights.get(site.position);
            if (!existing || percentModified > existing.percentModified) {
                highlights.set(site.position, candidate);
            }
        };
        for (const site of filteredDamSites) addSite(site, site.strand === '+' ? themeColors.accentPrimary : themeColors.link);
        for (const site of filteredDcmSites) addSite(site, site.strand === '+' ? themeColors.success : themeColors.error);
        return highlights;
    }, [filteredDamSites, filteredDcmSites, themeColors.accentPrimary, themeColors.link, themeColors.success, themeColors.error]);

    const selectedSequencePosition = selectedMotifPoint?.position ?? null;
    const handleMethylationPointClick = useCallback((event: Readonly<PlotMouseEvent>) => {
        const first = event.points?.[0];
        if (!first || !methylationReport) return;
        const xRaw = typeof first.x === 'number' ? first.x : Number(first.x);
        const yRaw = typeof first.y === 'number' ? first.y : Number(first.y);
        if (!Number.isFinite(xRaw) || !Number.isFinite(yRaw)) return;
        const custom = Array.isArray(first.customdata) ? first.customdata : [];
        const strand = custom[0] === '-' ? '-' : '+';
        const context = typeof custom[1] === 'string' ? custom[1] : '';
        const coverageVal = Number(custom[2]);
        const coverage = Number.isFinite(coverageVal) ? coverageVal : null;
        const chrom = typeof custom[3] === 'string' ? custom[3] : (methylationReport.referenceName || 'reference');
        const motif: 'Dam' | 'Dcm' = custom[4] === 'Dcm' ? 'Dcm' : 'Dam';
        const position = Math.round(xRaw);
        const percentModified = yRaw;
        const pairKey = typeof custom[6] === 'string' ? custom[6] : `${chrom}:${motif}:${position}`;
        let sequenceContext: string | null = null;
        let contextStart: number | null = null;
        let contextEnd: number | null = null;
        if (methylationReport.referenceSequence && position > 0) {
            const snippet = formatSequenceContext(methylationReport.referenceSequence, position, 12);
            sequenceContext = snippet.text;
            contextStart = snippet.start;
            contextEnd = snippet.end;
        }
        setSelectedMotifPoint({ motif, chrom, position, strand, context, percentModified, coverage, pairKey, sequenceContext, contextStart, contextEnd });
    }, [methylationReport]);

    useEffect(() => {
        let cancelled = false;
        const loadMethylationReport = async () => {
            if (!selectedJob) {
                setMethylationLoading(false);
                setMethylationError('Select a run to inspect methylation outputs.');
                setMethylationReport(null);
                setFallbackCodeSummaries([]);
                return;
            }
            const hasAuthoritative = Boolean(authoritativeSummary && authoritativeSummary.source_mode !== 'unavailable');
            if (!shouldShowMethylationInspector && !hasAuthoritative) {
                setMethylationLoading(false);
                setMethylationError('Methylation report is not applicable for FASTQ-only multimer QC runs.');
                setMethylationReport(null);
                setFallbackCodeSummaries([]);
                return;
            }
            if (!hasAuthoritative && !methylationArtifacts.summaryUrl && !methylationArtifacts.bedUrl) {
                setMethylationLoading(false);
                setMethylationError(methylationArtifacts.missingReason);
                setMethylationReport(null);
                setFallbackCodeSummaries([]);
                return;
            }
            setMethylationLoading(true);
            setMethylationError(null);
            try {
                let summary: SummaryTable | null = null;
                let topLoci: MethylationLocus[] = [];
                let series: MethylationSeries[] = [];
                let damSites: MotifSiteCall[] = [];
                let dcmSites: MotifSiteCall[] = [];
                let referenceName: string | null = null;
                let referenceLength: number | null = null;
                let referenceSequence: string | null = null;
                const warnings: string[] = [];
                let bedRecords: ParsedBedRecord[] = [];
                const inferredTopology: 'circular' | 'linear' = hasAuthoritative
                    ? (authoritativeSummary!.reference_topology === 'linear' ? 'linear' : 'circular')
                    : ((selectedJob.params as Record<string, unknown> | undefined)?.reference_topology === 'linear' ? 'linear' : 'circular');

                if (hasAuthoritative && authoritativeSummary) {
                    // Contract A authoritative backend summary: no 8MB client-side BED re-parsing required.
                    bedRecords = authoritativeSummary.positions.map((pos) => ({
                        chrom: pos.contig,
                        position: pos.pos_1based,
                        code: normalizeModCode(pos.code),
                        strand: pos.strand,
                        percentModified: pos.percent_modified,
                        coverage: pos.valid_cov,
                        context: pos.code,
                    }));
                    series = aggregateMethylationSeries(bedRecords);
                    topLoci = [...bedRecords]
                        .sort((a, b) => (b.percentModified ?? -1) - (a.percentModified ?? -1))
                        .slice(0, 24)
                        .map((rec) => ({
                            chrom: rec.chrom,
                            start: rec.position,
                            end: rec.position,
                            code: rec.code,
                            strand: rec.strand,
                            percentModified: rec.percentModified,
                            coverage: rec.coverage,
                        }));
                } else {
                    if (methylationArtifacts.summaryUrl) {
                        try {
                            const summaryText = await fetchTextRange(methylationArtifacts.summaryUrl, METHYLATION_SUMMARY_MAX_BYTES);
                            summary = parseSummaryTable(summaryText);
                        } catch (err) {
                            warnings.push(`Summary unavailable (${err instanceof Error ? err.message : String(err)})`);
                        }
                    }
                    if (methylationArtifacts.bedUrl) {
                        try {
                            const bedText = await fetchTextRange(methylationArtifacts.bedUrl, METHYLATION_BED_MAX_BYTES);
                            topLoci = parseBedTopLoci(bedText, 24);
                            bedRecords = parseModkitBedRecords(bedText);
                            series = aggregateMethylationSeries(bedRecords);
                        } catch (err) {
                            warnings.push(`BED preview unavailable (${err instanceof Error ? err.message : String(err)})`);
                        }
                    }
                }

                if (bedRecords.length > 0 && activeIgvFastaUrl) {
                    try {
                        const fastaText = await fetchTextRange(activeIgvFastaUrl, REFERENCE_FASTA_MAX_BYTES);
                        const motifCalls = buildDamDcmCalls(bedRecords, fastaText, inferredTopology);
                        damSites = motifCalls.damSites;
                        dcmSites = motifCalls.dcmSites;
                        referenceName = motifCalls.referenceName;
                        referenceLength = motifCalls.referenceLength;
                        referenceSequence = motifCalls.referenceSequence;
                    } catch (err) {
                        warnings.push(`Dam/Dcm detection skipped (${err instanceof Error ? err.message : String(err)})`);
                    }
                } else if (bedRecords.length > 0 && !hasAuthoritative) {
                    warnings.push('Dam/Dcm detection skipped (reference FASTA unavailable).');
                }

                if (cancelled) return;
                setFallbackCodeSummaries(hasAuthoritative ? [] : summarizeCodesFromRecords(bedRecords));
                setMethylationReport({
                    authoritativeSummary: hasAuthoritative ? authoritativeSummary : null,
                    summary,
                    topLoci,
                    series,
                    damSites,
                    dcmSites,
                    referenceName,
                    referenceLength,
                    referenceSequence,
                });
                setSelectedMotifPoint(null);
                setMethylationError(warnings.length > 0 ? warnings.join(' • ') : null);
            } finally {
                if (!cancelled) setMethylationLoading(false);
            }
        };
        void loadMethylationReport();
        return () => { cancelled = true; };
    }, [
        selectedJob?.id,
        shouldShowMethylationInspector,
        authoritativeSummary,
        methylationArtifacts.summaryUrl,
        methylationArtifacts.bedUrl,
        methylationArtifacts.missingReason,
        activeIgvFastaUrl,
        selectedJob,
    ]);

    return {
        methylationLoading, methylationError, methylationReport, modificationCodes,
        showRawTopLoci, setShowRawTopLoci, selectedMotifPoint,
        strandFilter, setStrandFilter, motifMinCoverage, setMotifMinCoverage,
        requireStrandConcordance, setRequireStrandConcordance,
        filteredDamSites, filteredDamAllSites, filteredDcmSites, filteredDcmAllSites,
        methylationPlotData, allCodesPlotData, methylationPlotLayout, methylationPlotConfig,
        filteredMotifAllSites, filteredMotifCalledSites, filteredMotifHighSites,
        referenceSequenceRows, referenceSiteHighlightsByPosition, selectedSequencePosition,
        handleMethylationPointClick, methylationSummaryDownloadHref, methylationBedDownloadHref,
    };
}
