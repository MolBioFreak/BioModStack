import { BoltzGenRankControls } from '../../components/BoltzGenRankControls';
import { themedInsetStyle, themedMutedInsetStyle, themedPanelStyle, themedSelectedStyle, themedTagStyle } from './helpers';
import type { DeNovoOrchestrationStage } from './types';
import type { AntibodyDenovoController } from './useAntibodyDenovoController';

interface DeNovoOperationsHeaderProps {
    controller: AntibodyDenovoController;
}

export const DeNovoOperationsHeader = ({ controller }: DeNovoOperationsHeaderProps) => {
    const {
        deNovoGenerator, deNovoStageSelection, setDeNovoStageSelection, sectionHidden, showOnlyCoreGeneratorStep,
        deNovoDownstreamLocked,
    } = controller;
    const { isRefinementMode } = controller.refinement;
    const {
        boltzgenMaxRmsd, setBoltzgenMaxRmsd, boltzgenMinPlddt, setBoltzgenMinPlddt, boltzgenMinConfScore,
        setBoltzgenMinConfScore, boltzgenMetricsOverride, setBoltzgenMetricsOverride, boltzgenAdditionalFilters, setBoltzgenAdditionalFilters,
    } = controller.generators;
    return (
        <div hidden={sectionHidden('operations')}>
        {!isRefinementMode && (
        <div className="mb-6 space-y-4 rounded-xl border p-4" style={themedPanelStyle}>
            <div className="rounded-xl border p-4" style={themedInsetStyle}>
                <div className="flex items-center justify-between gap-3">
                    <div>
                        <div className="text-sm font-medium text-[var(--text-primary)]">Initial Orchestration Menu</div>
                        <p className="mt-1 text-xs text-[var(--text-secondary)]">
                            Sequence design and blind prediction use the initial candidate round above. These additional operations remain independent.
                        </p>
                    </div>
                    {showOnlyCoreGeneratorStep && (
                        <span className="rounded-full border px-2.5 py-1 text-[11px]" style={themedTagStyle('var(--success)')}>
                            No additional operations
                        </span>
                    )}
                </div>
                <div className="mt-3 grid gap-3 md:grid-cols-4">
                    {([
                        ['ppiflow', 'PPIFlow', 'Backbone refine or maturation'],
                        ['qc', 'Analysis', 'PyTorch Frustratometer / antibody annotation'],
                    ] as Array<[DeNovoOrchestrationStage, string, string]>).map(([stageKey, label, detail]) => {
                        // Saved selections remain visible and removable; this standalone route
                        // refuses to launch with them rather than silently dropping them.
                        const disabled = deNovoDownstreamLocked && !deNovoStageSelection[stageKey];
                        const enabled = deNovoStageSelection[stageKey];
                        return (
                            <button
                                key={stageKey}
                                type="button"
                                disabled={disabled}
                                onClick={() => {
                                    if (disabled) return;
                                    setDeNovoStageSelection((current) => ({
                                        ...current,
                                        [stageKey]: !current[stageKey],
                                    }));
                                }}
                                className="rounded-lg border p-3 text-left transition-colors disabled:cursor-not-allowed disabled:opacity-60"
                                style={enabled ? themedSelectedStyle('var(--accent-secondary)') : themedMutedInsetStyle}
                            >
                                <div className="text-sm font-medium text-[var(--text-primary)]">{label}</div>
                                <div className="mt-1 text-[11px] text-[var(--text-secondary)]">{detail}</div>
                            </button>
                        );
                    })}
                </div>
                {deNovoDownstreamLocked ? (
                    <p className="mt-3 text-[11px] text-[var(--text-secondary)]">
                        This standalone generator cannot run these stages in its initial request. Deselect retained stages before launch; review outputs for compatible continuation afterward.
                    </p>
                ) : (
                    <p className="mt-3 text-[11px] text-[var(--text-secondary)]">
                        Batch-run-filter first; enable downstream stages only when needed.
                    </p>
                )}
            </div>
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
