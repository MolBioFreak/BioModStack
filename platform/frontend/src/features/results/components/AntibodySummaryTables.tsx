import type { Design } from '../../../lib/api';
import { MaturationEvidence } from '../../../components/MaturationEvidence';
import { formatMetric } from '../metricHelpers';
import { useResultsView } from '../resultsViewContext';

export function AntibodySummaryTables({ selectedDesign }: { selectedDesign: Design }) {
    const {
        runAntibodyAnalysis,
        antibodyAnalysisBusy,
        antibodyAnalysisStatusCopy,
        antibodyAnalysisRun,
        sequenceCopyFeedback,
        handleCopySequenceText,
        selectedDesignUnsupported,
        selectedDesignUnsupportedReason,
        selectedDesignSupportsStructureViewer,
        selectedDesignSupportsAntibodyAnalysis,
        selectedDesignSupportsPpiFlowAnalysis,
        selectedDesignSupportsSequenceAnalysis,
        selectedDesignRfLoopEntries,
        selectedDesignSource,
        selectedDesignHasPpiflowLens,
        selectedDesignSequenceEntries,
        selectedDesignSequenceSourceLabel,
        selectedDesignFullSequence,
        selectedDesignFullSequenceFasta,
        selectedDesignSequenceChainSummary,
        selectedDesignSequenceViewerText,
        selectedDesignStageSettingsRows,
        selectedDesignPpiflowSummaryRows,
        selectedDesignLineageRows,
        selectedDesignPpiflowLoopRows,
        selectedDesignMetricCards,
        antibodyHasAnnotation,
    } = useResultsView();
    return (
        <>
            {selectedDesign && (
                <div className={`mb-4 rounded-xl border p-4 ${selectedDesignUnsupported ? 'border-amber-500/30 bg-amber-500/10' : 'border-slate-700/50 bg-slate-800/40'}`}>
                    <div className="flex flex-wrap items-start justify-between gap-3">
                        <div>
                            <div className="text-[11px] uppercase tracking-wider text-slate-500">Result Contract</div>
                            <div className="mt-1 text-sm text-slate-200">
                                {selectedDesign.analysis_contract_id || 'Unsupported / raw result'}
                            </div>
                            {selectedDesignUnsupported && (
                                <div className="mt-1 text-xs text-amber-100">{selectedDesignUnsupportedReason}</div>
                            )}
                        </div>
                        <div className="flex flex-wrap gap-2 text-[11px]">
                            {selectedDesignSupportsStructureViewer && <span className="rounded-full border border-sky-500/30 bg-sky-500/10 px-2 py-1 text-sky-100">structure viewer</span>}
                            {selectedDesignSupportsAntibodyAnalysis && <span className="rounded-full border border-violet-500/30 bg-violet-500/10 px-2 py-1 text-violet-100">antibody analysis</span>}
                            {selectedDesignSupportsSequenceAnalysis && <span className="rounded-full border border-emerald-500/30 bg-emerald-500/10 px-2 py-1 text-emerald-100">sequence metrics</span>}
                            {selectedDesignSupportsPpiFlowAnalysis && <span className="rounded-full border border-fuchsia-500/30 bg-fuchsia-500/10 px-2 py-1 text-fuchsia-100">PPIFlow maturation</span>}
                            {selectedDesignUnsupported && <span className="rounded-full border border-amber-500/30 bg-amber-500/10 px-2 py-1 text-amber-100">generic metadata only</span>}
                        </div>
                    </div>
                </div>
            )}

            <div className="grid grid-cols-2 xl:grid-cols-4 gap-4">
                {selectedDesignMetricCards.map((card) => (
                    <div key={card.label} className="rounded-xl border border-slate-700/50 bg-slate-800/50 p-4">
                        <div className="text-[11px] uppercase tracking-wider text-slate-500">{card.label}</div>
                        <div className={`mt-2 text-lg font-semibold ${card.tone}`}>{card.value as UntypedApiValue}</div>
                    </div>
                ))}
            </div>

            {selectedDesignSequenceEntries.length > 0 && (
                <div className="mt-4 rounded-xl border border-slate-700/50 bg-slate-800/40 p-4">
                    <div className="flex flex-wrap items-start justify-between gap-3">
                        <div>
                            <div className="text-[11px] uppercase tracking-wider text-slate-500">
                                {selectedDesignHasPpiflowLens ? 'PPIFlow Sequence Record' : 'FAMPNN Sequence Record'}
                            </div>
                            <div className="mt-2 text-xs font-semibold text-white">Full Amino-Acid Sequence</div>
                            <div className="mt-1 text-[11px] text-slate-400">
                                {selectedDesignSequenceSourceLabel} • {selectedDesignSequenceChainSummary || 'stage-native order'} • {selectedDesignFullSequence.length} aa total
                            </div>
                        </div>
                        <div className="flex flex-wrap items-center gap-2">
                            <button
                                type="button"
                                onClick={() => void handleCopySequenceText(selectedDesignFullSequence, 'full')}
                                disabled={!selectedDesignFullSequence}
                                className="rounded-md border border-emerald-500/30 bg-emerald-500/10 px-3 py-1.5 text-[11px] font-medium text-emerald-100 transition-colors hover:bg-emerald-500/20"
                            >
                                {sequenceCopyFeedback === 'full' ? 'Copied Full Sequence' : 'Copy Full Sequence'}
                            </button>
                            <button
                                type="button"
                                onClick={() => void handleCopySequenceText(selectedDesignFullSequenceFasta, 'fasta')}
                                disabled={!selectedDesignFullSequenceFasta}
                                className="rounded-md border border-slate-600 bg-slate-900/60 px-3 py-1.5 text-[11px] font-medium text-slate-200 transition-colors hover:border-slate-500 hover:bg-slate-900"
                            >
                                {sequenceCopyFeedback === 'fasta' ? 'Copied FASTA' : 'Copy FASTA'}
                            </button>
                        </div>
                    </div>
                    <div className="mt-3 overflow-x-auto rounded-lg border border-slate-700/40 bg-slate-950/55 p-4">
                        <pre className="font-mono text-xs leading-6 text-slate-100 whitespace-pre">
                            {selectedDesignSequenceViewerText}
                        </pre>
                    </div>
                    <div className="mt-3 flex flex-wrap gap-2">
                        {selectedDesignSequenceEntries.map((entry) => (
                            <div key={`${entry.chain}:${entry.length}`} className="rounded-full border border-slate-700/50 bg-slate-950/40 px-3 py-1 text-[11px] text-slate-300">
                                Chain {entry.chain} • {entry.length} aa{entry.psce != null ? ` • pSCE ${entry.psce.toFixed(2)}` : ''}
                            </div>
                        ))}
                    </div>
                    <div className="mt-3 flex flex-wrap items-center justify-between gap-2 text-[11px] text-slate-500">
                        <span>Wrapped in 10-aa blocks with line ranges for manual inspection.</span>
                        <span className={sequenceCopyFeedback === 'error' ? 'text-rose-300' : 'text-slate-500'}>
                            {sequenceCopyFeedback === 'error'
                                ? 'Clipboard write failed. Manual select/copy still works.'
                                : 'Use FASTA copy to preserve explicit chain boundaries.'}
                        </span>
                    </div>
                </div>
            )}

            {(selectedDesignStageSettingsRows.length > 0 || selectedDesignPpiflowSummaryRows.length > 0 || selectedDesignLineageRows.length > 0 || selectedDesignPpiflowLoopRows.length > 0) && (
                <div className="mt-4 grid grid-cols-1 gap-4 xl:grid-cols-4">
                    {selectedDesignLineageRows.length > 0 && (
                        <div className="rounded-xl border border-slate-700/50 bg-slate-800/40 p-4">
                            <div className="text-[11px] uppercase tracking-wider text-slate-500">Lineage & Source</div>
                            <div className="mt-3 space-y-2 text-xs">
                                {selectedDesignLineageRows.map((entry) => {
                                    const [label, value] = entry;
                                    return (
                                    <div key={label ?? 'lineage'} className="flex items-start justify-between gap-3 rounded-lg bg-slate-950/40 px-3 py-2">
                                        <span className="text-slate-500">{label}</span>
                                        <span className="max-w-[60%] break-words text-right font-mono text-slate-200">{value}</span>
                                    </div>
                                    );
                                })}
                            </div>
                        </div>
                    )}

                    {selectedDesignStageSettingsRows.length > 0 && (
                        <div className="rounded-xl border border-slate-700/50 bg-slate-800/40 p-4">
                            <div className="text-[11px] uppercase tracking-wider text-slate-500">
                                {selectedDesignSource === 'fampnn' ? 'FAMPNN Settings' : selectedDesignSource === 'caliby' ? 'Caliby Settings' : 'PPIFlow Settings'}
                            </div>
                            <div className="mt-3 space-y-2 text-xs">
                                {selectedDesignStageSettingsRows.map(([label, value]) => (
                                    <div key={label} className="flex items-start justify-between gap-3 rounded-lg bg-slate-950/40 px-3 py-2">
                                        <span className="text-slate-500">{label}</span>
                                        <span className="max-w-[60%] break-words text-right font-mono text-slate-200">{value}</span>
                                    </div>
                                ))}
                            </div>
                        </div>
                    )}

                    {selectedDesignPpiflowSummaryRows.length > 0 && (
                        <div className="rounded-xl border border-slate-700/50 bg-slate-800/40 p-4">
                            <div className="text-[11px] uppercase tracking-wider text-slate-500">PPIFlow Refinement Record</div>
                            <MaturationEvidence
                                comparisons={selectedDesign.confidence_metrics?.maturation_comparisons}
                                completeness={selectedDesign.metric_completeness?.ppiflow}
                            />
                            <div className="mt-3 space-y-2 text-xs">
                                {selectedDesignPpiflowSummaryRows.map(([label, value]) => (
                                    <div key={label} className="flex items-start justify-between gap-3 rounded-lg bg-slate-950/40 px-3 py-2">
                                        <span className="text-slate-500">{label}</span>
                                        <span className="max-w-[60%] break-words text-right font-mono text-slate-200">{value}</span>
                                    </div>
                                ))}
                            </div>
                        </div>
                    )}

                    {selectedDesignPpiflowLoopRows.length > 0 && (
                        <div className="rounded-xl border border-slate-700/50 bg-slate-800/40 p-4 xl:col-span-4">
                            <div className="text-[11px] uppercase tracking-wider text-slate-500">PPIFlow Loop Deltas</div>
                            <div className="mt-3 overflow-x-auto rounded-lg border border-slate-700/40 bg-slate-950/40">
                                <table className="min-w-full text-xs">
                                    <thead className="bg-slate-900/80 text-slate-400">
                                        <tr>
                                            <th className="px-3 py-2 text-left font-medium">Loop</th>
                                            <th className="px-3 py-2 text-left font-medium">Selected</th>
                                            <th className="px-3 py-2 text-left font-medium">Objective</th>
                                            <th className="px-3 py-2 text-left font-medium">ΔIface</th>
                                            <th className="px-3 py-2 text-left font-medium">RMSD</th>
                                            <th className="px-3 py-2 text-left font-medium">ΔTgt Cts</th>
                                            <th className="px-3 py-2 text-left font-medium">ΔTgt Dist</th>
                                            <th className="px-3 py-2 text-left font-medium">ΔEpi Cts</th>
                                            <th className="px-3 py-2 text-left font-medium">ΔEpi Dist</th>
                                        </tr>
                                    </thead>
                                    <tbody>
                                        {selectedDesignPpiflowLoopRows.map((row) => (
                                            <tr key={row.loopId} className="border-t border-slate-800/70">
                                                <td className="px-3 py-2 font-mono text-slate-200">{row.loopId}</td>
                                                <td className={`px-3 py-2 ${row.selected ? 'text-emerald-300' : 'text-slate-500'}`}>{row.selected ? 'yes' : 'no'}</td>
                                                <td className={`px-3 py-2 font-mono ${row.objectiveScore != null ? (row.objectiveScore <= 0 ? 'text-emerald-300' : 'text-rose-300') : 'text-slate-500'}`}>{formatMetric(row.objectiveScore, 2)}</td>
                                                <td className={`px-3 py-2 font-mono ${row.deltaInterface != null ? (row.deltaInterface < 0 ? 'text-emerald-300' : row.deltaInterface > 0 ? 'text-rose-300' : 'text-slate-300') : 'text-slate-500'}`}>{formatMetric(row.deltaInterface, 2)}</td>
                                                <td className="px-3 py-2 font-mono text-slate-300">{formatMetric(row.rmsd, 2)}</td>
                                                <td className={`px-3 py-2 font-mono ${row.targetContactDelta != null ? (row.targetContactDelta > 0 ? 'text-emerald-300' : row.targetContactDelta < 0 ? 'text-rose-300' : 'text-slate-300') : 'text-slate-500'}`}>{row.targetContactDelta != null ? (row.targetContactDelta > 0 ? `+${row.targetContactDelta}` : String(row.targetContactDelta)) : '—'}</td>
                                                <td className={`px-3 py-2 font-mono ${row.targetDistanceDelta != null ? (row.targetDistanceDelta > 0 ? 'text-emerald-300' : row.targetDistanceDelta < 0 ? 'text-rose-300' : 'text-slate-300') : 'text-slate-500'}`}>{formatMetric(row.targetDistanceDelta, 2)}</td>
                                                <td className={`px-3 py-2 font-mono ${row.epitopeContactDelta != null ? (row.epitopeContactDelta > 0 ? 'text-emerald-300' : row.epitopeContactDelta < 0 ? 'text-rose-300' : 'text-slate-300') : 'text-slate-500'}`}>{row.epitopeContactDelta != null ? (row.epitopeContactDelta > 0 ? `+${row.epitopeContactDelta}` : String(row.epitopeContactDelta)) : '—'}</td>
                                                <td className={`px-3 py-2 font-mono ${row.epitopeDistanceDelta != null ? (row.epitopeDistanceDelta > 0 ? 'text-emerald-300' : row.epitopeDistanceDelta < 0 ? 'text-rose-300' : 'text-slate-300') : 'text-slate-500'}`}>{formatMetric(row.epitopeDistanceDelta, 2)}</td>
                                            </tr>
                                        ))}
                                    </tbody>
                                </table>
                            </div>
                        </div>
                    )}
                </div>
            )}

            {selectedDesignSource === 'rfantibody' && selectedDesignRfLoopEntries.length > 0 && (
                <div className="mt-4 rounded-xl border border-slate-700/50 bg-slate-800/40 p-4">
                    <div className="flex items-center justify-between gap-3">
                        <div className="text-[11px] uppercase tracking-wider text-slate-500">Per-Loop RF Engagement</div>
                        <div className="text-[11px] text-slate-500">Spot detached loops before PPIFlow or redesign.</div>
                    </div>
                    <div className="mt-3 grid grid-cols-1 gap-3 xl:grid-cols-3">
                        {selectedDesignRfLoopEntries.map(({ loopId, metrics }) => {
                            const status = String(metrics.screening_status || metrics.screening_note || '').trim();
                            return (
                                <div key={loopId} className={`rounded-lg border p-3 ${metrics.redesign_candidate ? 'border-amber-500/30 bg-amber-500/10' : 'border-slate-700/50 bg-slate-900/40'}`}>
                                    <div className="flex items-center justify-between gap-2">
                                        <div className="text-sm font-semibold text-white">{loopId}</div>
                                        {status && (
                                            <span className={`rounded-full px-2 py-0.5 text-[10px] uppercase tracking-wider ${metrics.redesign_candidate ? 'bg-amber-500/20 text-amber-100' : 'bg-emerald-500/20 text-emerald-100'}`}>
                                                {status.replace(/_/g, ' ')}
                                            </span>
                                        )}
                                    </div>
                                    <div className="mt-3 grid grid-cols-2 gap-2 text-xs">
                                        <div className="rounded bg-slate-950/60 px-2 py-2 text-slate-300">
                                            <div className="text-[10px] uppercase tracking-wider text-slate-500">Epi Cts</div>
                                            <div className="mt-1 font-mono text-sm text-white">{metrics.epitope_contact_count ?? '—'}</div>
                                        </div>
                                        <div className="rounded bg-slate-950/60 px-2 py-2 text-slate-300">
                                            <div className="text-[10px] uppercase tracking-wider text-slate-500">Target Cts</div>
                                            <div className="mt-1 font-mono text-sm text-white">{metrics.target_contact_count ?? '—'}</div>
                                        </div>
                                        <div className="rounded bg-slate-950/60 px-2 py-2 text-slate-300">
                                            <div className="text-[10px] uppercase tracking-wider text-slate-500">Epi Dist</div>
                                            <div className="mt-1 font-mono text-sm text-white">{metrics.epitope_min_distance != null ? `${metrics.epitope_min_distance.toFixed(2)} Å` : '—'}</div>
                                        </div>
                                        <div className="rounded bg-slate-950/60 px-2 py-2 text-slate-300">
                                            <div className="text-[10px] uppercase tracking-wider text-slate-500">Target Dist</div>
                                            <div className="mt-1 font-mono text-sm text-white">{metrics.target_min_distance != null ? `${metrics.target_min_distance.toFixed(2)} Å` : '—'}</div>
                                        </div>
                                    </div>
                                    {metrics.screening_note && metrics.screening_note !== metrics.screening_status && (
                                        <div className="mt-3 text-[11px] text-slate-400">
                                            {metrics.screening_note}
                                        </div>
                                    )}
                                    {metrics.redesign_candidate && (
                                        <div className="mt-3 text-[11px] text-amber-200">
                                            Candidate for PPIFlow/redesign triage.
                                        </div>
                                    )}
                                </div>
                            );
                        })}
                    </div>
                </div>
            )}

            <div className="mt-4 grid grid-cols-1 xl:grid-cols-2 gap-4">
                <div className="rounded-xl border border-slate-700/50 bg-slate-800/40 p-4">
                    <div className="text-[11px] uppercase tracking-wider text-slate-500">Nearest Epitope Pair</div>
                    <div className="mt-2 text-sm text-slate-200">
                        {selectedDesign.epitope_nearest_antibody_residue && selectedDesign.epitope_nearest_target_residue
                            ? `${selectedDesign.epitope_nearest_antibody_residue} ↔ ${selectedDesign.epitope_nearest_target_residue}`
                            : '—'}
                    </div>
                    <div className="mt-2 text-xs text-slate-500">
                        Atom pair: {selectedDesign.epitope_nearest_antibody_atom && selectedDesign.epitope_nearest_target_atom
                            ? `${selectedDesign.epitope_nearest_antibody_atom} ↔ ${selectedDesign.epitope_nearest_target_atom}`
                            : '—'}
                    </div>
                </div>
                <div className="rounded-xl border border-slate-700/50 bg-slate-800/40 p-4">
                    <div className="text-[11px] uppercase tracking-wider text-slate-500">Nearest Target Pair</div>
                    <div className="mt-2 text-sm text-slate-200">
                        {selectedDesign.target_nearest_antibody_residue && selectedDesign.target_nearest_target_residue
                            ? `${selectedDesign.target_nearest_antibody_residue} ↔ ${selectedDesign.target_nearest_target_residue}`
                            : '—'}
                    </div>
                    <div className="mt-2 text-xs text-slate-500">
                        Atom pair: {selectedDesign.target_nearest_antibody_atom && selectedDesign.target_nearest_target_atom
                            ? `${selectedDesign.target_nearest_antibody_atom} ↔ ${selectedDesign.target_nearest_target_atom}`
                            : '—'}
                    </div>
                </div>
            </div>

            {!antibodyHasAnnotation && (
                <div className="rounded-xl border border-amber-500/30 bg-amber-500/10 p-4 text-xs text-amber-100">
                    <div className="flex flex-wrap items-center justify-between gap-3">
                        <div>
                            <div className="font-semibold uppercase tracking-wider text-amber-200">Binder Annotation</div>
                            <div className="mt-1 text-amber-100/90">
                                CDR annotation is now on-demand and persisted. Run it once for this design to cache loops, overlays, and framework-contact regions.
                            </div>
                        </div>
                        <div className="flex items-center gap-3">
                            <span className="text-[11px] uppercase tracking-wider text-amber-200/80">{antibodyAnalysisStatusCopy}</span>
                            <button
                                type="button"
                                onClick={() => runAntibodyAnalysis.mutate()}
                                disabled={antibodyAnalysisBusy}
                                className={`rounded-lg border px-3 py-1.5 text-[11px] font-semibold uppercase tracking-wider transition-colors ${antibodyAnalysisBusy
                                    ? 'cursor-wait border-amber-500/20 bg-amber-500/10 text-amber-300/50'
                                    : 'border-amber-400/50 bg-amber-400/15 text-amber-100 hover:bg-amber-400/25'
                                    }`}
                            >
                                {antibodyAnalysisBusy ? 'Running…' : 'Run Annotation'}
                            </button>
                        </div>
                    </div>
                    {antibodyAnalysisRun?.error_message && (
                        <div className="mt-3 text-[11px] text-rose-200">Last error: {antibodyAnalysisRun.error_message}</div>
                    )}
                </div>
            )}
        </>
    );
}
