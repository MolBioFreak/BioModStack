import { InspectablePlot } from '../../../components/InspectablePlot';
import type { MultimerArtifacts } from './types';
import type { useMultimerAnalysis } from './useMultimerAnalysis';

interface FastqMultimerQcSectionProps {
    multimer: ReturnType<typeof useMultimerAnalysis>;
    multimerArtifacts: MultimerArtifacts;
}

export function FastqMultimerQcSection({ multimer, multimerArtifacts }: FastqMultimerQcSectionProps) {
    const {
        multimerLoading, multimerError, multimerReport, authSummary,
        expectedPlasmidSize, multimerClassCounts, totalClassifiedReads, dimerSplitFraction, alignedReadCount,
        consensusStatus, consensusPreview, topMultimerCandidates, hasFastqQcDetails,
        multimerClassLegendItems, multimerHistogramPlotData, multimerHistogramLayout, multimerPlotConfig,
        multimerSummaryDownloadHref, multimerLengthsDownloadHref, multimerCandidatesDownloadHref,
        fastqAlignmentSummaryDownloadHref, fastqConsensusDownloadHref, fastqQcLogDownloadHref,
    } = multimer;

    return (
        <div className="space-y-2" data-testid="fastq-multimer-qc-section">
            <div className="flex items-center justify-between gap-2">
                <h4 className="text-xs uppercase tracking-wide text-[var(--text-secondary)]">Read Length &amp; Multimer QC</h4>
                {authSummary && authSummary.source_mode !== 'unavailable' && (
                    <span className="text-[10px] px-2 py-0.5 rounded bg-[var(--bg-tertiary)] border border-[var(--border-primary)] text-[var(--text-secondary)]">
                        Backend summary ({authSummary.source_mode})
                    </span>
                )}
            </div>
            {multimerLoading ? (
                <p className="text-sm text-[var(--text-secondary)]">Loading FASTQ QC outputs...</p>
            ) : multimerReport === null ? (
                <p className="text-sm text-[var(--text-secondary)]">
                    {multimerError || multimerArtifacts.missingReason || 'No FASTQ QC outputs available for this run.'}
                </p>
            ) : (
                <div className="space-y-3">
                    <div className="flex flex-wrap items-center gap-2">
                        {multimerSummaryDownloadHref && (
                            <a href={multimerSummaryDownloadHref} className="px-2.5 py-1 text-xs rounded border border-[var(--border-primary)] text-[var(--text-primary)] hover:bg-[var(--bg-tertiary)] transition-colors">
                                Download QC summary
                            </a>
                        )}
                        {multimerLengthsDownloadHref && (
                            <a href={multimerLengthsDownloadHref} className="px-2.5 py-1 text-xs rounded border border-[var(--border-primary)] text-[var(--text-primary)] hover:bg-[var(--bg-tertiary)] transition-colors">
                                Download read lengths
                            </a>
                        )}
                        {multimerCandidatesDownloadHref && (
                            <a href={multimerCandidatesDownloadHref} className="px-2.5 py-1 text-xs rounded border border-[var(--border-primary)] text-[var(--text-primary)] hover:bg-[var(--bg-tertiary)] transition-colors">
                                Download multimer candidates
                            </a>
                        )}
                        {fastqAlignmentSummaryDownloadHref && (
                            <a href={fastqAlignmentSummaryDownloadHref} className="px-2.5 py-1 text-xs rounded border border-[var(--border-primary)] text-[var(--text-primary)] hover:bg-[var(--bg-tertiary)] transition-colors">
                                Download alignment stats
                            </a>
                        )}
                        {fastqConsensusDownloadHref && (
                            <a href={fastqConsensusDownloadHref} className="px-2.5 py-1 text-xs rounded border border-[var(--border-primary)] text-[var(--text-primary)] hover:bg-[var(--bg-tertiary)] transition-colors">
                                Download consensus
                            </a>
                        )}
                        {fastqQcLogDownloadHref && (
                            <a href={fastqQcLogDownloadHref} className="px-2.5 py-1 text-xs rounded border border-[var(--border-primary)] text-[var(--text-primary)] hover:bg-[var(--bg-tertiary)] transition-colors">
                                Download QC log
                            </a>
                        )}
                    </div>
                    {multimerError && <p className="text-xs text-[var(--warning)]">{multimerError}</p>}

                    {!hasFastqQcDetails ? (
                        <p className="text-sm text-[var(--text-secondary)]">No parsed FASTQ summary yet.</p>
                    ) : (
                        <>
                            <div className="grid grid-cols-2 md:grid-cols-5 gap-3">
                                <div className="bg-[var(--bg-tertiary)] rounded border border-[var(--border-primary)] p-3">
                                    <div className="text-xs text-[var(--text-secondary)]">Sub-monomer / fragment</div>
                                    <div className="text-[var(--text-primary)] font-mono">{multimerClassCounts.subMonomer}</div>
                                </div>
                                <div className="bg-[var(--bg-tertiary)] rounded border border-[var(--border-primary)] p-3">
                                    <div className="text-xs text-[var(--text-secondary)]">Monomer band</div>
                                    <div className="text-[var(--text-primary)] font-mono">{multimerClassCounts.monomer}</div>
                                </div>
                                <div className="bg-[var(--bg-tertiary)] rounded border border-[var(--border-primary)] p-3">
                                    <div className="text-xs text-[var(--text-secondary)]">Dimer band</div>
                                    <div className="text-[var(--text-primary)] font-mono">{multimerClassCounts.dimer}</div>
                                </div>
                                <div className="bg-[var(--bg-tertiary)] rounded border border-[var(--border-primary)] p-3">
                                    <div className="text-xs text-[var(--text-secondary)]">Multimer / higher-order</div>
                                    <div className="text-[var(--text-primary)] font-mono">{multimerClassCounts.trimer + multimerClassCounts.highOrder}</div>
                                </div>
                                <div className="bg-[var(--bg-tertiary)] rounded border border-[var(--border-primary)] p-3">
                                    <div className="text-xs text-[var(--text-secondary)]">Total reads</div>
                                    <div className="text-[var(--text-primary)] font-mono">{totalClassifiedReads}</div>
                                </div>
                            </div>

                            <div className="grid grid-cols-2 md:grid-cols-4 gap-3">
                                <div className="bg-[var(--bg-tertiary)] rounded border border-[var(--border-primary)] p-3">
                                    <div className="text-xs text-[var(--text-secondary)]">Aligned reads</div>
                                    <div className="text-[var(--text-primary)] font-mono">{alignedReadCount ?? '—'}</div>
                                </div>
                                <div className="bg-[var(--bg-tertiary)] rounded border border-[var(--border-primary)] p-3">
                                    <div className="text-xs text-[var(--text-secondary)]">Dimer split fraction</div>
                                    <div className="text-[var(--text-primary)] font-mono">
                                        {dimerSplitFraction != null ? `${(dimerSplitFraction * 100).toFixed(1)}%` : '—'}
                                    </div>
                                </div>
                                <div className="bg-[var(--bg-tertiary)] rounded border border-[var(--border-primary)] p-3">
                                    <div className="text-xs text-[var(--text-secondary)]">Reference / expected size</div>
                                    <div className="text-[var(--text-primary)] font-mono">{Number.isFinite(expectedPlasmidSize) ? `${Math.round(expectedPlasmidSize)} bp` : '—'}</div>
                                </div>
                                <div className="bg-[var(--bg-tertiary)] rounded border border-[var(--border-primary)] p-3">
                                    <div className="text-xs text-[var(--text-secondary)]">Consensus status</div>
                                    <div className="text-[var(--text-primary)] font-mono">{consensusStatus || 'n/a'}</div>
                                </div>
                            </div>

                            {multimerClassLegendItems.length > 0 && (
                                <div className="flex flex-wrap gap-3 text-[11px] text-[var(--text-secondary)]">
                                    {multimerClassLegendItems.map((item) => (
                                        <span key={item.label} className="inline-flex items-center gap-1.5">
                                            <span className="inline-block w-2.5 h-2.5 rounded-sm" style={{ backgroundColor: item.color }} />
                                            <span>{item.label}</span>
                                        </span>
                                    ))}
                                </div>
                            )}

                            {multimerHistogramPlotData.length > 0 ? (
                                <div className="bg-[var(--bg-secondary)] border border-[var(--border-primary)] rounded p-3">
                                    <div className="text-xs text-[var(--text-secondary)] mb-2">Read length distribution</div>
                                    <InspectablePlot
                                        figureLabel="Read length distribution"
                                        data={multimerHistogramPlotData}
                                        layout={multimerHistogramLayout}
                                        config={multimerPlotConfig}
                                        className="w-full h-[260px]"
                                        style={{ width: '100%', height: '260px' }}
                                        useResizeHandler
                                    />
                                </div>
                            ) : (
                                <p className="text-xs text-[var(--text-secondary)]">No read-length table.</p>
                            )}

                            {topMultimerCandidates.length > 0 && (
                                <div className="bg-[var(--bg-secondary)] border border-[var(--border-primary)] rounded p-3">
                                    <div className="text-xs text-[var(--text-secondary)] mb-2">Multimer candidates</div>
                                    <div className="overflow-x-auto">
                                        <table className="w-full text-xs">
                                            <thead>
                                                <tr className="border-b border-[var(--border-primary)]">
                                                    <th className="text-left font-medium text-[var(--text-secondary)] px-2 py-1">Read #</th>
                                                    <th className="text-left font-medium text-[var(--text-secondary)] px-2 py-1">Length (bp)</th>
                                                    <th className="text-left font-medium text-[var(--text-secondary)] px-2 py-1">Classification</th>
                                                </tr>
                                            </thead>
                                            <tbody>
                                                {topMultimerCandidates.map((row, idx) => (
                                                    <tr key={`multimer-candidate-${idx}`} className="border-b border-[var(--border-primary)]/40">
                                                        <td className="px-2 py-1 text-[var(--text-primary)] font-mono">{row.readIndex ?? '—'}</td>
                                                        <td className="px-2 py-1 text-[var(--text-primary)] font-mono">{row.readLength ?? '—'}</td>
                                                        <td className="px-2 py-1 text-[var(--text-primary)]">{row.classification || '—'}</td>
                                                    </tr>
                                                ))}
                                            </tbody>
                                        </table>
                                    </div>
                                </div>
                            )}

                            {consensusPreview && (
                                <div className="bg-[var(--bg-secondary)] border border-[var(--border-primary)] rounded p-3">
                                    <div className="text-xs text-[var(--text-secondary)] mb-2">Consensus preview</div>
                                    <pre className="text-[11px] leading-relaxed text-[var(--text-primary)] font-mono whitespace-pre-wrap break-words max-h-[280px] overflow-auto">
                                        {consensusPreview}
                                    </pre>
                                </div>
                            )}
                        </>
                    )}
                </div>
            )}
        </div>
    );
}
