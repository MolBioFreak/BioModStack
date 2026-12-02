import { useEffect, useRef } from 'react';
import type { ChainMetric, FampnnPsceChainMetric } from '../../lib/api';
import type { ScientificPaeResult } from './metricLayers';
import { CHAIN_ACCENT_COLORS } from './helpers';
import type { ChainBoundary } from './types';

interface PlddtOverlayChartProps {
    selectedChain: string | null;
    setSelectedChain: (chain: string | null) => void;
    chainMetrics: Record<string, ChainMetric>;
    chainBoundaries: ChainBoundary[];
    plddtProfile: number[];
    bfactorLabel: string;
}

export function PlddtOverlayChart({
    selectedChain,
    setSelectedChain,
    chainMetrics,
    chainBoundaries,
    plddtProfile,
    bfactorLabel,
}: PlddtOverlayChartProps) {
    return (
        <div>
            <div className="flex items-center gap-1 mb-2 flex-wrap">
                <span className="text-xs text-slate-400 mr-1">Chain:</span>
                <button
                    onClick={() => setSelectedChain(null)}
                    className={`px-2 py-0.5 text-[10px] rounded transition-colors ${selectedChain === null
                        ? 'bg-blue-500/30 text-blue-400 border border-blue-500/40'
                        : 'bg-slate-700/50 text-slate-400 hover:bg-slate-600/50'
                    }`}
                >
                    All
                </button>
                {Object.keys(chainMetrics).sort().map((chainId, idx) => (
                    <button
                        key={chainId}
                        onClick={() => setSelectedChain(chainId)}
                        className={`px-2 py-0.5 text-[10px] rounded transition-colors ${selectedChain === chainId
                            ? 'bg-blue-500/30 text-blue-400 border border-blue-500/40'
                            : 'bg-slate-700/50 text-slate-400 hover:bg-slate-600/50'
                        }`}
                        style={{ borderLeft: `2px solid ${CHAIN_ACCENT_COLORS[idx % CHAIN_ACCENT_COLORS.length]}` }}
                    >
                        {chainId} ({chainMetrics[chainId]?.length || 0})
                    </button>
                ))}
            </div>

            {plddtProfile.length > 0 ? (
                <div className="h-36 relative bg-slate-800/40 rounded overflow-hidden">
                    <svg viewBox={`0 0 ${plddtProfile.length} 100`} className="w-full h-full" preserveAspectRatio="none">
                        <line x1="0" y1="10" x2={plddtProfile.length} y2="10" stroke="#334155" strokeWidth="0.5" />
                        <line x1="0" y1="30" x2={plddtProfile.length} y2="30" stroke="#334155" strokeWidth="0.5" />
                        <line x1="0" y1="50" x2={plddtProfile.length} y2="50" stroke="#334155" strokeWidth="0.5" />
                        {chainBoundaries.map((chain, idx) => (
                            chain.start > 0 && (
                                <line
                                    key={chain.id}
                                    x1={chain.start}
                                    y1="0"
                                    x2={chain.start}
                                    y2="100"
                                    stroke={CHAIN_ACCENT_COLORS[idx % CHAIN_ACCENT_COLORS.length]}
                                    strokeWidth="1"
                                    strokeDasharray="2,2"
                                />
                            )
                        ))}
                        {selectedChain === null ? (
                            <path
                                d={`M0,100 ${plddtProfile.map((v, i) => `L${i},${100 - v}`).join(' ')} L${plddtProfile.length - 1},100 Z`}
                                fill="url(#plddtGradient)"
                                opacity="0.3"
                            />
                        ) : (
                            chainBoundaries.filter((c) => c.id === selectedChain).map((chain) => (
                                <path
                                    key={chain.id}
                                    d={`M${chain.start},100 ${plddtProfile.slice(chain.start, chain.end).map((v, i) => `L${chain.start + i},${100 - v}`).join(' ')} L${chain.end - 1},100 Z`}
                                    fill="url(#plddtGradient)"
                                    opacity="0.5"
                                />
                            ))
                        )}
                        <polyline
                            points={plddtProfile.map((v, i) => `${i},${100 - v}`).join(' ')}
                            fill="none"
                            stroke="#3b82f6"
                            strokeWidth="1"
                            opacity={selectedChain === null ? 1 : 0.2}
                        />
                        {selectedChain && chainBoundaries.filter((c) => c.id === selectedChain).map((chain) => (
                            <polyline
                                key={chain.id}
                                points={plddtProfile.slice(chain.start, chain.end).map((v, i) => `${chain.start + i},${100 - v}`).join(' ')}
                                fill="none"
                                stroke={CHAIN_ACCENT_COLORS[Object.keys(chainMetrics).sort().indexOf(selectedChain) % CHAIN_ACCENT_COLORS.length]}
                                strokeWidth="1.5"
                            />
                        ))}
                        <defs>
                            <linearGradient id="plddtGradient" x1="0%" y1="0%" x2="0%" y2="100%">
                                <stop offset="0%" stopColor="#3b82f6" />
                                <stop offset="100%" stopColor="#1e3a5f" />
                            </linearGradient>
                        </defs>
                    </svg>
                    <div className="absolute left-1 top-0 text-[8px] text-slate-500">90</div>
                    <div className="absolute left-1 top-1/2 text-[8px] text-slate-500">50</div>
                    <div className="absolute left-1 bottom-0 text-[8px] text-slate-500">0</div>
                </div>
            ) : (
                <div className="h-36 flex items-center justify-center text-slate-500 text-xs bg-slate-800/40 rounded">
                    No {bfactorLabel} profile data available
                </div>
            )}
            <div className="text-[10px] text-slate-500 mt-1 text-center">
                {selectedChain
                    ? `Chain ${selectedChain}: ${chainMetrics[selectedChain]?.length || 0} residues • Mean: ${chainMetrics[selectedChain]?.avg_plddt?.toFixed(1) || '—'}`
                    : `${plddtProfile.length} residues • Mean: ${plddtProfile.length > 0 ? (plddtProfile.reduce((a, b) => a + b, 0) / plddtProfile.length).toFixed(1) : '—'}`
                }
            </div>
        </div>
    );
}

