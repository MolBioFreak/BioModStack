import type { Data, Layout } from 'plotly.js';
import { resolveApiResourceUrl } from '../../runtime/tailnetEnvironment';
import { InspectablePlot } from '../../components/InspectablePlot';
import {
    buildFileDownloadUrl,
    buildFileStreamUrl,
    type Design,
    type FampnnPsceChainMetric,
    type FampnnPsceProfile,
    type PersistedAnalysisRun,
} from '../../lib/api';
import { CHAIN_ACCENT_COLORS } from './helpers';

interface DesignabilitySidebarCardProps {
    selectedDesign: Design;
    analyticsPanelPaddingClass: string;
    focused: boolean;
    designabilityStatusCopy: string;
    hasFampnnDesign: boolean;
    hasFampnnPsceProfile: boolean;
    fampnnPsceStatusCopy: string;
    fampnnPsceBusy: boolean;
    onRunFampnnPsceProfile?: (params?: { chain_id: string; ignore_cbeta: boolean } | Record<string, never>) => void;
    fampnnPsceProfileRun: PersistedAnalysisRun<FampnnPsceProfile> | null;
    fampnnPscePlot: { data: Data[]; layout: Partial<Layout> } | null;
    selectedChain: string | null;
    setSelectedChain: (chain: string | null) => void;
    fampnnPsceChainIds: string[];
    fampnnPsceChains: Record<string, FampnnPsceChainMetric>;
    fampnnPsceProfileValues: number[];
    hasFrustrationSummary: boolean;
}

