import type { Design, Job, RfScreeningScope } from '../../lib/api';
import type { resolveStructureViewerFullscreenAnalyticsLayout } from '../../components/structureViewerLayout.js';
import { RF_SCOPE_LABELS } from './helpers';
import { PaeOverlayCanvas, PlddtOverlayChart, PsceOverlayChart } from './OverlayCharts';
import { SectionButtons } from './SectionButtons';
import type { useStructureViewerData } from './useStructureViewerData';

interface FullscreenAnalyticsOverlayProps {
    fullscreenAnalyticsLayout: ReturnType<typeof resolveStructureViewerFullscreenAnalyticsLayout>;
    selectedDesign: Design | null | undefined;
    activeJob: Job | null | undefined;
    setRfMetricScope?: (scope: RfScreeningScope) => void;
    onMinimize: () => void;
    data: ReturnType<typeof useStructureViewerData>;
}

export function FullscreenAnalyticsOverlay({
    fullscreenAnalyticsLayout,
    selectedDesign,
    activeJob,
    setRfMetricScope,
    onMinimize,
    data,
}: FullscreenAnalyticsOverlayProps) {
    return (
        <div
            data-structure-viewer-fullscreen-analytics-layout={fullscreenAnalyticsLayout.mode}
            className={fullscreenAnalyticsLayout.panelClassName}
            style={{ maxHeight: fullscreenAnalyticsLayout.panelMaxHeight }}
        >
            <div className="flex shrink-0 border-b border-slate-700/50">
                <div className="flex min-w-0 flex-1">
                    {data.overlayTabs.map((tab) => (
                        <button
                            key={tab.id}
                            onClick={() => data.handleOverlayTabClick(tab.id)}
                            className={`min-w-0 flex-1 px-3 py-2 text-xs font-medium transition-colors ${data.overlayView === tab.id
                                ? 'bg-blue-500/20 text-blue-400 border-b-2 border-blue-400'
                                : 'text-slate-400 hover:text-white hover:bg-slate-800/50'
                            }`}
                        >
                            <span className="truncate">{tab.label}</span>
                        </button>
                    ))}
                </div>
                <button
                    type="button"
                    aria-label="Minimize analytics panel"
                    onClick={onMinimize}
                    className="border-l border-slate-700/50 px-3 py-2 text-xs font-semibold text-slate-300 transition-colors hover:bg-slate-800/70 hover:text-white"
                    title="Minimize analytics panel"
                >
                    —
                </button>
            </div>

            <div className={fullscreenAnalyticsLayout.contentClassName}>
                {data.overlayView === 'metrics' && (
                    <div className="space-y-3">
                        {selectedDesign && (
                            <div>
                                <h3 className="font-medium text-white/90 truncate text-sm">{selectedDesign.name}</h3>
                                <div className="text-xs text-slate-400/80 flex items-center gap-2 flex-wrap">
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
                            <>
                                {data.stageGuidance && (
                                    <div className="rounded border border-slate-700/70 bg-slate-900/60 px-2 py-2 text-[11px] leading-5 text-slate-300">
                                        {data.stageGuidance}
                                    </div>
                                )}
                                <SectionButtons
                                    viewerSections={data.viewerSections}
                                    quickViewById={data.quickViewById}
                                    isQuickViewActive={data.isQuickViewActive}
                                    applyQuickView={data.applyQuickView}
                                    compact
                                />
                                {data.designLens === 'rfantibody' && setRfMetricScope && (
                                    <div className="flex flex-wrap items-center justify-between gap-2 rounded border border-violet-500/20 bg-violet-500/5 px-2 py-2">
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
                                <div className="text-[10px] font-semibold uppercase tracking-wider text-slate-500">
                                    {data.metricSectionTitle}
                                </div>
                                <div className="grid grid-cols-2 gap-2">
                                    {data.structureMetricCards.map((metric) => (
                                        <div key={metric.label} className="bg-slate-800/40 rounded p-2 text-center">
                                            <div className={`text-lg font-bold ${metric.accentClass}`}>{metric.value}</div>
                                            <div className="text-[10px] text-slate-500">{metric.label}</div>
                                        </div>
                                    ))}
                                </div>
                                {data.designLens === 'rfantibody' && data.rfLoopEntries.length > 0 && (
                                    <div className="space-y-2">
                                        <div className="text-[10px] font-semibold uppercase tracking-wider text-slate-500">Loop Triage</div>
                                        <div className="grid grid-cols-1 gap-2">
                                            {data.rfLoopEntries.map(({ loopId, metrics }) => (
                                                <div key={loopId} className={`rounded border px-2 py-2 text-[11px] ${metrics.redesign_candidate ? 'border-amber-500/30 bg-amber-500/10 text-amber-100' : 'border-slate-700/60 bg-slate-900/40 text-slate-300'}`}>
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
                            </>
                        )}

                        {data.structureAnalysis ? (
                            <div className="text-xs text-slate-400 space-y-1">
                                <div className="flex justify-between">
                                    <span>Residues</span>
                                    <span className="text-white font-mono">{data.structureAnalysis.residue_count}</span>
                                </div>
                                <div className="flex justify-between">
                                    <span>Chains</span>
                                    <span className="text-white font-mono">{data.structureAnalysis.chain_ids?.length ?? 0}</span>
                                </div>
                                {data.structureAnalysis.secondary_structure && (
                                    <div className="flex justify-between">
                                        <span>Secondary</span>
                                        <span>
                                            <span className="text-accent-secondary">α{data.structureAnalysis.secondary_structure.helix?.toFixed(0)}%</span>
                                            {' '}
                                            <span className="text-yellow-400">β{data.structureAnalysis.secondary_structure.sheet?.toFixed(0)}%</span>
                                        </span>
                                    </div>
                                )}
                            </div>
                        ) : (
                            <div className="rounded border border-slate-700/60 bg-slate-900/40 p-2 text-[11px] text-slate-400">
                                <div className="flex items-center justify-between gap-3">
                                    <div>
                                        <div className="font-semibold uppercase tracking-wider text-slate-500">Structure Analysis</div>
                                        <div className="mt-1">{data.structureAnalysisStatusCopy}</div>
                                    </div>
                                    <button
                                        type="button"
                                        onClick={data.onRunStructureAnalysis}
                                        disabled={!data.onRunStructureAnalysis || !!data.structureAnalysisBusy}
                                        className={`rounded border px-2 py-1 text-[10px] font-semibold uppercase tracking-wider transition-colors ${data.structureAnalysisBusy ? 'cursor-wait border-slate-700 bg-slate-800 text-slate-500' : 'border-cyan-500/40 bg-cyan-500/10 text-cyan-300 hover:bg-cyan-500/20'}`}
                                    >
                                        {data.structureAnalysisBusy ? 'Running…' : 'Run'}
                                    </button>
                                </div>
                                {data.structureAnalysisRun?.error_message && (
                                    <div className="mt-2 text-[10px] text-rose-300">Last error: {data.structureAnalysisRun.error_message}</div>
                                )}
                            </div>
                        )}

                        <div className="rounded border border-slate-700/60 bg-slate-900/30 p-2 text-[11px] text-slate-400">
                            <div className="text-[10px] font-semibold uppercase tracking-wider text-slate-500">Auxiliary Analyses</div>
                            <div className="mt-2 space-y-2">
                                <div className="flex items-center justify-between gap-3">
                                    <div><div className="text-slate-200">Chain Metrics</div><div className="text-[10px] text-slate-500">{data.chainMetricsStatusCopy}</div></div>
                                    <button type="button" onClick={data.onRunChainMetrics} disabled={!data.onRunChainMetrics || data.chainMetricsBusy} className={`rounded border px-2 py-1 text-[10px] font-semibold uppercase tracking-wider transition-colors ${data.chainMetricsBusy ? 'cursor-wait border-slate-700 bg-slate-800 text-slate-500' : 'border-emerald-500/40 bg-emerald-500/10 text-emerald-300 hover:bg-emerald-500/20'}`}>{data.chainMetricsBusy ? 'Running…' : Object.keys(data.chainMetrics).length ? 'Refresh' : 'Run'}</button>
                                </div>
                                {data.chainMetricsRun?.error_message && <div className="text-[10px] text-rose-300">Last chain-metrics error: {data.chainMetricsRun.error_message}</div>}
                                {data.designLens === 'fampnn' && (
                                    <>
                                        <div className="flex items-center justify-between gap-3">
                                            <div><div className="text-slate-200">FA-MPNN PSCE Profile</div><div className="text-[10px] text-slate-500">{data.fampnnPsceStatusCopy}</div></div>
                                            <button type="button" onClick={() => data.onRunFampnnPsceProfile?.()} disabled={!data.onRunFampnnPsceProfile || data.fampnnPsceBusy} className={`rounded border px-2 py-1 text-[10px] font-semibold uppercase tracking-wider transition-colors ${data.fampnnPsceBusy ? 'cursor-wait border-slate-700 bg-slate-800 text-slate-500' : 'border-cyan-500/40 bg-cyan-500/10 text-cyan-300 hover:bg-cyan-500/20'}`}>{data.fampnnPsceBusy ? 'Running…' : data.hasFampnnPsceProfile ? 'Refresh' : 'Run'}</button>
                                        </div>
                                        {data.fampnnPsceProfileRun?.error_message && <div className="text-[10px] text-rose-300">Last PSCE-profile error: {data.fampnnPsceProfileRun.error_message}</div>}
                                    </>
                                )}
                                <div className="flex items-center justify-between gap-3">
                                    <div><div className="text-slate-200">PAE Matrix</div><div className="text-[10px] text-slate-500">{data.paeStatusCopy}</div></div>
                                    <button type="button" hidden={Boolean(data.nativeDocument)} onClick={data.onRunPaeMatrix} disabled={!data.onRunPaeMatrix || data.paeBusy} className={`rounded border px-2 py-1 text-[10px] font-semibold uppercase tracking-wider transition-colors ${data.paeBusy ? 'cursor-wait border-slate-700 bg-slate-800 text-slate-500' : 'border-fuchsia-500/40 bg-fuchsia-500/10 text-fuchsia-300 hover:bg-fuchsia-500/20'}`}>{data.paeBusy ? 'Running…' : data.paeMatrix ? 'Refresh' : 'Run'}</button>
                                </div>
                                {data.paeRun?.error_message && <div className="text-[10px] text-rose-300">Last PAE error: {data.paeRun.error_message}</div>}
                                <div className="flex items-center justify-between gap-3">
                                    <div><div className="text-slate-200">Interface ipSAE</div><div className="text-[10px] text-slate-500">{data.ipsaeInterfaceStatusCopy}</div></div>
                                    <button type="button" onClick={data.onRunIpsaeInterface} disabled={!data.onRunIpsaeInterface || data.ipsaeInterfaceBusy} className={`rounded border px-2 py-1 text-[10px] font-semibold uppercase tracking-wider transition-colors ${data.ipsaeInterfaceBusy ? 'cursor-wait border-slate-700 bg-slate-800 text-slate-500' : 'border-amber-500/40 bg-amber-500/10 text-amber-300 hover:bg-amber-500/20'}`}>{data.ipsaeInterfaceBusy ? 'Running…' : data.hasIpsaeInterface ? 'Refresh' : 'Run'}</button>
                                </div>
                                {data.ipsaeInterfaceRun?.error_message && <div className="text-[10px] text-rose-300">Last interface-ipSAE error: {data.ipsaeInterfaceRun.error_message}</div>}
                                <div className="flex items-center justify-between gap-3">
                                    <div><div className="text-slate-200">Contact Map</div><div className="text-[10px] text-slate-500">{data.contactMapStatusCopy}</div></div>
                                    <button type="button" onClick={data.onRunContactMap} disabled={!data.onRunContactMap || data.contactMapBusy} className={`rounded border px-2 py-1 text-[10px] font-semibold uppercase tracking-wider transition-colors ${data.contactMapBusy ? 'cursor-wait border-slate-700 bg-slate-800 text-slate-500' : 'border-rose-500/40 bg-rose-500/10 text-rose-300 hover:bg-rose-500/20'}`}>{data.contactMapBusy ? 'Running…' : data.hasContactMap ? 'Refresh' : 'Run'}</button>
                                </div>
                                {data.contactMapRun?.error_message && <div className="text-[10px] text-rose-300">Last contact-map error: {data.contactMapRun.error_message}</div>}
                                {(data.chainPairIptmLoading || data.hasChainPairIptm) && (
                                    <div className="rounded border border-slate-700/60 bg-slate-900/40 px-2 py-2 text-[10px] text-slate-400">
                                        {data.chainPairIptmLoading ? 'Loading chain-pair iPTM matrix…' : `Chain-pair iPTM matrix ready for ${data.chainPairIptm?.chain_ids?.length ?? 0} chains.`}
                                    </div>
                                )}
                            </div>
                        </div>
                    </div>
                )}

                {data.overlayView === 'plddt' && (
                    <PlddtOverlayChart
                        selectedChain={data.selectedChain}
                        setSelectedChain={data.setSelectedChain}
                        chainMetrics={data.chainMetrics}
                        chainBoundaries={data.chainBoundaries}
                        plddtProfile={data.plddtProfile}
                        bfactorLabel={data.bfactorLabel}
                    />
                )}

                {data.overlayView === 'psce' && (
                    <PsceOverlayChart
                        selectedChain={data.selectedChain}
                        setSelectedChain={data.setSelectedChain}
                        fampnnPsceChainIds={data.fampnnPsceChainIds}
                        fampnnPsceChains={data.fampnnPsceChains}
                        fampnnPsceBoundaries={data.fampnnPsceBoundaries}
                        fampnnPsceProfileValues={data.fampnnPsceProfileValues}
                        fampnnPsceChartMax={data.fampnnPsceChartMax}
                    />
                )}

                {data.overlayView === 'pae' && (
                    <PaeOverlayCanvas
                        paeMatrix={data.paeMatrix}
                        tokenPae={data.tokenPae}
                        chainBoundaries={data.chainBoundaries}
                        paeStatusCopy={data.paeStatusCopy}
                        nativeDocument={data.nativeDocument}
                        onRunPaeMatrix={data.onRunPaeMatrix}
                        paeBusy={data.paeBusy}
                    />
                )}
            </div>
        </div>
    );
}
