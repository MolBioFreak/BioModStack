import { buildFileDownloadUrl, buildFileStreamUrl, type Design } from '../../../lib/api';
import { resolveApiResourceUrl } from '../../../runtime/tailnetEnvironment';
import { MolstarViewer, StabilityHeatmap } from '../lazyComponents';
import { getFriendlyDesignName } from '../metricHelpers';
import { useResultsView } from '../resultsViewContext';

export function AntibodyDetails({ selectedDesign }: { selectedDesign: Design }) {
    const { antibodyData, antibodySelections, selectedDesignId, antibodyLoopRows, antibodyTopFrustrationResidues } = useResultsView();
    return (
        <>
            <div className="grid grid-cols-1 xl:grid-cols-3 gap-6">
                <div className="xl:col-span-2 rounded-xl border border-slate-700/50 bg-slate-800/50 overflow-hidden">
                    <div className="flex items-center justify-between border-b border-slate-700/50 bg-slate-800/80 px-4 py-3">
                        <h3 className="text-sm font-semibold text-white">CDR Loops</h3>
                        <div className="text-[11px] text-slate-500">{antibodyData?.imgt_pdb_url ? 'IMGT renumbered view available' : 'Using original structure numbering'}</div>
                    </div>
                    <div className="overflow-x-auto p-4">
                        <table className="w-full text-sm">
                            <thead>
                                <tr className="border-b border-slate-700/50 text-left text-xs uppercase tracking-wider text-slate-400">
                                    <th className="pb-2">Chain</th>
                                    <th className="pb-2">Region</th>
                                    <th className="pb-2">Sequence</th>
                                    <th className="pb-2 text-right">Length</th>
                                </tr>
                            </thead>
                            <tbody className="divide-y divide-slate-700/30 font-mono">
                                {antibodyLoopRows.map((row) => (
                                    <tr key={row.region} className="hover:bg-slate-700/20">
                                        <td className="py-2 text-slate-500">{row.chain}</td>
                                        <td className="py-2 font-bold text-slate-300">{row.region}</td>
                                        <td className="py-2 text-white break-all">{row.sequence || '—'}</td>
                                        <td className="py-2 text-right text-slate-500">{row.length ?? '—'}</td>
                                    </tr>
                                ))}
                            </tbody>
                        </table>
                    </div>
                </div>

                <div className="space-y-6">
                    <div className="rounded-xl border border-slate-700/50 bg-slate-800/50 p-4">
                        <h3 className="text-sm font-semibold text-white">Framework Contact Hotspots</h3>
                        <div className="mt-3 space-y-2 text-xs">
                            {[
                                ['FR2', selectedDesign.fr2_contacts ?? antibodyData?.framework_regions?.fr2_contacts],
                                ['DE', selectedDesign.de_loop ?? antibodyData?.framework_regions?.de_loop],
                                ['FR3', selectedDesign.fr3_contacts ?? antibodyData?.framework_regions?.fr3_contacts],
                                ['FR4', selectedDesign.fr4_contacts ?? antibodyData?.framework_regions?.fr4_contacts],
                            ].map(([label, value]) => (
                                <div key={label} className="flex items-center justify-between rounded-lg bg-slate-900/50 px-3 py-2">
                                    <span className="text-slate-500">{label}</span>
                                    <span className="font-mono text-slate-200">{(value as string) || '—'}</span>
                                </div>
                            ))}
                        </div>
                    </div>

                    <div className="rounded-xl border border-slate-700/50 bg-slate-800/50 p-4">
                        <div className="flex items-center justify-between gap-3">
                            <h3 className="text-sm font-semibold text-white">Frustration analysis hotspots</h3>
                            {selectedDesign.frustration_csv_relpath && (
                                <div className="flex items-center gap-2">
                                    <a
                                        href={resolveApiResourceUrl(buildFileStreamUrl(selectedDesign.frustration_csv_relpath))}
                                        target="_blank"
                                        rel="noreferrer"
                                        className="rounded-lg border border-slate-600 px-2.5 py-1 text-[11px] font-medium text-slate-300 transition-colors hover:border-slate-500 hover:text-white"
                                    >
                                        Open CSV
                                    </a>
                                    <a
                                        href={resolveApiResourceUrl(buildFileDownloadUrl(selectedDesign.frustration_csv_relpath))}
                                        className="rounded-lg border border-slate-600 px-2.5 py-1 text-[11px] font-medium text-slate-300 transition-colors hover:border-slate-500 hover:text-white"
                                    >
                                        Download CSV
                                    </a>
                                </div>
                            )}
                        </div>
                        <div className="mt-3 space-y-2 text-xs">
                            {antibodyTopFrustrationResidues.length > 0 ? antibodyTopFrustrationResidues.map((row: UntypedApiValue) => (
                                <div key={`${row.chain}:${row.pos}`} className="flex items-center justify-between rounded-lg bg-slate-900/50 px-3 py-2">
                                    <span className="font-mono text-slate-300">{row.chain}{row.pos}</span>
                                    <span className={`${row.frust <= -1 ? 'text-amber-300' : row.frust > 0.55 ? 'text-red-300' : 'text-slate-400'}`}>{row.frust.toFixed(2)} {row.frustClass}</span>
                                </div>
                            )) : (
                                <div className="rounded-lg bg-slate-900/50 px-3 py-3 text-slate-500">No frustration annotation on this design.</div>
                            )}
                        </div>
                    </div>
                </div>
            </div>

            <div className="h-[500px] overflow-hidden rounded-xl border border-slate-700/50 bg-slate-900 relative">
                <div className="absolute top-3 left-3 z-10 rounded bg-slate-900/80 px-3 py-1 text-xs text-slate-300 pointer-events-none">
                    {getFriendlyDesignName(selectedDesign)} • {antibodyData?.imgt_pdb_url ? 'IMGT Renumbered Structure' : 'Original Structure'}
                </div>
                <MolstarViewer
                    structureUrl={antibodyData?.imgt_pdb_url || (selectedDesignId ? `/api/designs/${selectedDesignId}/pdb` : undefined)}
                    format="pdb"
                    alphafoldView={false}
                    height="100%"
                    backgroundColor="#0f172a"
                    hideControls={true}
                    selections={antibodySelections}
                    label="CDR overlay: H1 red, H2 green, H3 blue, L1 yellow, L2 cyan, L3 magenta"
                />
            </div>

            {antibodyData?.stability_data && (
                <div className="rounded-xl border border-slate-700/50 bg-slate-800/50 p-6">
                    <h3 className="mb-4 flex items-center gap-2 text-sm font-semibold text-white">
                        <div className="h-2 w-2 rounded-full bg-accent-secondary"></div>
                        ThermoMPNN Stability Scan (ddG)
                    </h3>
                    <div className="flex h-[400px] w-full items-center justify-center rounded-lg border border-slate-800 bg-slate-900/50">
                        <StabilityHeatmap data={antibodyData.stability_data} width={800} height={380} />
                    </div>
                </div>
            )}
        </>
    );
}
