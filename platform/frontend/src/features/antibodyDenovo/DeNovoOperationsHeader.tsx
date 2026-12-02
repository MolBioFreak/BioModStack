import { BoltzGenRankControls } from '../../components/BoltzGenRankControls';
import { themedInsetStyle } from './helpers';
import type { AntibodyDenovoController } from './useAntibodyDenovoController';

interface DeNovoOperationsHeaderProps {
    controller: AntibodyDenovoController;
}

export const DeNovoOperationsHeader = ({ controller }: DeNovoOperationsHeaderProps) => {
    const {
        deNovoGenerator, deNovoStageSelection, setDeNovoStageSelection, sectionHidden,
        deNovoDownstreamLocked, hasEnabledDeNovoDownstreamStages,
    } = controller;
    const { isRefinementMode } = controller.refinement;
    const {
        boltzgenMaxRmsd, setBoltzgenMaxRmsd, boltzgenMinPlddt, setBoltzgenMinPlddt, boltzgenMinConfScore,
        setBoltzgenMinConfScore, boltzgenMetricsOverride, setBoltzgenMetricsOverride, boltzgenAdditionalFilters, setBoltzgenAdditionalFilters,
    } = controller.generators;
    return (
        <div hidden={sectionHidden('operations')}>
        {!isRefinementMode && deNovoDownstreamLocked && hasEnabledDeNovoDownstreamStages && (
            <div className="mb-4 flex flex-wrap items-center justify-between gap-3 rounded-xl border p-3 text-xs" style={themedInsetStyle}>
                <span>Saved draft includes incompatible legacy downstream stages ({[deNovoStageSelection.ppiflow && 'PPIFlow', deNovoStageSelection.qc && 'Analysis'].filter(Boolean).join(', ')}). Clear them to launch, and configure post-generation operations in the Generation tab instead.</span>
                <button
                    type="button"
                    onClick={() => setDeNovoStageSelection((current) => ({ ...current, ppiflow: false, qc: false }))}
                    className="rounded border border-slate-600 px-2.5 py-1 text-xs text-slate-200 hover:bg-slate-800"
                >
                    Clear legacy stages
                </button>
            </div>
        )}
        {deNovoGenerator === 'boltzgen' && (
        <div className="grid gap-3 sm:grid-cols-2">
                                        <label className="text-xs text-slate-500">
                                            Native pLDDT unavailable — leave empty (not design pTM)
                                            <input
                                                type="number"
                                                min={0}
                                                max={100}
                                                step={1}
                                                value={boltzgenMinPlddt}
                                                onChange={(e) => setBoltzgenMinPlddt(e.target.value ? Number(e.target.value) : '')}
                                                className="mt-1 w-full rounded-lg border border-slate-700 bg-slate-900 px-3 py-2 text-sm text-white outline-none focus:ring-2 focus:ring-amber-500"
                                            />
                                        </label>
                                        <label className="text-xs text-slate-500">
                                            Max refold RMSD
                                            <input
                                                type="number"
                                                min={0}
                                                step={0.1}
                                                value={boltzgenMaxRmsd}
                                                onChange={(e) => setBoltzgenMaxRmsd(e.target.value ? Number(e.target.value) : '')}
                                                className="mt-1 w-full rounded-lg border border-slate-700 bg-slate-900 px-3 py-2 text-sm text-white outline-none focus:ring-2 focus:ring-amber-500"
                                            />
                                        </label>
                                        <label className="text-xs text-slate-500">
                                            Min affinity probability (0–1)
                                            <input
                                                type="number"
                                                min={0}
                                                max={1}
                                                step={0.01}
                                                value={boltzgenMinConfScore}
                                                onChange={(e) => setBoltzgenMinConfScore(e.target.value ? Number(e.target.value) : '')}
                                                className="mt-1 w-full rounded-lg border border-slate-700 bg-slate-900 px-3 py-2 text-sm text-white outline-none focus:ring-2 focus:ring-amber-500"
                                            />
                                        </label>
                                        <BoltzGenRankControls value={boltzgenMetricsOverride} onChange={setBoltzgenMetricsOverride} />
                                        <label className="text-xs text-slate-500 sm:col-span-2">
                                            Additional filters
                                            <input
                                                type="text"
                                                value={boltzgenAdditionalFilters}
                                                onChange={(e) => setBoltzgenAdditionalFilters(e.target.value)}
                                                placeholder="affinity_probability>0.8 design_ptm>0.75"
                                                className="mt-1 w-full rounded-lg border border-slate-700 bg-slate-900 px-3 py-2 text-sm text-white outline-none focus:ring-2 focus:ring-amber-500"
                                            />
                                        </label>
        </div>
        )}
        </div>
    );
};
