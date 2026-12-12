import ChainDetailsPanel from '../../components/ChainDetailsPanel';
import { toggleDesignFavorite, type ChainMetric, type Design, type Job, type RfScreeningScope } from '../../lib/api';
import type { resolveStructureViewerLayout } from '../../components/structureViewerLayout.js';
import { DesignabilitySidebarCard } from './DesignabilitySidebarCard';
import { formatMetricValue, RF_SCOPE_LABELS } from './helpers';
import { SectionButtons } from './SectionButtons';
import type { StructureSelection } from './types';
import type { useStructureViewerData } from './useStructureViewerData';

interface AnalyticsSidebarProps {
    viewerLayout: ReturnType<typeof resolveStructureViewerLayout>;
    selectedDesign: Design | null | undefined;
    activeJob: Job | null | undefined;
    antibodySelections?: StructureSelection[];
    setRfMetricScope?: (scope: RfScreeningScope) => void;
    onClose: () => void;
    data: ReturnType<typeof useStructureViewerData>;
}

export function AnalyticsSidebar({
    viewerLayout,
    selectedDesign,
    activeJob,
    antibodySelections,
    setRfMetricScope,
    onClose,
    data,
}: AnalyticsSidebarProps) {
    const analyticsSidebarSpacingClass = viewerLayout.isStacked ? 'space-y-3' : 'space-y-4';
    const analyticsSidebarWidthClass = viewerLayout.isStacked ? 'w-full min-w-0' : 'flex-1 min-w-[280px] max-w-[400px]';
    const analyticsPanelPaddingClass = viewerLayout.isStacked ? 'p-3' : 'p-4';
    const analyticsSectionGridClass = viewerLayout.isStacked ? 'grid grid-cols-2 gap-2' : 'grid grid-cols-2 gap-3';
    const analyticsStatCardClass = viewerLayout.isStacked
        ? 'rounded-lg bg-slate-900/50 px-2.5 py-2.5 text-center'
        : 'rounded-lg bg-slate-900/50 px-3 py-3 text-center';
    const analyticsHeadlineMetricClass = viewerLayout.isStacked ? 'text-xl font-bold' : 'text-2xl font-bold';
    const analyticsSecondaryValueClass = viewerLayout.isStacked ? 'text-base font-semibold' : 'text-lg font-semibold';

    return (
        <div
            data-structure-viewer-analytics-layout={viewerLayout.isStacked ? 'stacked' : 'sidebar'}
            className={`${analyticsSidebarWidthClass} ${analyticsSidebarSpacingClass}`}
        >
            <div className="flex justify-end">
                <button
                    type="button"
                    aria-label="Close analytics panel"
                    onClick={onClose}
                    className="rounded-lg border border-slate-700/70 bg-slate-900/50 px-2.5 py-1 text-[10px] font-semibold uppercase tracking-wider text-slate-400 transition-colors hover:border-slate-500 hover:text-white"
                    title="Close analytics panel"
                >
                    Close Analytics
                </button>
            </div>

            {selectedDesign && (
                <div className={`bg-slate-800/50 rounded-lg border border-slate-700/50 ${analyticsPanelPaddingClass}`}>
                    <h3 className="font-medium text-white truncate mb-2">{selectedDesign.name}</h3>
                    <div className="text-xs text-slate-400 flex items-center gap-2 flex-wrap">
                        {activeJob?.model_id} • {new Date(selectedDesign.created_at).toLocaleDateString()}
                        {data.designOrigin && (
                            <span className="px-1.5 py-0.5 rounded bg-slate-700/70 border border-slate-600/60 text-[10px] uppercase tracking-wider text-slate-300">
                                {data.designOrigin}
                            </span>
                        )}
                    </div>
                </div>
            )}

            {selectedDesign && (
                <div className={`rounded-lg border ${analyticsPanelPaddingClass} ${data.focusedMetricSection === 'summary' ? 'border-blue-500/40 bg-blue-500/5' : 'border-slate-700/50 bg-slate-800/50'}`}>
                    <div className="mb-3 flex items-center justify-between gap-3">
                        <div>
                            <h4 className="text-xs font-semibold text-slate-300 uppercase tracking-wider">Summary</h4>
                            <div className="mt-1 text-[11px] text-slate-500">{data.metricSectionTitle}</div>
                        </div>
                        <div className="rounded border border-slate-700/70 bg-slate-900/60 px-2 py-1 text-[10px] uppercase tracking-wider text-slate-400">
                            Headline metrics
                        </div>
                    </div>
                    {data.stageGuidance && (
                        <div className="mb-3 rounded-lg border border-slate-700/70 bg-slate-900/60 px-3 py-2 text-[11px] leading-5 text-slate-300">
                            {data.stageGuidance}
                        </div>
                    )}
                    <SectionButtons
                        viewerSections={data.viewerSections}
                        quickViewById={data.quickViewById}
                        isQuickViewActive={data.isQuickViewActive}
                        applyQuickView={data.applyQuickView}
                        compact={viewerLayout.isStacked}
                    />
                    {data.designLens === 'rfantibody' && setRfMetricScope && (
                        <div className="mb-3 flex flex-wrap items-center justify-between gap-2 rounded-lg border border-violet-500/20 bg-violet-500/5 px-3 py-2">
                            <div className="text-[10px] uppercase tracking-wider text-violet-200">RF Lens</div>
                            <div className="inline-flex rounded-md border border-slate-700/70 bg-slate-950/60 p-1">
                                {(['cdr_loops', 'whole_antibody'] as RfScreeningScope[]).map((scope) => (
                                    <button
                                        key={scope}
                                        type="button"
                                        onClick={() => setRfMetricScope(scope)}
                                        className={`rounded px-2 py-1 text-[10px] transition-colors ${data.effectiveRfMetricScope === scope ? 'bg-violet-500/20 text-violet-100' : 'text-slate-400 hover:text-slate-200'}`}
                                    >
                                        {RF_SCOPE_LABELS[scope].short}
                                    </button>
                                ))}
                            </div>
                        </div>
                    )}
                    <div className={analyticsSectionGridClass}>
                        {data.structureMetricCards.map((metric) => (
                            <div key={metric.label} className="bg-slate-900/50 rounded-lg p-3 text-center">
                                <div className={`${analyticsHeadlineMetricClass} ${metric.accentClass}`}>{metric.value}</div>
                                <div className="text-xs text-slate-500 mt-1">{metric.label}</div>
                            </div>
                        ))}
                    </div>
                    {data.designLens === 'rfantibody' && data.rfLoopEntries.length > 0 && (
                        <div className="mt-3 space-y-2">
                            <div className="text-[10px] font-semibold uppercase tracking-wider text-slate-500">Loop Triage</div>
                            <div className="grid grid-cols-1 gap-2">
                                {data.rfLoopEntries.map(({ loopId, metrics }) => (
                                    <div key={loopId} className={`rounded border px-3 py-2 text-xs ${metrics.redesign_candidate ? 'border-amber-500/30 bg-amber-500/10 text-amber-100' : 'border-slate-700/60 bg-slate-900/40 text-slate-300'}`}>
                                        <div className="flex items-center justify-between gap-2">
                                            <span className="font-semibold text-white">{loopId}</span>
                                            <span>{metrics.screening_status || metrics.screening_note || 'ok'}</span>
                                        </div>
                                        <div className="mt-1 text-slate-400">
                                            {metrics.epitope_contact_count ?? '—'} epi cts • {metrics.target_contact_count ?? '—'} tgt cts • {metrics.target_min_distance != null ? `${metrics.target_min_distance.toFixed(1)} A` : '—'}
                                        </div>
                                        {metrics.screening_note && metrics.screening_note !== metrics.screening_status && (
                                            <div className="mt-1 text-[10px] text-slate-500">{metrics.screening_note}</div>
                                        )}
                                        {metrics.redesign_candidate && (
                                            <div className="mt-1 text-[10px] text-amber-200">Flagged for redesign triage.</div>
                                        )}
                                    </div>
                                ))}
                            </div>
                        </div>
                    )}
                </div>
            )}

            {selectedDesign && (
                <div className={`rounded-lg border ${analyticsPanelPaddingClass} ${data.focusedMetricSection === 'confidence' ? 'border-blue-500/40 bg-blue-500/5' : 'border-slate-700/50 bg-slate-800/50'}`}>
                    <div className="mb-3 flex items-center justify-between gap-3">
                        <div>
                            <h4 className="text-xs font-semibold text-slate-300 uppercase tracking-wider">Confidence</h4>
                            <div className="mt-1 text-[11px] text-slate-500">{data.confidenceSemantics.profileTitle} and chain-level residue coverage</div>
                        </div>
                        <div className="rounded border border-slate-700/70 bg-slate-900/60 px-2 py-1 text-[10px] uppercase tracking-wider text-slate-400">
                            {data.hasResidueConfidence ? 'Ready' : data.chainMetricsStatusCopy}
                        </div>
                    </div>
                    <div className={analyticsSectionGridClass}>
                        <div className={analyticsStatCardClass}>
                            <div className={`${analyticsSecondaryValueClass} text-white`}>{data.confidenceResidueCount || '—'}</div>
                            <div className="mt-1 text-[10px] uppercase tracking-wider text-slate-500">Residue Values</div>
                        </div>
                        <div className={analyticsStatCardClass}>
                            <div className={`${analyticsSecondaryValueClass} text-cyan-200`}>{data.chainMetricChainCount || '—'}</div>
                            <div className="mt-1 text-[10px] uppercase tracking-wider text-slate-500">Chains With Metrics</div>
                        </div>
                    </div>
                    <div className="mt-3 space-y-3 border-t border-slate-700/50 pt-3">
                        <div className="flex items-center justify-between gap-3">
                            <div>
                                <div className="text-xs font-semibold uppercase tracking-wider text-slate-500">Chain Metrics</div>
                                <div className="mt-1 text-sm text-slate-400">{data.chainMetricsStatusCopy}</div>
                            </div>
                            <button
                                type="button"
                                onClick={data.onRunChainMetrics}
                                disabled={!data.onRunChainMetrics || data.chainMetricsBusy}
                                className={`rounded border px-2 py-1 text-[10px] font-semibold uppercase tracking-wider transition-colors ${data.chainMetricsBusy ? 'cursor-wait border-slate-700 bg-slate-800 text-slate-500' : 'border-emerald-500/40 bg-emerald-500/10 text-emerald-300 hover:bg-emerald-500/20'}`}
                            >
                                {data.chainMetricsBusy ? 'Running…' : data.chainMetricChainCount ? 'Refresh' : 'Run'}
                            </button>
                        </div>
                        {data.chainMetricsRun?.error_message && (
                            <div className="text-xs text-rose-300">Last chain-metrics error: {data.chainMetricsRun.error_message}</div>
                        )}
                        <div className="rounded border border-slate-700/60 bg-slate-900/40 px-3 py-2 text-xs text-slate-400">
                            {data.hasResidueConfidence ? data.confidenceOverlayReadyCopy : 'Residue-level confidence will light up here once residue metrics or chain metrics are available for this design.'}
                        </div>
                        {antibodySelections?.length ? (
                            <div className="text-xs text-violet-200">CDR overlay is available for this design.</div>
                        ) : null}
                    </div>
                </div>
            )}

            {selectedDesign && (
                <div className={`rounded-lg border ${analyticsPanelPaddingClass} ${data.focusedMetricSection === 'interface' ? 'border-blue-500/40 bg-blue-500/5' : 'border-slate-700/50 bg-slate-800/50'}`}>
                    <div className="mb-3 flex items-center justify-between gap-3">
                        <div>
                            <h4 className="text-xs font-semibold text-slate-300 uppercase tracking-wider">Interface</h4>
                            <div className="mt-1 text-[11px] text-slate-500">ipSAE, chain-pair agreement, and interface-specific confidence</div>
                        </div>
                        <div className="rounded border border-slate-700/70 bg-slate-900/60 px-2 py-1 text-[10px] uppercase tracking-wider text-slate-400">
                            {data.ipsaeInterfaceStatusCopy}
                        </div>
                    </div>
                    <div className={analyticsSectionGridClass}>
                        <div className={analyticsStatCardClass}>
                            <div className={`${analyticsSecondaryValueClass} text-amber-200`}>{formatMetricValue(data.ipsaeInterface?.ipsae ?? selectedDesign.ipsae ?? null, 3)}</div>
                            <div className="mt-1 text-[10px] uppercase tracking-wider text-slate-500">Interface ipSAE</div>
                        </div>
                        <div className={analyticsStatCardClass}>
                            <div className={`${analyticsSecondaryValueClass} text-cyan-200`}>{data.chainPairIptmChainCount || data.interfacePairScoreCount || '—'}</div>
                            <div className="mt-1 text-[10px] uppercase tracking-wider text-slate-500">Interface Pairs</div>
                        </div>
                    </div>
                    <div className="mt-3 space-y-3 border-t border-slate-700/50 pt-3">
                        <div className="flex items-center justify-between gap-3">
                            <div>
                                <div className="text-xs font-semibold uppercase tracking-wider text-slate-500">Interface ipSAE</div>
                                <div className="mt-1 text-sm text-slate-400">{data.ipsaeInterfaceStatusCopy}</div>
                            </div>
                            <button
                                type="button"
                                onClick={data.onRunIpsaeInterface}
                                disabled={!data.onRunIpsaeInterface || data.ipsaeInterfaceBusy}
                                className={`rounded border px-2 py-1 text-[10px] font-semibold uppercase tracking-wider transition-colors ${data.ipsaeInterfaceBusy ? 'cursor-wait border-slate-700 bg-slate-800 text-slate-500' : 'border-amber-500/40 bg-amber-500/10 text-amber-300 hover:bg-amber-500/20'}`}
                            >
                                {data.ipsaeInterfaceBusy ? 'Running…' : data.hasIpsaeInterface ? 'Refresh' : 'Run'}
                            </button>
                        </div>
                        {data.ipsaeInterfaceRun?.error_message && (
                            <div className="text-xs text-rose-300">Last interface-ipSAE error: {data.ipsaeInterfaceRun.error_message}</div>
                        )}
                        <div className="rounded border border-slate-700/60 bg-slate-900/40 px-3 py-2 text-xs text-slate-400">
                            {(data.chainPairIptmLoading || data.hasChainPairIptm)
                                ? (data.chainPairIptmLoading ? 'Loading chain-pair iPTM matrix…' : `Chain-pair iPTM matrix ready for ${data.chainPairIptmChainCount} chains.`)
                                : 'Run interface analysis to populate pairwise interface confidence and chain-pair agreement.'}
                        </div>
                    </div>
                </div>
            )}

            <div className={`rounded-lg border ${analyticsPanelPaddingClass} ${data.focusedMetricSection === 'geometry' ? 'border-blue-500/40 bg-blue-500/5' : 'border-slate-700/50 bg-slate-800/50'}`}>
                <div className="mb-3 flex items-center justify-between gap-3">
                    <div>
                        <h4 className="text-xs font-semibold text-slate-300 uppercase tracking-wider">Geometry</h4>
                        <div className="mt-1 text-[11px] text-slate-500">Structure summary, PAE, and contact topology</div>
                    </div>
                    <div className="flex items-center gap-2">
                        <span className={`text-[10px] uppercase tracking-wider ${data.structureAnalysisStatus === 'completed' ? 'text-emerald-300' : data.structureAnalysisStatus === 'failed' ? 'text-rose-300' : 'text-slate-500'}`}>
                            {data.structureAnalysisStatusCopy}
                        </span>
                        <button
                            type="button"
                            onClick={data.onRunStructureAnalysis}
                            disabled={!data.onRunStructureAnalysis || !!data.structureAnalysisBusy}
                            className={`rounded border px-2 py-1 text-[10px] font-semibold uppercase tracking-wider transition-colors ${data.structureAnalysisBusy ? 'cursor-wait border-slate-700 bg-slate-800 text-slate-500' : 'border-cyan-500/40 bg-cyan-500/10 text-cyan-300 hover:bg-cyan-500/20'}`}
                        >
                            {data.structureAnalysisBusy ? 'Running…' : data.structureAnalysis ? 'Refresh' : 'Run'}
                        </button>
                    </div>
                </div>
                {data.structureAnalysis ? (
                    <div className="space-y-2 text-sm">
                        <div className="flex justify-between"><span className="text-slate-500">Total Residues</span><span className="text-white font-mono">{data.structureAnalysis.residue_count}</span></div>
                        <div className="flex justify-between"><span className="text-slate-500">Chains</span><span className="text-white font-mono">{data.structureAnalysis.chain_ids?.length ?? 0}</span></div>
                        {data.structureAnalysis.secondary_structure && (
                            <>
                                <div className="flex justify-between"><span className="text-slate-500">α-Helix</span><span className="text-accent-secondary font-mono">{data.structureAnalysis.secondary_structure.helix?.toFixed(0)}%</span></div>
                                <div className="flex justify-between"><span className="text-slate-500">β-Sheet</span><span className="text-yellow-400 font-mono">{data.structureAnalysis.secondary_structure.sheet?.toFixed(0)}%</span></div>
                            </>
                        )}
                    </div>
                ) : (
                    <div className="text-sm text-slate-500">
                        Structure summary is now on-demand and persisted. Run it once for this design to cache the result.
                        {data.structureAnalysisRun?.error_message && <div className="mt-2 text-xs text-rose-300">Last error: {data.structureAnalysisRun.error_message}</div>}
                    </div>
                )}
                <div className="mt-4 space-y-3 border-t border-slate-700/50 pt-3">
                    <div className="flex items-center justify-between gap-3">
                        <div><div className="text-xs font-semibold uppercase tracking-wider text-slate-500">PAE Matrix</div><div className="mt-1 text-sm text-slate-400">{data.paeStatusCopy}</div></div>
                        <button type="button" hidden={Boolean(data.nativeDocument)} onClick={data.onRunPaeMatrix} disabled={!data.onRunPaeMatrix || data.paeBusy} className={`rounded border px-2 py-1 text-[10px] font-semibold uppercase tracking-wider transition-colors ${data.paeBusy ? 'cursor-wait border-slate-700 bg-slate-800 text-slate-500' : 'border-fuchsia-500/40 bg-fuchsia-500/10 text-fuchsia-300 hover:bg-fuchsia-500/20'}`}>{data.paeBusy ? 'Running…' : data.paeMatrix ? 'Refresh' : 'Run'}</button>
                    </div>
                    {data.paeRun?.error_message && <div className="text-xs text-rose-300">Last PAE error: {data.paeRun.error_message}</div>}
                    <div className="flex items-center justify-between gap-3">
                        <div><div className="text-xs font-semibold uppercase tracking-wider text-slate-500">Contact Map</div><div className="mt-1 text-sm text-slate-400">{data.contactMapStatusCopy}</div></div>
                        <button type="button" onClick={data.onRunContactMap} disabled={!data.onRunContactMap || data.contactMapBusy} className={`rounded border px-2 py-1 text-[10px] font-semibold uppercase tracking-wider transition-colors ${data.contactMapBusy ? 'cursor-wait border-slate-700 bg-slate-800 text-slate-500' : 'border-rose-500/40 bg-rose-500/10 text-rose-300 hover:bg-rose-500/20'}`}>{data.contactMapBusy ? 'Running…' : data.hasContactMap ? 'Refresh' : 'Run'}</button>
                    </div>
                    {data.contactMapRun?.error_message && <div className="text-xs text-rose-300">Last contact-map error: {data.contactMapRun.error_message}</div>}
                </div>
            </div>

            {selectedDesign && (data.requiresBoundMetrics || Object.keys(data.chainMetrics).length > 0) && (
                <ChainDetailsPanel
                    design={selectedDesign}
                    chainMetrics={data.chainMetrics as Record<string, ChainMetric> | null}
                    nativeMetric={data.requiresBoundMetrics ? data.nativeChains : undefined}
                />
            )}

            {selectedDesign && data.hasDesignabilitySection && (
                <DesignabilitySidebarCard
                    selectedDesign={selectedDesign}
                    analyticsPanelPaddingClass={analyticsPanelPaddingClass}
                    focused={data.focusedMetricSection === 'designability'}
                    designabilityStatusCopy={data.designabilityStatusCopy}
                    hasFampnnDesign={data.hasFampnnDesign}
                    hasFampnnPsceProfile={data.hasFampnnPsceProfile}
                    fampnnPsceStatusCopy={data.fampnnPsceStatusCopy}
                    fampnnPsceBusy={data.fampnnPsceBusy}
                    onRunFampnnPsceProfile={data.onRunFampnnPsceProfile}
                    fampnnPsceProfileRun={data.fampnnPsceProfileRun}
                    fampnnPscePlot={data.fampnnPscePlot}
                    selectedChain={data.selectedChain}
                    setSelectedChain={data.setSelectedChain}
                    fampnnPsceChainIds={data.fampnnPsceChainIds}
                    fampnnPsceChains={data.fampnnPsceChains}
                    fampnnPsceProfileValues={data.fampnnPsceProfileValues}
                    hasFrustrationSummary={data.hasFrustrationSummary}
                />
            )}

            {(selectedDesign as UntypedApiValue)?.cdr_h3 && (
                <div className="bg-slate-800/50 rounded-lg border border-slate-700/50 p-4">
                    <h4 className="text-xs font-semibold text-slate-400 uppercase tracking-wider mb-3">CDR Loops</h4>
                    <div className="space-y-2 font-mono text-xs">
                        {['H1', 'H2', 'H3', 'L1', 'L2', 'L3'].map((cdr) => {
                            const seq = (selectedDesign as UntypedApiValue)?.[`cdr_${cdr.toLowerCase()}`];
                            if (!seq) return null;
                            return (
                                <div key={cdr} className="flex justify-between gap-2">
                                    <span className="text-slate-500 font-bold">{cdr}</span>
                                    <span className="text-white truncate flex-1 text-right">{seq}</span>
                                    <span className="text-slate-600 w-6 text-right">{seq.length}</span>
                                </div>
                            );
                        })}
                    </div>
                </div>
            )}

            {selectedDesign && (
                <button
                    onClick={async () => {
                        await toggleDesignFavorite(selectedDesign.id, !selectedDesign.is_favorite);
                    }}
                    className={`w-full py-2 rounded-lg text-sm font-medium transition-colors ${selectedDesign.is_favorite
                        ? 'bg-yellow-500/20 text-yellow-400 border border-yellow-500/40'
                        : 'bg-slate-700 text-slate-300 hover:bg-slate-600'
                    }`}
                >
                    {selectedDesign.is_favorite ? '★ Favorited' : '☆ Add to Favorites'}
                </button>
            )}
        </div>
    );
}
