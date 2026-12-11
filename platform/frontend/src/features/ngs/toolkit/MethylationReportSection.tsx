import type { Job } from '../../../lib/api';
import { InspectablePlot } from '../../../components/InspectablePlot';
import { useThemeColors } from '../../../components/useThemeColors';
import {
    buildHighlightedSequenceSegments,
    percentToHighlightAlpha,
    toAlphaColor,
} from './methylationParser';
import { METHYLATION_STRAND_FILTERS, type MethylationArtifacts } from './types';
import type { useMethylationAnalysis } from './useMethylationAnalysis';

interface MethylationReportSectionProps {
    selectedJob: Job;
    methylation: ReturnType<typeof useMethylationAnalysis>;
    methylationArtifacts: MethylationArtifacts;
}

export function MethylationReportSection({
    selectedJob,
    methylation,
    methylationArtifacts,
}: MethylationReportSectionProps) {
    const themeColors = useThemeColors();
    const {
        methylationLoading, methylationError, methylationReport, modificationCodes,
        showRawTopLoci, setShowRawTopLoci, selectedMotifPoint,
        strandFilter, setStrandFilter, motifMinCoverage, setMotifMinCoverage,
        requireStrandConcordance, setRequireStrandConcordance,
        filteredDamSites, filteredDamAllSites, filteredDcmSites, filteredDcmAllSites,
        methylationPlotData, allCodesPlotData, methylationPlotLayout, methylationPlotConfig,
        filteredMotifAllSites, filteredMotifCalledSites, filteredMotifHighSites,
        referenceSequenceRows, referenceSiteHighlightsByPosition, selectedSequencePosition,
        handleMethylationPointClick, methylationSummaryDownloadHref, methylationBedDownloadHref,
    } = methylation;
    const authoritativeSummary = methylationReport?.authoritativeSummary ?? null;

    return (
        <div className="space-y-2">
            <h4 className="text-xs uppercase tracking-wide text-[var(--text-secondary)]">Methylation Report</h4>
            {methylationLoading ? (
                <p className="text-sm text-[var(--text-secondary)]">Loading modkit outputs...</p>
            ) : methylationReport === null ? (
                <p className="text-sm text-[var(--text-secondary)]">
                    {methylationError || methylationArtifacts.missingReason || 'No methylation outputs available for this run.'}
                </p>
            ) : (
                <div className="space-y-3">
                    <div className="flex flex-wrap items-center gap-2">
                        {methylationSummaryDownloadHref && (
                            <a href={methylationSummaryDownloadHref} className="px-2.5 py-1 text-xs rounded border border-[var(--border-primary)] text-[var(--text-primary)] hover:bg-[var(--bg-tertiary)] transition-colors">
                                Download modkit summary
                            </a>
                        )}
                        {methylationBedDownloadHref && (
                            <a href={methylationBedDownloadHref} className="px-2.5 py-1 text-xs rounded border border-[var(--border-primary)] text-[var(--text-primary)] hover:bg-[var(--bg-tertiary)] transition-colors">
                                Download methylation BED
                            </a>
                        )}
                    </div>
                    {methylationError && <p className="text-xs text-[var(--warning)]">{methylationError}</p>}

                    {modificationCodes.length > 0 && (
                        <div className="bg-[var(--bg-tertiary)] border border-[var(--border-primary)] rounded p-3 space-y-2" data-testid="methylation-codes-summary">
                            <div className="flex items-center justify-between gap-2">
                                <div className="text-xs font-medium text-[var(--text-primary)]">Detected Base Modification Codes</div>
                                {authoritativeSummary && (
                                    <span className="text-[10px] px-2 py-0.5 rounded bg-[var(--bg-secondary)] border border-[var(--border-primary)] text-[var(--text-secondary)]">
                                        Backend summary ({authoritativeSummary.source_mode} · {authoritativeSummary.reference_topology})
                                    </span>
                                )}
                            </div>
                            <div className="overflow-x-auto">
                                <table className="w-full text-xs">
                                    <thead>
                                        <tr className="border-b border-[var(--border-primary)]">
                                            <th className="text-left font-medium text-[var(--text-secondary)] px-2 py-1">Modification</th>
                                            <th className="text-left font-medium text-[var(--text-secondary)] px-2 py-1">Code</th>
                                            <th className="text-left font-medium text-[var(--text-secondary)] px-2 py-1">Base</th>
                                            <th className="text-left font-medium text-[var(--text-secondary)] px-2 py-1">Mean % Mod</th>
                                            <th className="text-left font-medium text-[var(--text-secondary)] px-2 py-1">Modified / Valid</th>
                                            <th className="text-left font-medium text-[var(--text-secondary)] px-2 py-1">Strands (+ / -)</th>
                                        </tr>
                                    </thead>
                                    <tbody>
                                        {modificationCodes.map((entry) => (
                                            <tr key={`mod-code-${entry.code}`} className="border-b border-[var(--border-primary)]/40">
                                                <td className="px-2 py-1 text-[var(--text-primary)] font-medium">{entry.label}</td>
                                                <td className="px-2 py-1 text-[var(--text-primary)] font-mono">{entry.code}</td>
                                                <td className="px-2 py-1 text-[var(--text-primary)] font-mono">{entry.canonical_base}</td>
                                                <td className="px-2 py-1 text-[var(--text-primary)] font-mono">{entry.mean_percent_modified.toFixed(2)}%</td>
                                                <td className="px-2 py-1 text-[var(--text-primary)] font-mono">{entry.modified_calls.toLocaleString()} / {entry.total_valid_cov.toLocaleString()}</td>
                                                <td className="px-2 py-1 text-[var(--text-secondary)] font-mono">
                                                    {entry.strands.plus != null ? `+:${entry.strands.plus}` : '+:—'} / {entry.strands.minus != null ? `-:${entry.strands.minus}` : '-:—'}
                                                </td>
                                            </tr>
                                        ))}
                                    </tbody>
                                </table>
                            </div>
                        </div>
                    )}

                    {authoritativeSummary && authoritativeSummary.motifs.length > 0 && (
                        <div className="grid grid-cols-1 md:grid-cols-2 lg:grid-cols-3 gap-2 text-xs" data-testid="methylation-authoritative-motifs">
                            {authoritativeSummary.motifs.map((motif) => (
                                <div key={`auth-motif-${motif.name}-${motif.motif}-${motif.code}`} className="bg-[var(--bg-tertiary)] border border-[var(--border-primary)] rounded px-3 py-2">
                                    <div className="font-medium text-[var(--text-primary)]">{motif.name} (<span className="font-mono">{motif.motif}</span> · {motif.code})</div>
                                    <div className="text-[var(--text-secondary)] mt-0.5">
                                        {motif.covered_sites}/{motif.site_count} sites covered · mean {motif.mean_percent_modified.toFixed(2)}%
                                        {motif.origin_spanning_sites > 0 ? ` · ${motif.origin_spanning_sites} origin-spanning` : ''}
                                    </div>
                                </div>
                            ))}
                        </div>
                    )}

                    <div className="text-xs text-[var(--text-secondary)]">
                        modkit pileup, per reference position and strand. Percent modified is modified calls over valid calls (modified, other modification and canonical) at that position.
                        {' '}Low-confidence calls are dropped first: {selectedJob.params?.modkit_filter_threshold != null && String(selectedJob.params.modkit_filter_threshold) !== ''
                            ? `pass threshold ${String(selectedJob.params.modkit_filter_threshold)} was set for this run`
                            : 'the pass threshold was estimated by modkit from sampled reads (see pileup.log)'}.
                        {' '}Dam is 6mA at GATC and Dcm is 5mC at the second C of CCWGG; 5hmC is not combined into Dcm.
                    </div>

                    <div className="flex flex-wrap items-center gap-2 text-xs">
                        <span className="text-[var(--text-secondary)]">Strand view:</span>
                        {METHYLATION_STRAND_FILTERS.map((value) => (
                            <button
                                key={`strand-filter-${value}`}
                                type="button"
                                onClick={() => setStrandFilter(value)}
                                className={`px-2 py-1 rounded border transition-colors ${strandFilter === value ? 'text-[var(--text-primary)]' : 'text-[var(--text-secondary)] hover:text-[var(--text-primary)]'}`}
                                style={{ borderColor: 'var(--border-primary)', backgroundColor: strandFilter === value ? 'var(--bg-secondary)' : 'transparent' }}
                            >
                                {value === 'both' ? 'both' : value === '+' ? 'plus (+)' : 'minus (-)'}
                            </button>
                        ))}
                    </div>

                    <div className="flex flex-wrap items-center gap-2 text-xs">
                        <span className="text-[var(--text-secondary)]">Min coverage:</span>
                        {[0, 10, 20, 50].map((value) => (
                            <button
                                key={`coverage-filter-${value}`}
                                type="button"
                                onClick={() => setMotifMinCoverage(value)}
                                className={`px-2 py-1 rounded border transition-colors ${motifMinCoverage === value ? 'text-[var(--text-primary)]' : 'text-[var(--text-secondary)] hover:text-[var(--text-primary)]'}`}
                                style={{ borderColor: 'var(--border-primary)', backgroundColor: motifMinCoverage === value ? 'var(--bg-secondary)' : 'transparent' }}
                            >
                                {value === 0 ? 'all' : `${value}x`}
                            </button>
                        ))}
                    </div>

                    <div className="flex flex-wrap items-center gap-2 text-xs">
                        <span className="text-[var(--text-secondary)]">Strand concordance:</span>
                        <button
                            type="button"
                            onClick={() => setRequireStrandConcordance(true)}
                            className={`px-2 py-1 rounded border transition-colors ${requireStrandConcordance ? 'text-[var(--text-primary)]' : 'text-[var(--text-secondary)] hover:text-[var(--text-primary)]'}`}
                            style={{ borderColor: 'var(--border-primary)', backgroundColor: requireStrandConcordance ? 'var(--bg-secondary)' : 'transparent' }}
                        >
                            required
                        </button>
                        <button
                            type="button"
                            onClick={() => setRequireStrandConcordance(false)}
                            className={`px-2 py-1 rounded border transition-colors ${!requireStrandConcordance ? 'text-[var(--text-primary)]' : 'text-[var(--text-secondary)] hover:text-[var(--text-primary)]'}`}
                            style={{ borderColor: 'var(--border-primary)', backgroundColor: !requireStrandConcordance ? 'var(--bg-secondary)' : 'transparent' }}
                        >
                            off
                        </button>
                    </div>

                    <div className="text-xs text-[var(--text-secondary)]">
                        Filtered motif sites with calls: <span className="font-mono">{filteredMotifCalledSites.length}</span> | {' '}
                        &gt;5% sites: <span className="font-mono">{filteredMotifHighSites.length}</span>.
                    </div>
                    <div className="text-xs text-[var(--text-secondary)]">
                        Negative controls: expect ≤5% at adequate depth.
                    </div>

                    {methylationPlotData.length > 0 ? (
                        <div className="grid grid-cols-1 xl:grid-cols-[minmax(0,1.6fr)_minmax(0,1fr)] gap-3">
                            <div className="bg-[var(--bg-tertiary)] border border-[var(--border-primary)] rounded p-3">
                                <div className="text-xs text-[var(--text-secondary)] mb-2">Dam/Dcm motif methylation</div>
                                <InspectablePlot
                                    figureLabel="Dam/Dcm motif methylation"
                                    data={methylationPlotData}
                                    layout={methylationPlotLayout}
                                    config={methylationPlotConfig}
                                    style={{ width: '100%', height: '340px' }}
                                    useResizeHandler
                                    onClick={handleMethylationPointClick}
                                />
                                {selectedMotifPoint && (
                                    <div className="mt-3 rounded border border-[var(--border-primary)] bg-[var(--bg-secondary)] px-3 py-2 text-xs space-y-1">
                                        <div className="text-[var(--text-secondary)]">Selected point</div>
                                        <div className="text-[var(--text-primary)]">
                                            <span className="font-medium">{selectedMotifPoint.motif}</span>{' '}
                                            <span className="font-mono">{`${selectedMotifPoint.chrom}:${selectedMotifPoint.position}`}</span>{' '}
                                            strand {selectedMotifPoint.strand} | {selectedMotifPoint.percentModified != null ? `${selectedMotifPoint.percentModified.toFixed(2)}%` : '—'} | coverage {selectedMotifPoint.coverage != null ? selectedMotifPoint.coverage.toFixed(0) : '—'}
                                        </div>
                                        <div className="text-[var(--text-primary)]">
                                            Motif context: <span className="font-mono">{selectedMotifPoint.context}</span>
                                        </div>
                                        <div className="text-[var(--text-primary)]">
                                            Sequence window
                                            {selectedMotifPoint.contextStart != null && selectedMotifPoint.contextEnd != null && (
                                                <> <span className="font-mono">({selectedMotifPoint.contextStart}-{selectedMotifPoint.contextEnd})</span></>
                                            )}
                                            :{' '}
                                            <span className="font-mono">
                                                {selectedMotifPoint.sequenceContext || 'Reference sequence not available for this point.'}
                                            </span>
                                        </div>
                                    </div>
                                )}
                            </div>

                            <div className="bg-[var(--bg-tertiary)] border border-[var(--border-primary)] rounded p-3 space-y-2">
                                <div className="text-xs text-[var(--text-secondary)]">
                                    Reference sequence (5' to 3')
                                    {methylationReport.referenceName && (
                                        <> <span className="font-mono text-[var(--text-primary)]">{methylationReport.referenceName}</span></>
                                    )}
                                    {methylationReport.referenceLength != null && (
                                        <> <span className="font-mono">({methylationReport.referenceLength} bp)</span></>
                                    )}
                                </div>
                                <div className="text-[11px] text-[var(--text-secondary)] space-y-1">
                                    <div>Shading = % modified; +/- hues are separate.</div>
                                    <div className="flex flex-wrap items-center gap-3">
                                        <span className="inline-flex items-center gap-1">
                                            <span className="h-2.5 w-8 rounded border border-[var(--border-primary)]" style={{ background: `linear-gradient(90deg, ${toAlphaColor(themeColors.accentPrimary, 0.12)} 0%, ${toAlphaColor(themeColors.accentPrimary, 0.84)} 100%)` }} />
                                            <span className="font-mono">Dam</span>
                                        </span>
                                        <span className="inline-flex items-center gap-1">
                                            <span className="h-2.5 w-8 rounded border border-[var(--border-primary)]" style={{ background: `linear-gradient(90deg, ${toAlphaColor(themeColors.success, 0.12)} 0%, ${toAlphaColor(themeColors.success, 0.84)} 100%)` }} />
                                            <span className="font-mono">Dcm</span>
                                        </span>
                                    </div>
                                </div>
                                {referenceSequenceRows.length > 0 ? (
                                    <div className="rounded border border-[var(--border-primary)] bg-[var(--bg-secondary)] max-h-[340px] overflow-auto">
                                        <div className="min-w-[560px] divide-y divide-[var(--border-primary)]/40">
                                            {referenceSequenceRows.map((row) => {
                                                const segments = buildHighlightedSequenceSegments(row, referenceSiteHighlightsByPosition, selectedSequencePosition);
                                                return (
                                                    <div key={`reference-seq-row-${row.start}`} className="grid grid-cols-[120px_1fr] items-start gap-2 px-3 py-1.5">
                                                        <div className="text-[11px] text-[var(--text-secondary)] font-mono whitespace-nowrap">{`${row.start}-${row.end}`}</div>
                                                        <div className="text-[12px] text-[var(--text-primary)] font-mono whitespace-pre tracking-[0.02em] break-all">
                                                            {segments.map((segment, idx) => {
                                                                if (!segment.highlight && !segment.isSelected) {
                                                                    return <span key={`seq-seg-${row.start}-${idx}`}>{segment.text}</span>;
                                                                }
                                                                const highlight = segment.highlight;
                                                                const highlightColor = highlight?.color || themeColors.accentPrimary;
                                                                const alpha = highlight ? percentToHighlightAlpha(highlight.percentModified) : 0.2;
                                                                const titleBits = [];
                                                                if (segment.position != null) titleBits.push(`Position: ${segment.position}`);
                                                                if (highlight) {
                                                                    titleBits.push(`${highlight.motif} ${highlight.strand}`);
                                                                    titleBits.push(`% Modified: ${highlight.percentModified.toFixed(2)}%`);
                                                                }
                                                                if (segment.isSelected) titleBits.push('Selected from chart');
                                                                return (
                                                                    <span
                                                                        key={`seq-seg-${row.start}-${idx}`}
                                                                        title={titleBits.join(' | ')}
                                                                        style={{
                                                                            backgroundColor: highlight ? toAlphaColor(highlightColor, alpha) : 'transparent',
                                                                            borderBottom: highlight ? `1px solid ${highlightColor}` : 'none',
                                                                            outline: segment.isSelected ? `1px solid ${themeColors.accentPrimary}` : 'none',
                                                                            outlineOffset: '0px',
                                                                            borderRadius: '2px',
                                                                            padding: '0 1px',
                                                                        }}
                                                                    >
                                                                        {segment.text}
                                                                    </span>
                                                                );
                                                            })}
                                                        </div>
                                                    </div>
                                                );
                                            })}
                                        </div>
                                    </div>
                                ) : (
                                    <p className="text-xs text-[var(--text-secondary)]">Reference sequence unavailable.</p>
                                )}
                                {selectedSequencePosition != null && (
                                    <p className="text-xs text-[var(--text-secondary)]">
                                        Highlighted site from selected bar: <span className="font-mono">{selectedSequencePosition}</span>
                                    </p>
                                )}
                            </div>
                        </div>
                    ) : allCodesPlotData.length > 0 ? (
                        <div className="bg-[var(--bg-tertiary)] border border-[var(--border-primary)] rounded p-3">
                            <div className="text-xs text-[var(--text-secondary)] mb-2">Modification profile across reference (all Dorado modification codes)</div>
                            <InspectablePlot
                                figureLabel="Modification profile across reference"
                                data={allCodesPlotData}
                                layout={methylationPlotLayout}
                                config={methylationPlotConfig}
                                style={{ width: '100%', height: '320px' }}
                                useResizeHandler
                            />
                        </div>
                    ) : (
                        <p className="text-xs text-[var(--text-secondary)]">No per-site methylation points.</p>
                    )}

                    <div className="bg-[var(--bg-tertiary)] border border-[var(--border-primary)] rounded p-3 space-y-2">
                        <div className="text-xs text-[var(--text-secondary)]">
                            {methylationReport.referenceName
                                ? `Reference: ${methylationReport.referenceName}${methylationReport.referenceLength ? ` (${methylationReport.referenceLength} bp)` : ''}`
                                : 'Reference unavailable for Dam/Dcm motif detection.'}
                        </div>
                        <div className="grid grid-cols-1 md:grid-cols-2 gap-2 text-xs">
                            <div className="rounded border border-[var(--border-primary)] px-2 py-2">
                                <div className="text-[var(--text-secondary)]">Dam motifs (GATC)</div>
                                <div className="text-[var(--text-primary)] font-medium">
                                    {filteredDamAllSites.length} visible, {filteredDamSites.length} with 6mA calls
                                </div>
                            </div>
                            <div className="rounded border border-[var(--border-primary)] px-2 py-2">
                                <div className="text-[var(--text-secondary)]">Dcm motifs (CCWGG)</div>
                                <div className="text-[var(--text-primary)] font-medium">
                                    {filteredDcmAllSites.length} visible, {filteredDcmSites.length} with 5mC calls
                                </div>
                            </div>
                        </div>
                        {filteredMotifAllSites.length > 0 && (
                            <div className="overflow-x-auto">
                                <table className="w-full text-xs">
                                    <thead>
                                        <tr className="border-b border-[var(--border-primary)]">
                                            <th className="text-left font-medium text-[var(--text-secondary)] px-2 py-1">Motif</th>
                                            <th className="text-left font-medium text-[var(--text-secondary)] px-2 py-1">Site</th>
                                            <th className="text-left font-medium text-[var(--text-secondary)] px-2 py-1">Strand</th>
                                            <th className="text-left font-medium text-[var(--text-secondary)] px-2 py-1">Context</th>
                                            <th className="text-left font-medium text-[var(--text-secondary)] px-2 py-1">Call</th>
                                            <th className="text-left font-medium text-[var(--text-secondary)] px-2 py-1">% Modified</th>
                                            <th className="text-left font-medium text-[var(--text-secondary)] px-2 py-1">Coverage</th>
                                        </tr>
                                    </thead>
                                    <tbody>
                                        {filteredMotifAllSites.map((site, idx) => (
                                            <tr key={`motif-site-${idx}`} className="border-b border-[var(--border-primary)]/40">
                                                <td className="px-2 py-1 text-[var(--text-primary)]">{site.motif}</td>
                                                <td className="px-2 py-1 text-[var(--text-primary)] font-mono">{`${site.chrom}:${site.position}`}</td>
                                                <td className="px-2 py-1 text-[var(--text-primary)]">{site.strand}</td>
                                                <td className="px-2 py-1 text-[var(--text-primary)] font-mono">{site.context}</td>
                                                <td className="px-2 py-1 text-[var(--text-primary)]">{site.percentModified != null ? 'called' : 'no-call'}</td>
                                                <td className="px-2 py-1 text-[var(--text-primary)]">{site.percentModified != null ? `${site.percentModified.toFixed(2)}%` : '—'}</td>
                                                <td className="px-2 py-1 text-[var(--text-primary)]">{site.coverage != null ? site.coverage.toFixed(0) : '—'}</td>
                                            </tr>
                                        ))}
                                    </tbody>
                                </table>
                            </div>
                        )}
                    </div>

                    {methylationReport.summary ? (
                        <div className="bg-[var(--bg-tertiary)] border border-[var(--border-primary)] rounded p-3">
                            <div className="text-xs text-[var(--text-secondary)] mb-2">modkit summary (first 20 rows). Read-level call counts by modification code over the reads modkit sampled, with pass thresholds it estimates itself. The pileup pass threshold does not apply here, and these are not per-site estimates.</div>
                            <div className="overflow-x-auto">
                                <table className="w-full text-xs">
                                    <thead>
                                        <tr className="border-b border-[var(--border-primary)]">
                                            {methylationReport.summary.header.map((column) => (
                                                <th key={column} className="text-left font-medium text-[var(--text-secondary)] px-2 py-1 whitespace-nowrap">{column}</th>
                                            ))}
                                        </tr>
                                    </thead>
                                    <tbody>
                                        {methylationReport.summary.rows.slice(0, 20).map((row, idx) => (
                                            <tr key={`summary-row-${idx}`} className="border-b border-[var(--border-primary)]/40">
                                                {methylationReport.summary?.header.map((_, colIdx) => (
                                                    <td key={`summary-cell-${idx}-${colIdx}`} className="px-2 py-1 text-[var(--text-primary)] whitespace-nowrap">{row[colIdx] ?? '—'}</td>
                                                ))}
                                            </tr>
                                        ))}
                                    </tbody>
                                </table>
                            </div>
                        </div>
                    ) : (
                        <p className="text-xs text-[var(--text-secondary)]">No parseable modkit summary table detected.</p>
                    )}

                    <div className="bg-[var(--bg-tertiary)] border border-[var(--border-primary)] rounded p-3">
                        <div className="flex items-center justify-between gap-3 mb-2">
                            <div className="text-xs text-[var(--text-secondary)]">Raw modkit loci</div>
                            <button
                                type="button"
                                onClick={() => setShowRawTopLoci((prev) => !prev)}
                                className="text-xs px-2 py-1 rounded border border-[var(--border-primary)] text-[var(--text-secondary)] hover:text-[var(--text-primary)] hover:border-[var(--text-primary)]/40 transition-colors"
                            >
                                {showRawTopLoci ? 'Hide' : 'Show'}
                            </button>
                        </div>
                        {showRawTopLoci ? (
                            methylationReport.topLoci.length > 0 ? (
                                <div className="overflow-x-auto">
                                    <table className="w-full text-xs">
                                        <thead>
                                            <tr className="border-b border-[var(--border-primary)]">
                                                <th className="text-left font-medium text-[var(--text-secondary)] px-2 py-1">Locus</th>
                                                <th className="text-left font-medium text-[var(--text-secondary)] px-2 py-1">Code</th>
                                                <th className="text-left font-medium text-[var(--text-secondary)] px-2 py-1">Strand</th>
                                                <th className="text-left font-medium text-[var(--text-secondary)] px-2 py-1">% Modified</th>
                                                <th className="text-left font-medium text-[var(--text-secondary)] px-2 py-1">Coverage</th>
                                            </tr>
                                        </thead>
                                        <tbody>
                                            {methylationReport.topLoci.map((locus, idx) => (
                                                <tr key={`locus-${idx}`} className="border-b border-[var(--border-primary)]/40">
                                                    <td className="px-2 py-1 text-[var(--text-primary)] font-mono whitespace-nowrap">{`${locus.chrom}:${locus.start}-${locus.end}`}</td>
                                                    <td className="px-2 py-1 text-[var(--text-primary)] font-mono">{locus.code}</td>
                                                    <td className="px-2 py-1 text-[var(--text-primary)]">{locus.strand}</td>
                                                    <td className="px-2 py-1 text-[var(--text-primary)]">{locus.percentModified != null ? `${locus.percentModified.toFixed(2)}%` : '—'}</td>
                                                    <td className="px-2 py-1 text-[var(--text-primary)]">{locus.coverage != null ? locus.coverage.toFixed(0) : '—'}</td>
                                                </tr>
                                            ))}
                                        </tbody>
                                    </table>
                                </div>
                            ) : (
                                <p className="text-xs text-[var(--text-secondary)]">No methylation BED rows available to preview.</p>
                            )
                        ) : null}
                    </div>
                </div>
            )}
        </div>
    );
}
