import type { BoltzgenClusterMode } from '../types';
import { useResultsView } from '../resultsViewContext';

export function BoltzgenClusterPanel() {
    const {
        setIterationMessage,
        boltzgenClusterMode,
        setBoltzgenClusterMode,
        clusterSelectionMutation,
        boltzgenClusterSummary,
        showBoltzgenClusterPanel,
    } = useResultsView();
    if (!showBoltzgenClusterPanel) return null;
    return (
        <div className="mt-3 rounded-xl border border-amber-500/20 bg-amber-500/5 p-3">
            <div className="flex flex-col gap-3 xl:flex-row xl:items-start xl:justify-between">
                <div>
                    <div className="text-xs font-semibold uppercase tracking-[0.18em] text-amber-200">
                        BoltzGen Cohort Triage
                    </div>
                    <p className="mt-1 max-w-3xl text-[11px] text-slate-400">
                        Reduce near-duplicate BoltzGen binders before refinement. The stats below reflect the currently loaded BoltzGen rows; the clustering action re-queries the full filtered BoltzGen cohort for the current job/output-source scope.
                    </p>
                    <div className="mt-3 grid gap-2 sm:grid-cols-2 xl:grid-cols-6">
                        <div className="rounded-lg border border-slate-700/70 bg-slate-900/70 px-3 py-2">
                            <div className="text-[10px] uppercase tracking-[0.12em] text-slate-500">Loaded BoltzGen</div>
                            <div className="mt-1 text-sm font-semibold text-white">{boltzgenClusterSummary.totalCount.toLocaleString()}</div>
                        </div>
                        <div className="rounded-lg border border-slate-700/70 bg-slate-900/70 px-3 py-2">
                            <div className="text-[10px] uppercase tracking-[0.12em] text-slate-500">Unique Sequences</div>
                            <div className="mt-1 text-sm font-semibold text-white">{boltzgenClusterSummary.uniqueSequenceCount.toLocaleString()}</div>
                        </div>
                        <div className="rounded-lg border border-slate-700/70 bg-slate-900/70 px-3 py-2">
                            <div className="text-[10px] uppercase tracking-[0.12em] text-slate-500">Unique CDR-H3</div>
                            <div className="mt-1 text-sm font-semibold text-white">{boltzgenClusterSummary.uniqueCdrH3Count.toLocaleString()}</div>
                        </div>
                        <div className="rounded-lg border border-slate-700/70 bg-slate-900/70 px-3 py-2">
                            <div className="text-[10px] uppercase tracking-[0.12em] text-slate-500">Largest Cluster</div>
                            <div className="mt-1 text-sm font-semibold text-white">{boltzgenClusterSummary.largestClusterSize.toLocaleString()}</div>
                        </div>
                        <div className="rounded-lg border border-slate-700/70 bg-slate-900/70 px-3 py-2">
                            <div className="text-[10px] uppercase tracking-[0.12em] text-slate-500">Median Conf / Affinity</div>
                            <div className="mt-1 text-sm font-semibold text-white">
                                {boltzgenClusterSummary.medianConfidence != null ? boltzgenClusterSummary.medianConfidence.toFixed(2) : '—'}
                                <span className="mx-1 text-slate-500">/</span>
                                {boltzgenClusterSummary.medianAffinity != null ? boltzgenClusterSummary.medianAffinity.toFixed(2) : '—'}
                            </div>
                        </div>
                        <div className="rounded-lg border border-slate-700/70 bg-slate-900/70 px-3 py-2">
                            <div className="text-[10px] uppercase tracking-[0.12em] text-slate-500">Median Prob / Size</div>
                            <div className="mt-1 text-sm font-semibold text-white">
                                {boltzgenClusterSummary.medianBinderProbability != null ? boltzgenClusterSummary.medianBinderProbability.toFixed(2) : '—'}
                                <span className="mx-1 text-slate-500">/</span>
                                {boltzgenClusterSummary.medianBinderLength != null ? boltzgenClusterSummary.medianBinderLength.toFixed(0) : '—'}
                            </div>
                        </div>
                    </div>
                </div>
                <div className="min-w-[280px] rounded-xl border border-slate-700/70 bg-slate-950/40 p-3">
                    <div className="text-[11px] font-semibold uppercase tracking-[0.14em] text-slate-300">
                        Representative Selection
                    </div>
                    <div className="mt-2 flex flex-wrap gap-2">
                        {([
                            ['exact_sequence', 'Exact Sequence'],
                            ['identity_95', '95% Identity'],
                            ['identity_90', '90% Identity'],
                            ['cdr_h3_exact', 'CDR-H3 Exact'],
                        ] as Array<[BoltzgenClusterMode, string]>).map(([value, label]) => (
                            <button
                                key={value}
                                type="button"
                                onClick={() => setBoltzgenClusterMode(value)}
                                className={`rounded-lg border px-3 py-1.5 text-[11px] transition-colors ${boltzgenClusterMode === value
                                    ? 'border-amber-400/60 bg-amber-500/15 text-amber-100'
                                    : 'border-slate-700 bg-slate-900/70 text-slate-300 hover:border-slate-600'
                                    }`}
                            >
                                {label}
                            </button>
                        ))}
                    </div>
                    <div className="mt-3 text-[11px] text-slate-400">
                        Current mode yields <span className="font-semibold text-amber-100">{boltzgenClusterSummary.uniqueCount.toLocaleString()}</span> representatives and removes <span className="font-semibold text-amber-100">{boltzgenClusterSummary.duplicateCount.toLocaleString()}</span> duplicates from the loaded cohort.
                    </div>
                    <button
                        type="button"
                        onClick={() => {
                            setIterationMessage(null);
                            clusterSelectionMutation.mutate(boltzgenClusterMode);
                        }}
                        disabled={clusterSelectionMutation.isPending || boltzgenClusterSummary.totalCount === 0}
                        className="mt-3 w-full rounded-lg border border-amber-500/40 bg-amber-500/10 px-3 py-2 text-xs font-semibold text-amber-100 transition-colors hover:border-amber-400 hover:bg-amber-500/20 disabled:cursor-not-allowed disabled:opacity-50"
                    >
                        {clusterSelectionMutation.isPending ? 'Selecting Representatives…' : 'Add Cluster Representatives'}
                    </button>
                </div>
            </div>
        </div>
    );
}