interface PsceOverlayChartProps {
    selectedChain: string | null;
    setSelectedChain: (chain: string | null) => void;
    fampnnPsceChainIds: string[];
    fampnnPsceChains: Record<string, FampnnPsceChainMetric>;
    fampnnPsceBoundaries: ChainBoundary[];
    fampnnPsceProfileValues: number[];
    fampnnPsceChartMax: number;
}

export function PsceOverlayChart({
    selectedChain,
    setSelectedChain,
    fampnnPsceChainIds,
    fampnnPsceChains,
    fampnnPsceBoundaries,
    fampnnPsceProfileValues,
    fampnnPsceChartMax,
}: PsceOverlayChartProps) {
    return (
        <div>
            <div className="flex items-center gap-1 mb-2 flex-wrap">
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
            {fampnnPsceProfileValues.length > 0 ? (
                <div className="h-36 relative bg-slate-800/40 rounded overflow-hidden">
                    <svg viewBox={`0 0 ${Math.max(fampnnPsceProfileValues.length, 1)} 100`} className="w-full h-full" preserveAspectRatio="none">
                        {[0.9, 1.2, 1.6].map((threshold, idx) => (
                            <line
                                key={threshold}
                                x1="0"
                                y1={(threshold / fampnnPsceChartMax) * 100}
                                x2={Math.max(fampnnPsceProfileValues.length, 1)}
                                y2={(threshold / fampnnPsceChartMax) * 100}
                                stroke={['#34d399', '#38bdf8', '#f59e0b'][idx]}
                                strokeWidth="0.6"
                                strokeDasharray="2,2"
                            />
                        ))}
                        {fampnnPsceBoundaries.map((chain, idx) => (
                            chain.start > 0 && (
                                <line
                                    key={chain.id}
                                    x1={chain.start}
                                    y1="0"
                                    x2={chain.start}
                                    y2="100"
                                    stroke={CHAIN_ACCENT_COLORS[idx % CHAIN_ACCENT_COLORS.length]}
                                    strokeWidth="1"
                                    strokeDasharray="2,2"
                                />
                            )
                        ))}
                        <polyline
                            points={fampnnPsceProfileValues.map((value, idx) => `${idx},${(value / fampnnPsceChartMax) * 100}`).join(' ')}
                            fill="none"
                            stroke="#38bdf8"
                            strokeWidth="1"
                            opacity={selectedChain === null ? 0.95 : 0.25}
                        />
                        {selectedChain && fampnnPsceBoundaries.filter((chain) => chain.id === selectedChain).map((chain) => {
                            const chainIndex = fampnnPsceChainIds.indexOf(selectedChain);
                            const chainValues = fampnnPsceChains[selectedChain]?.psce || [];
                            return (
                                <polyline
                                    key={chain.id}
                                    points={chainValues.map((value, idx) => `${chain.start + idx},${(value / fampnnPsceChartMax) * 100}`).join(' ')}
                                    fill="none"
                                    stroke={CHAIN_ACCENT_COLORS[(chainIndex + CHAIN_ACCENT_COLORS.length) % CHAIN_ACCENT_COLORS.length]}
                                    strokeWidth="1.8"
                                />
                            );
                        })}
                    </svg>
                    <div className="absolute left-1 top-0 text-[8px] text-slate-500">0</div>
                    <div className="absolute left-1 top-1/2 text-[8px] text-slate-500">{(fampnnPsceChartMax / 2).toFixed(1)}</div>
                    <div className="absolute left-1 bottom-0 text-[8px] text-slate-500">{fampnnPsceChartMax.toFixed(1)}</div>
                </div>
            ) : (
                <div className="h-36 flex items-center justify-center text-slate-500 text-xs bg-slate-800/40 rounded">
                    No PSCE profile data available
                </div>
            )}
            <div className="text-[10px] text-slate-500 mt-1 text-center">
                {selectedChain && fampnnPsceChains[selectedChain]
                    ? `Chain ${selectedChain}: ${fampnnPsceChains[selectedChain]?.length || 0} residues • Mean: ${fampnnPsceChains[selectedChain]?.avg_psce?.toFixed(2) || '—'} • Max: ${fampnnPsceChains[selectedChain]?.max_psce?.toFixed(2) || '—'}`
                    : `${fampnnPsceProfileValues.length} scored residues • Mean: ${fampnnPsceProfileValues.length > 0 ? (fampnnPsceProfileValues.reduce((sum, value) => sum + value, 0) / fampnnPsceProfileValues.length).toFixed(2) : '—'} • Worst: ${fampnnPsceProfileValues.length > 0 ? Math.max(...fampnnPsceProfileValues).toFixed(2) : '—'}`
                }
            </div>
            <div className="text-[10px] text-slate-500 mt-1 text-center">Lower is better</div>
        </div>
    );
}