export function DesignabilitySidebarCard({
    selectedDesign,
    analyticsPanelPaddingClass,
    focused,
    designabilityStatusCopy,
    hasFampnnDesign,
    hasFampnnPsceProfile,
    fampnnPsceStatusCopy,
    fampnnPsceBusy,
    onRunFampnnPsceProfile,
    fampnnPsceProfileRun,
    fampnnPscePlot,
    selectedChain,
    setSelectedChain,
    fampnnPsceChainIds,
    fampnnPsceChains,
    fampnnPsceProfileValues,
    hasFrustrationSummary,
}: DesignabilitySidebarCardProps) {
    return (
        <div className={`rounded-lg border ${analyticsPanelPaddingClass} ${focused ? 'border-blue-500/40 bg-blue-500/5' : 'border-slate-700/50 bg-slate-800/50'}`}>
            <div className="mb-3 flex items-center justify-between gap-3">
                <div>
                    <h4 className="text-xs font-semibold text-slate-300 uppercase tracking-wider">Designability</h4>
                    <div className="mt-1 text-[11px] text-slate-500">FA-MPNN PSCE and PyTorch Frustratometer residue-level stress hotspots</div>
                </div>
                <div className="rounded border border-slate-700/70 bg-slate-900/60 px-2 py-1 text-[10px] uppercase tracking-wider text-slate-400">
                    {designabilityStatusCopy}
                </div>
            </div>
            <div className="space-y-4">
                {hasFampnnDesign && (
                    <div className="rounded-lg border border-slate-700/60 bg-slate-900/40 p-4">
                        <div className="mb-3 flex items-center justify-between gap-3">
                            <div>
                                <h4 className="text-xs font-semibold text-slate-400 uppercase tracking-wider">Per-Residue PSCE</h4>
                                <div className="mt-1 text-sm text-slate-400">{fampnnPsceStatusCopy}</div>
                            </div>
                            <button
                                type="button"
                                onClick={() => onRunFampnnPsceProfile?.()}
                                disabled={!onRunFampnnPsceProfile || fampnnPsceBusy}
                                className={`rounded border px-2 py-1 text-[10px] font-semibold uppercase tracking-wider transition-colors ${fampnnPsceBusy
                                    ? 'cursor-wait border-slate-700 bg-slate-800 text-slate-500'
                                    : 'border-cyan-500/40 bg-cyan-500/10 text-cyan-300 hover:bg-cyan-500/20'
                                }`}
                            >
                                {fampnnPsceBusy ? 'Running…' : hasFampnnPsceProfile ? 'Refresh' : 'Run'}
                            </button>
                        </div>
                        {fampnnPsceProfileRun?.error_message && (
                            <div className="mb-3 text-xs text-rose-300">Last PSCE-profile error: {fampnnPsceProfileRun.error_message}</div>
                        )}
                        {fampnnPscePlot ? (
                            <>
                                <div className="mb-3 flex items-center gap-1 flex-wrap">
                                    <span className="text-xs text-slate-400 mr-1">Chain:</span>
                                    <button
                                        onClick={() => setSelectedChain(null)}
                                        className={`px-2 py-0.5 text-[10px] rounded transition-colors ${selectedChain === null
                                            ? 'bg-cyan-500/30 text-cyan-300 border border-cyan-500/40'
                                            : 'bg-slate-700/50 text-slate-400 hover:bg-slate-600/50'
                                        }`}
                                    >
                                        All
                                    </button>
                                    {fampnnPsceChainIds.map((chainId, idx) => (
                                        <button
                                            key={chainId}
                                            onClick={() => setSelectedChain(chainId)}
                                            className={`px-2 py-0.5 text-[10px] rounded transition-colors ${selectedChain === chainId
                                                ? 'bg-cyan-500/30 text-cyan-300 border border-cyan-500/40'
                                                : 'bg-slate-700/50 text-slate-400 hover:bg-slate-600/50'
                                            }`}
                                            style={{ borderLeft: `2px solid ${CHAIN_ACCENT_COLORS[idx % CHAIN_ACCENT_COLORS.length]}` }}
                                        >
                                            {chainId} ({fampnnPsceChains[chainId]?.length || 0})
                                        </button>
                                    ))}
                                </div>
                                <InspectablePlot
                                    figureLabel={`FA-MPNN PSCE ${selectedDesign.name}`}
                                    data={fampnnPscePlot.data}
                                    layout={fampnnPscePlot.layout}
                                    config={{
                                        responsive: true,
                                        displayModeBar: true,
                                        toImageButtonOptions: {
                                            format: 'svg',
                                            filename: `fampnn_psce_${selectedDesign.name.replace(/\s+/g, '_')}`,
                                        },
                                    }}
                                    style={{ width: '100%', height: '320px' }}
                                />
                                <div className="mt-2 text-[11px] text-slate-400">
                                    {selectedChain && fampnnPsceChains[selectedChain]
                                        ? `Chain ${selectedChain}: ${fampnnPsceChains[selectedChain]?.length || 0} scored residues • Mean ${fampnnPsceChains[selectedChain]?.avg_psce?.toFixed(2) || '—'} Å • Worst ${fampnnPsceChains[selectedChain]?.max_psce?.toFixed(2) || '—'} Å`
                                        : `${fampnnPsceProfileValues.length} scored residues • Mean ${fampnnPsceProfileValues.length > 0 ? (fampnnPsceProfileValues.reduce((sum, value) => sum + value, 0) / fampnnPsceProfileValues.length).toFixed(2) : '—'} Å • Worst ${fampnnPsceProfileValues.length > 0 ? Math.max(...fampnnPsceProfileValues).toFixed(2) : '—'} Å`}
                                </div>
                            </>
                        ) : (
                            <div className="text-sm text-slate-500">
                                Run the FA-MPNN PSCE profile analysis to color the structure and inspect per-residue sidechain confidence.
                            </div>
                        )}
                    </div>
                )}

                {hasFrustrationSummary && (
                    <div className="rounded-lg border border-slate-700/60 bg-slate-900/40 p-4">
                        <div className="mb-3 flex items-center justify-between gap-3">
                            <h4 className="text-xs font-semibold text-slate-400 uppercase tracking-wider">Frustration Analysis</h4>
                            {selectedDesign.frustration_csv_relpath && (
                                <div className="flex items-center gap-2">
                                    <a
                                        href={resolveApiResourceUrl(buildFileStreamUrl(selectedDesign.frustration_csv_relpath))}
                                        target="_blank"
                                        rel="noreferrer"
                                        className="rounded border border-slate-600 px-2 py-1 text-[11px] font-medium text-slate-300 transition-colors hover:border-slate-500 hover:text-white"
                                    >
                                        Open CSV
                                    </a>
                                    <a
                                        href={resolveApiResourceUrl(buildFileDownloadUrl(selectedDesign.frustration_csv_relpath))}
                                        className="rounded border border-slate-600 px-2 py-1 text-[11px] font-medium text-slate-300 transition-colors hover:border-slate-500 hover:text-white"
                                    >
                                        Download CSV
                                    </a>
                                </div>
                            )}
                        </div>
                        <div className="space-y-2 text-sm">
                            <div className="flex justify-between">
                                <span className="text-slate-500">Highly Frustrated</span>
                                <span className={`font-mono ${(selectedDesign.frustration_high_count ?? 0) > 5 ? 'text-red-400' : 'text-green-400'}`}>
                                    {selectedDesign.frustration_high_count} residues
                                </span>
                            </div>
                            <div className="flex justify-between">
                                <span className="text-slate-500">Minimally Frustrated</span>
                                <span className="text-green-400 font-mono">{selectedDesign.frustration_min_count} residues</span>
                            </div>
                            <div className="flex justify-between">
                                <span className="text-slate-500">% Highly Frustrated</span>
                                <span className={`font-mono ${(selectedDesign.frustration_pct_high ?? 0) > 10 ? 'text-orange-400' : 'text-green-400'}`}>
                                    {selectedDesign.frustration_pct_high?.toFixed(1)}%
                                </span>
                            </div>
                        </div>
                        <div className="flex items-center justify-center gap-3 mt-3 pt-2 border-t border-slate-700/50">
                            <span className="text-[10px] text-slate-500"><span className="text-green-400 mr-1">●</span>min (&gt;0.55)</span>
                            <span className="text-[10px] text-slate-500"><span className="text-slate-400 mr-1">●</span>neutral</span>
                            <span className="text-[10px] text-slate-500"><span className="text-red-400 mr-1">●</span>high (≤-1.0)</span>
                        </div>
                    </div>
                )}
            </div>
        </div>
    );
}
