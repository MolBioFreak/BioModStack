import type { OverviewStats } from '../overviewStatsBuilders';
import { formatMetric } from '../metricHelpers';
import { useResultsView } from '../resultsViewContext';
import { StatCard } from './ResultsPrimitives';

export function OverviewStatsSection({ overviewStats }: { overviewStats: OverviewStats }) {
    const {
        rfReviewSet,
        pageSize,
        isPostRFantibodyReview,
        designs,
        selectedDesignSupportsAntibodyAnalysis,
        selectedDesignSupportsPpiFlowAnalysis,
        tableReviewCapabilities,
        preferredAnalysisLens,
        totalDesigns,
        loadedSavedReviewFilterSet,
        usingReviewRepresentativeFallback,
    } = useResultsView();
    return (
        <>
            <div className="grid grid-cols-2 md:grid-cols-4 lg:grid-cols-8 gap-4">
                {selectedDesignSupportsAntibodyAnalysis && isPostRFantibodyReview ? (
                    <>
                        <StatCard label="Outputs in Set" value={overviewStats.total.toLocaleString()} />
                        <StatCard
                            label="Current Set"
                            value={loadedSavedReviewFilterSet?.name || (rfReviewSet === 'filtered' ? 'Screened' : 'Raw')}
                            color={loadedSavedReviewFilterSet ? 'text-sky-300' : (rfReviewSet === 'filtered' ? 'text-emerald-300' : 'text-blue-300')}
                        />
                        <StatCard label="Avg RF pLDDT" value={formatMetric(overviewStats.avgPlddt, 1)} color="text-blue-400" />
                        <StatCard label="Avg Epi Cts" value={formatMetric(overviewStats.avgEpitopeContacts, 1)} color="text-lime-400" />
                        <StatCard label="Avg Tgt Cts" value={formatMetric(overviewStats.avgTargetContacts, 1)} color="text-emerald-400" />
                        <StatCard label="Avg Epi Dist" value={overviewStats.avgEpitopeDistance != null ? `${overviewStats.avgEpitopeDistance.toFixed(1)} Å` : '—'} color="text-amber-300" />
                        <StatCard label="Avg Tgt Dist" value={overviewStats.avgTargetDistance != null ? `${overviewStats.avgTargetDistance.toFixed(1)} Å` : '—'} color="text-cyan-300" />
                        <StatCard label="Avg Hotspot Cov" value={formatMetric(overviewStats.avgHotspotCoverage, 1)} color="text-violet-300" />
                    </>
                ) : selectedDesignSupportsPpiFlowAnalysis ? (
                    <>
                        <StatCard label="Total Outputs" value={overviewStats.total.toLocaleString()} />
                        <StatCard label="Source Backbones" value={overviewStats.ppiflowUniqueSources ?? 0} color="text-cyan-300" />
                        <StatCard label="Avg ΔIface" value={formatMetric(overviewStats.avgPpiflowDeltaInterface, 2)} color="text-fuchsia-300" />
                        <StatCard label="Improved" value={overviewStats.ppiflowImproved ?? 0} subtitle="ΔIface < 0" color="text-emerald-300" />
                        <StatCard label="Avg RMSD" value={overviewStats.avgPpiflowRmsd != null ? `${overviewStats.avgPpiflowRmsd.toFixed(2)} Å` : '—'} color="text-cyan-300" />
                        <StatCard label="Avg Seq ID" value={formatMetric(overviewStats.avgPpiflowSeqIdentity, 2)} color="text-slate-200" />
                        <StatCard label="Zero CA Clash" value={overviewStats.ppiflowZeroClash ?? 0} color="text-emerald-300" />
                        <StatCard label="Avg Anchors" value={formatMetric(overviewStats.avgPpiflowAnchors, 1)} color="text-amber-300" />
                    </>
                ) : (
                    <>
                        <StatCard label="Total Designs" value={overviewStats.total.toLocaleString()} />
                        <StatCard label="Favorites" value={overviewStats.favorites} color="text-yellow-400" />
                        <StatCard label="Avg pLDDT" value={formatMetric(overviewStats.avgPlddt, 1)} color="text-blue-400" />
                        {tableReviewCapabilities.interface ? (
                            <>
                                <StatCard label="Avg iPTM" value={formatMetric(overviewStats.avgIptm, 2)} color="text-fuchsia-300" />
                                <StatCard label="Avg ipSAE" value={formatMetric(overviewStats.avgIpsae, 3)} color="text-cyan-300" />
                                <StatCard label="Avg pTM" value={formatMetric(overviewStats.avgPtm, 2)} color="text-violet-400" />
                                <StatCard label="Avg PAE" value={formatMetric(overviewStats.avgPae, 1)} color="text-amber-300" />
                                {tableReviewCapabilities.antibody && (
                                    <>
                                        <StatCard label="Avg Contacts" value={formatMetric(overviewStats.avgEpitopeContacts, 1)} color="text-lime-400" />
                                        <StatCard label="High Contacts" value={overviewStats.highContacts} subtitle="≥5 epitope" color="text-lime-400" />
                                    </>
                                )}
                            </>
                        ) : tableReviewCapabilities.antibody ? (
                            <>
                                <StatCard label="Avg pSCE" value={formatMetric(overviewStats.avgPsce, 2)} subtitle="FAMPNN" color="text-cyan-400" />
                                <StatCard label="Avg Affinity" value={formatMetric(overviewStats.avgAffinity, 2)} color="text-emerald-400" />
                                <StatCard label="Avg Binder %" value={overviewStats.avgBinderProb ? (overviewStats.avgBinderProb * 100).toFixed(0) + '%' : '—'} color="text-emerald-400" />
                                <StatCard label="Avg Contacts" value={formatMetric(overviewStats.avgEpitopeContacts, 1)} color="text-lime-400" />
                            </>
                        ) : tableReviewCapabilities.sequenceDesign ? (
                            <StatCard label="Avg pSCE" value={formatMetric(overviewStats.avgPsce, 2)} subtitle="Sequence design" color="text-cyan-400" />
                        ) : (
                            <StatCard label="Avg pTM" value={formatMetric(overviewStats.avgPtm, 2)} color="text-violet-400" />
                        )}
                        {overviewStats.annotatedWithFrustration > 0 && (
                            <>
                                <StatCard label="Avg High Frust" value={formatMetric(overviewStats.avgFrustrationHigh, 1)} color="text-red-400" />
                                <StatCard label="Avg % High Frust" value={overviewStats.avgFrustrationPctHigh != null ? `${overviewStats.avgFrustrationPctHigh.toFixed(1)}%` : '—'} color="text-orange-400" />
                            </>
                        )}
                    </>
                )}
            </div>
            {usingReviewRepresentativeFallback && (
                <div className="rounded-lg border border-cyan-500/20 bg-cyan-500/5 px-3 py-2 text-xs text-cyan-100">
                    Detailed review rows have not been materialized yet for this paused RF stage, so the overview is currently derived from backbone-family representatives and gate metadata instead of persisted design rows.
                </div>
            )}

            <div className="bg-gradient-to-br from-slate-800/60 to-slate-900/60 rounded-xl p-5 border border-slate-700/50">
                {selectedDesignSupportsAntibodyAnalysis && isPostRFantibodyReview ? (
                    <>
                        <h3 className="text-sm font-semibold text-slate-300 mb-4 flex items-center gap-2">
                            <span>🧭</span>
                            Workflow Screening Summary
                            <span className="text-xs text-slate-500 font-normal">(persisted RFA screen outputs)</span>
                        </h3>
                        <div className="grid grid-cols-4 gap-3">
                            <div className="bg-emerald-500/20 rounded-lg p-3 text-center border border-emerald-500/30">
                                <div className="text-2xl font-bold text-emerald-300">{overviewStats.screenPassed}</div>
                                <div className="text-xs text-emerald-400 font-medium">Passed Screen</div>
                                <div className="text-[10px] text-slate-500">workflow-filtered keepers</div>
                            </div>
                            <div className="bg-amber-500/20 rounded-lg p-3 text-center border border-amber-500/30">
                                <div className="text-2xl font-bold text-amber-300">{overviewStats.screenFailed}</div>
                                <div className="text-xs text-amber-400 font-medium">Filtered Out</div>
                                <div className="text-[10px] text-slate-500">persisted workflow rejects</div>
                            </div>
                            <div className="bg-cyan-500/20 rounded-lg p-3 text-center border border-cyan-500/30">
                                <div className="text-2xl font-bold text-cyan-300">{overviewStats.highContacts}</div>
                                <div className="text-xs text-cyan-400 font-medium">High Epi Contact</div>
                                <div className="text-[10px] text-slate-500">≥5 epitope contacts</div>
                            </div>
                            <div className="bg-violet-500/20 rounded-lg p-3 text-center border border-violet-500/30">
                                <div className="text-2xl font-bold text-violet-300">{overviewStats.topScreeningReasons.length}</div>
                                <div className="text-xs text-violet-400 font-medium">Tracked Reasons</div>
                                <div className="text-[10px] text-slate-500">distinct screening labels</div>
                            </div>
                        </div>
                        {overviewStats.topScreeningReasons.length > 0 && (
                            <div className="mt-3 grid gap-2 md:grid-cols-2">
                                {overviewStats.topScreeningReasons.map(([reason, count]) => (
                                    <div key={reason} className="flex items-center justify-between rounded-lg border border-slate-700/50 bg-slate-900/50 px-3 py-2 text-xs">
                                        <span className="truncate text-slate-300">{reason}</span>
                                        <span className="font-mono text-slate-400">{count}</span>
                                    </div>
                                ))}
                            </div>
                        )}
                    </>
                ) : preferredAnalysisLens === 'fampnn' ? (
                    <>
                        <h3 className="text-sm font-semibold text-slate-300 mb-4 flex items-center gap-2">
                            <span>🧬</span>
                            FA-MPNN pSCE Distribution
                            <span className="text-xs text-slate-500 font-normal">(average vs worst residue)</span>
                        </h3>
                        <div className="space-y-4">
                            <div>
                                <div className="mb-2 text-[10px] font-semibold uppercase tracking-wider text-slate-500">Average pSCE</div>
                                <div className="grid grid-cols-4 gap-3">
                                    <div className="bg-emerald-500/20 rounded-lg p-3 text-center border border-emerald-500/30">
                                        <div className="text-2xl font-bold text-emerald-300">{overviewStats.psceExcellent ?? 0}</div>
                                        <div className="text-xs text-emerald-400 font-medium">Excellent</div>
                                        <div className="text-[10px] text-slate-500">≤ 0.90</div>
                                    </div>
                                    <div className="bg-cyan-500/20 rounded-lg p-3 text-center border border-cyan-500/30">
                                        <div className="text-2xl font-bold text-cyan-300">{overviewStats.psceGood ?? 0}</div>
                                        <div className="text-xs text-cyan-400 font-medium">Good</div>
                                        <div className="text-[10px] text-slate-500">0.90 - 1.20</div>
                                    </div>
                                    <div className="bg-amber-500/20 rounded-lg p-3 text-center border border-amber-500/30">
                                        <div className="text-2xl font-bold text-amber-300">{overviewStats.psceModerate ?? 0}</div>
                                        <div className="text-xs text-amber-400 font-medium">Moderate</div>
                                        <div className="text-[10px] text-slate-500">1.20 - 1.60</div>
                                    </div>
                                    <div className="bg-rose-500/20 rounded-lg p-3 text-center border border-rose-500/30">
                                        <div className="text-2xl font-bold text-rose-300">{overviewStats.psceReview ?? 0}</div>
                                        <div className="text-xs text-rose-400 font-medium">Review</div>
                                        <div className="text-[10px] text-slate-500">&gt; 1.60</div>
                                    </div>
                                </div>
                            </div>
                            <div>
                                <div className="mb-2 text-[10px] font-semibold uppercase tracking-wider text-slate-500">Worst Residue pSCE</div>
                                <div className="grid grid-cols-4 gap-3">
                                    <div className="bg-emerald-500/20 rounded-lg p-3 text-center border border-emerald-500/30">
                                        <div className="text-2xl font-bold text-emerald-300">{overviewStats.worstPsceClean ?? 0}</div>
                                        <div className="text-xs text-emerald-400 font-medium">Clean</div>
                                        <div className="text-[10px] text-slate-500">≤ 1.60</div>
                                    </div>
                                    <div className="bg-cyan-500/20 rounded-lg p-3 text-center border border-cyan-500/30">
                                        <div className="text-2xl font-bold text-cyan-300">{overviewStats.worstPsceWatch ?? 0}</div>
                                        <div className="text-xs text-cyan-400 font-medium">Watch</div>
                                        <div className="text-[10px] text-slate-500">1.60 - 2.40</div>
                                    </div>
                                    <div className="bg-amber-500/20 rounded-lg p-3 text-center border border-amber-500/30">
                                        <div className="text-2xl font-bold text-amber-300">{overviewStats.worstPsceOutlier ?? 0}</div>
                                        <div className="text-xs text-amber-400 font-medium">Outlier</div>
                                        <div className="text-[10px] text-slate-500">2.40 - 3.00</div>
                                    </div>
                                    <div className="bg-rose-500/20 rounded-lg p-3 text-center border border-rose-500/30">
                                        <div className="text-2xl font-bold text-rose-300">{overviewStats.worstPsceSevere ?? 0}</div>
                                        <div className="text-xs text-rose-400 font-medium">Severe</div>
                                        <div className="text-[10px] text-slate-500">&gt; 3.00</div>
                                    </div>
                                </div>
                            </div>
                        </div>
                        <div className="mt-3 text-xs text-slate-500 flex items-center gap-3">
                            <span>Average pSCE captures overall sidechain confidence; worst-residue pSCE surfaces local outliers. Lower is better for both.</span>
                        </div>
                    </>
                ) : selectedDesignSupportsPpiFlowAnalysis ? (
                    <>
                        <h3 className="text-sm font-semibold text-slate-300 mb-4 flex items-center gap-2">
                            <span>🌀</span>
                            PPIFlow Refinement Summary
                            <span className="text-xs text-slate-500 font-normal">(refined outputs in the current set)</span>
                        </h3>
                        <div className="grid grid-cols-4 gap-3">
                            <div className="bg-emerald-500/20 rounded-lg p-3 text-center border border-emerald-500/30">
                                <div className="text-2xl font-bold text-emerald-300">{overviewStats.ppiflowImproved ?? 0}</div>
                                <div className="text-xs text-emerald-400 font-medium">Improved</div>
                                <div className="text-[10px] text-slate-500">ΔIface &lt; 0</div>
                            </div>
                            <div className="bg-blue-500/20 rounded-lg p-3 text-center border border-blue-500/30">
                                <div className="text-2xl font-bold text-blue-300">{overviewStats.ppiflowLowDrift ?? 0}</div>
                                <div className="text-xs text-blue-400 font-medium">Low Drift</div>
                                <div className="text-[10px] text-slate-500">RMSD ≤ 1.0 Å</div>
                            </div>
                            <div className="bg-cyan-500/20 rounded-lg p-3 text-center border border-cyan-500/30">
                                <div className="text-2xl font-bold text-cyan-300">{overviewStats.ppiflowZeroClash ?? 0}</div>
                                <div className="text-xs text-cyan-400 font-medium">Zero CA Clash</div>
                                <div className="text-[10px] text-slate-500">clean local geometry</div>
                            </div>
                            <div className="bg-rose-500/20 rounded-lg p-3 text-center border border-rose-500/30">
                                <div className="text-2xl font-bold text-rose-300">{overviewStats.ppiflowDegraded ?? 0}</div>
                                <div className="text-xs text-rose-400 font-medium">Strong Loss</div>
                                <div className="text-[10px] text-slate-500">ΔIface &gt; 25</div>
                            </div>
                        </div>
                        <div className="mt-3 text-xs text-slate-500 flex items-center gap-3">
                            <span>Lower ΔIface is better. Use RMSD and CA clash to separate local refinement from bad backbone drift.</span>
                        </div>
                    </>
                ) : (tableReviewCapabilities.antibody || tableReviewCapabilities.interface) ? (
                    <>
                        <h3 className="text-sm font-semibold text-slate-300 mb-4 flex items-center gap-2">
                            <span>🔗</span>
                            Binding Quality Distribution
                            <span className="text-xs text-slate-500 font-normal">(based on {overviewStats.bindingMetricLabel})</span>
                        </h3>
                        <div className="grid grid-cols-4 gap-3">
                            <div className="bg-emerald-500/20 rounded-lg p-3 text-center border border-emerald-500/30">
                                <div className="text-2xl font-bold text-emerald-300">{overviewStats.tierA}</div>
                                <div className="text-xs text-emerald-400 font-medium">Tier A</div>
                                <div className="text-[10px] text-slate-500">Excellent</div>
                            </div>
                            <div className="bg-blue-500/20 rounded-lg p-3 text-center border border-blue-500/30">
                                <div className="text-2xl font-bold text-blue-300">{overviewStats.tierB}</div>
                                <div className="text-xs text-blue-400 font-medium">Tier B</div>
                                <div className="text-[10px] text-slate-500">Good</div>
                            </div>
                            <div className="bg-amber-500/20 rounded-lg p-3 text-center border border-amber-500/30">
                                <div className="text-2xl font-bold text-amber-300">{overviewStats.tierC}</div>
                                <div className="text-xs text-amber-400 font-medium">Tier C</div>
                                <div className="text-[10px] text-slate-500">Moderate</div>
                            </div>
                            <div className="bg-red-500/20 rounded-lg p-3 text-center border border-red-500/30">
                                <div className="text-2xl font-bold text-red-300">{overviewStats.tierD}</div>
                                <div className="text-xs text-red-400 font-medium">Tier D</div>
                                <div className="text-[10px] text-slate-500">Low</div>
                            </div>
                        </div>
                        <div className="mt-3 text-xs text-slate-500 flex items-center gap-3">
                            <span>{overviewStats.bindingMetricThresholds}</span>
                            <span className="text-amber-500/80">{overviewStats.bindingMetricDetail}</span>
                        </div>
                    </>
                ) : (
                    <div className="text-sm text-slate-400">
                        Binding-quality tiers are not applicable to this review profile.
                    </div>
                )}
            </div>
            {pageSize !== 0 && totalDesigns > designs.length && (
                <div className="rounded-lg border border-amber-500/20 bg-amber-500/5 px-3 py-2 text-xs text-amber-100">
                    Overview cards and distributions are computed from the currently loaded page of {designs.length} designs, not the full {totalDesigns.toLocaleString()}-design set. Use the page controls to inspect other results or choose a larger page (up to 500).
                </div>
            )}
        </>
    );
}