interface PaeOverlayCanvasProps {
    paeMatrix: number[][] | null;
    tokenPae: Extract<NonNullable<ScientificPaeResult>, { status: 'ok'; axisKind: 'model_token' }> | null;
    chainBoundaries: ChainBoundary[];
    paeStatusCopy: string;
    nativeDocument: unknown;
    onRunPaeMatrix?: () => void;
    paeBusy: boolean;
}

export function PaeOverlayCanvas({
    paeMatrix,
    tokenPae,
    chainBoundaries,
    paeStatusCopy,
    nativeDocument,
    onRunPaeMatrix,
    paeBusy,
}: PaeOverlayCanvasProps) {
    const canvasRef = useRef<HTMLCanvasElement>(null);

    useEffect(() => {
        if (!paeMatrix || !canvasRef.current) return;
        const canvas = canvasRef.current;
        const ctx = canvas.getContext('2d');
        if (!ctx) return;
        const size = Math.min(paeMatrix.length, 250);
        canvas.width = size;
        canvas.height = size;
        const scale = paeMatrix.length / size;
        for (let y = 0; y < size; y++) {
            for (let x = 0; x < size; x++) {
                const value = paeMatrix[Math.floor(y * scale)]?.[Math.floor(x * scale)] ?? 0;
                const norm = Math.min(value / 30, 1);
                const r = norm < 0.5 ? Math.round(norm * 2 * 255) : 255;
                const g = norm < 0.5 ? 255 : Math.round((1 - (norm - 0.5) * 2) * 255);
                const b = Math.round((1 - norm) * 100);
                ctx.fillStyle = `rgb(${r},${g},${b})`;
                ctx.fillRect(x, y, 1, 1);
            }
        }
    }, [paeMatrix]);

    return (
        <div>
            <div className="text-xs text-slate-400 mb-2">Predicted Aligned Error Matrix</div>
            {tokenPae && <p className="text-xs">Native model-token indices; structure mapping unavailable. {tokenPae.rowAxis.orientation} · {tokenPae.rowAxis.mapping_reason}</p>}
            {paeMatrix ? (
                <div className="flex flex-col items-center">
                    <div className="relative">
                        <canvas ref={canvasRef} className="rounded border border-slate-700" style={{ width: '220px', height: '220px', imageRendering: 'pixelated' }} />
                        <div className="absolute -bottom-4 left-0 right-0 flex" style={{ height: '16px' }}>
                            {(tokenPae ? [] : chainBoundaries).map((chain, idx) => {
                                const totalResidues = paeMatrix.length;
                                return (
                                    <div
                                        key={chain.id}
                                        className="absolute text-[8px] text-slate-400 font-mono flex items-center justify-center"
                                        style={{
                                            left: `${(chain.start / totalResidues) * 100}%`,
                                            width: `${((chain.end - chain.start) / totalResidues) * 100}%`,
                                            borderTop: `2px solid ${CHAIN_ACCENT_COLORS[idx % CHAIN_ACCENT_COLORS.length]}`,
                                        }}
                                        title={`Chain ${chain.id}: residues ${chain.start + 1}-${chain.end}`}
                                    >
                                        {chain.id}
                                    </div>
                                );
                            })}
                        </div>
                        <div className="absolute -left-3 top-0 bottom-0 flex flex-col" style={{ width: '12px' }}>
                            {(tokenPae ? [] : chainBoundaries).map((chain, idx) => {
                                const totalResidues = paeMatrix.length;
                                return (
                                    <div
                                        key={chain.id}
                                        className="absolute text-[8px] text-slate-400 font-mono flex items-center justify-center"
                                        style={{
                                            top: `${(chain.start / totalResidues) * 100}%`,
                                            height: `${((chain.end - chain.start) / totalResidues) * 100}%`,
                                            borderRight: `2px solid ${CHAIN_ACCENT_COLORS[idx % CHAIN_ACCENT_COLORS.length]}`,
                                            writingMode: 'vertical-lr',
                                            transform: 'rotate(180deg)',
                                        }}
                                        title={`Chain ${chain.id}: residues ${chain.start + 1}-${chain.end}`}
                                    >
                                        {chain.id}
                                    </div>
                                );
                            })}
                        </div>
                    </div>
                    <div className="flex items-center gap-2 mt-5 text-[10px] text-slate-400">
                        <span>Low</span>
                        <div className="w-20 h-2 rounded" style={{ background: 'linear-gradient(to right, #00ff00, #ffffff, #ff0000)' }} />
                        <span>High</span>
                    </div>
                    <div className="flex items-center gap-2 mt-1 flex-wrap justify-center">
                        {chainBoundaries.map((chain, idx) => (
                            <span key={chain.id} className="text-[9px] text-slate-400">
                                <span className="inline-block w-2 h-2 rounded-sm mr-0.5" style={{ backgroundColor: CHAIN_ACCENT_COLORS[idx % CHAIN_ACCENT_COLORS.length] }} />
                                {chain.id}:{chain.end - chain.start}
                            </span>
                        ))}
                    </div>
                </div>
            ) : (
                <div className="h-40 flex flex-col items-center justify-center gap-3 text-slate-500 text-xs bg-slate-800/40 rounded px-4 text-center">
                    <div>No cached PAE matrix available.</div>
                    <div className="uppercase tracking-wider text-[10px]">{paeStatusCopy}</div>
                    <button
                        type="button"
                        hidden={Boolean(nativeDocument)}
                        onClick={onRunPaeMatrix}
                        disabled={!onRunPaeMatrix || paeBusy}
                        className={`rounded border px-3 py-1.5 text-[10px] font-semibold uppercase tracking-wider transition-colors ${paeBusy
                            ? 'cursor-wait border-slate-700 bg-slate-800 text-slate-500'
                            : 'border-fuchsia-500/40 bg-fuchsia-500/10 text-fuchsia-300 hover:bg-fuchsia-500/20'
                        }`}
                    >
                        {paeBusy ? 'Running…' : 'Run PAE'}
                    </button>
                </div>
            )}
        </div>
    );
}
