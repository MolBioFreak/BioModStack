import type { AntibodyDenovoController } from './useAntibodyDenovoController';

interface ExpertDebugPanelProps {
    controller: AntibodyDenovoController;
}

export const ExpertDebugPanel = ({ controller }: ExpertDebugPanelProps) => {
    const {
        deNovoGenerator, sectionHidden, showDebugSettings, setShowDebugSettings, skipRFantibody,
        setSkipRFantibody, rfantibodyInputPdbs, setRfantibodyInputPdbs, skipFampnn, setSkipFampnn,
        fampnnCollectedPdbs, setFampnnCollectedPdbs, customOutputDir, setCustomOutputDir, showDebugPanel,
    } = controller;
    const { isRefinementMode } = controller.refinement;
    const { boltzgenReuseExisting, setBoltzgenReuseExisting } = controller.generators;
    return (
        <div hidden={sectionHidden('expert')} className="space-y-5">
        {/* Debug Settings Panel - Hidden by default */}
        {showDebugPanel && (
        <div className="mt-6 border border-amber-600/30 rounded-lg overflow-hidden">
            <button
                onClick={() => setShowDebugSettings(!showDebugSettings)}
                className={`w-full px-4 py-3 flex items-center justify-between text-left transition-colors ${showDebugSettings
                    ? 'bg-amber-600/20 text-amber-400'
                    : 'bg-slate-900/50 text-slate-500 hover:bg-slate-800/50'
                    }`}
            >
                <div className="flex items-center gap-2">
                    <span className="font-medium">Legacy recovery &amp; path overrides</span>
                    {(skipRFantibody || skipFampnn || customOutputDir || boltzgenReuseExisting) && (
                        <span className="px-2 py-0.5 text-xs bg-amber-600 text-white rounded">ACTIVE</span>
                    )}
                </div>
                <span className="text-lg">{showDebugSettings ? '-' : '+'}</span>
            </button>

            {showDebugSettings && (
                <div className="p-4 bg-slate-900/30 space-y-4">
                    <div className="text-xs text-amber-500/80 mb-3">
                        Override paths, reuse behaviors, or skip stages for recovery runs. Some options are generator-specific.
                    </div>

                    {(isRefinementMode) && (
                        <>
                            <div className="space-y-2">
                                <label className="flex items-center gap-2 cursor-pointer">
                                    <input
                                        type="checkbox"
                                        checked={skipRFantibody}
                                        onChange={e => {
                                            setSkipRFantibody(e.target.checked);
                                            if (!e.target.checked) setRfantibodyInputPdbs('');
                                        }}
                                        className="w-4 h-4 rounded border-amber-600 bg-slate-800 text-amber-500 focus:ring-amber-500"
                                    />
                                    <span className="text-sm text-slate-300">Skip RFantibody (use pre-existing backbone PDBs)</span>
                                </label>
                                {skipRFantibody && (
                                    <input
                                        type="text"
                                        value={rfantibodyInputPdbs}
                                        onChange={e => setRfantibodyInputPdbs(e.target.value)}
                                        placeholder="/path/to/backbone/pdbs"
                                        className="w-full bg-slate-900 border border-amber-600/50 rounded-lg px-4 py-2 text-white text-sm focus:ring-2 focus:ring-amber-500 outline-none font-mono"
                                    />
                                )}
                            </div>

                            <div className="space-y-2">
                                <label className="flex items-center gap-2 cursor-pointer">
                                    <input
                                        type="checkbox"
                                        checked={skipFampnn}
                                        onChange={e => {
                                            setSkipFampnn(e.target.checked);
                                            if (!e.target.checked) setFampnnCollectedPdbs('');
                                        }}
                                        className="w-4 h-4 rounded border-amber-600 bg-slate-800 text-amber-500 focus:ring-amber-500"
                                    />
                                    <span className="text-sm text-slate-300">Skip FAMPNN (use pre-existing sequenced PDBs)</span>
                                </label>
                                {skipFampnn && (
                                    <input
                                        type="text"
                                        value={fampnnCollectedPdbs}
                                        onChange={e => setFampnnCollectedPdbs(e.target.value)}
                                        placeholder="/path/to/fampnn/output/pdbs"
                                        className="w-full bg-slate-900 border border-amber-600/50 rounded-lg px-4 py-2 text-white text-sm focus:ring-2 focus:ring-amber-500 outline-none font-mono"
                                    />
                                )}
                            </div>
                        </>
                    )}

                    {!isRefinementMode && deNovoGenerator === 'boltzgen' && (
                        <div className="space-y-2 rounded-lg border border-amber-600/20 bg-amber-500/5 p-3">
                            <label className="flex items-center gap-2 cursor-pointer">
                                <input
                                    type="checkbox"
                                    checked={boltzgenReuseExisting}
                                    onChange={e => setBoltzgenReuseExisting(e.target.checked)}
                                    className="w-4 h-4 rounded border-amber-600 bg-slate-800 text-amber-500 focus:ring-amber-500"
                                />
                                <span className="text-sm text-slate-300">Reuse existing BoltzGen outputs when the output directory already contains a matching campaign</span>
                            </label>
                            <p className="text-xs text-slate-500">
                                Useful for recovery or repeated review passes against the same batch directory.
                            </p>
                        </div>
                    )}

                    {/* Custom Output Directory */}
                    <div className="space-y-2">
                        <label className="text-sm text-slate-400">Custom Output Directory (optional)</label>
                        <input
                            type="text"
                            value={customOutputDir}
                            onChange={e => setCustomOutputDir(e.target.value)}
                            placeholder="/path/to/bms_results/custom_run"
                            className="w-full bg-slate-900 border border-slate-700 rounded-lg px-4 py-2 text-white text-sm focus:ring-2 focus:ring-slate-500 outline-none font-mono"
                        />
                    </div>
                </div>
            )}
        </div>
        )}
        </div>
    );
};
