import type { PPIFlowObjectiveMode } from '../../components/QualitySettingsPanel';
import type { AntibodyDenovoController } from './useAntibodyDenovoController';

interface PpiFlowGeneratorPanelProps {
    controller: AntibodyDenovoController;
}

export const PpiFlowGeneratorPanel = ({ controller }: PpiFlowGeneratorPanelProps) => {
    const { qualitySettings, setQualitySettings } = controller;
    const { selectedChain } = controller.target;
    const {
        ppiflowSeedComplexFile, setPpiflowSeedComplexFile, ppiflowSeedComplexPath, setPpiflowSeedComplexPath, ppiflowSeedInputDir,
        setPpiflowSeedInputDir, ppiflowSeedAntibodyChains, setPpiflowSeedAntibodyChains, ppiflowSeedAntigenChains, setPpiflowSeedAntigenChains,
    } = controller.generators;
    return (
        <div className="space-y-5">
            <div className="rounded-lg border border-slate-700/50 bg-slate-900/30 p-4">
                <div className="mb-3 flex items-center justify-between gap-3">
                    <div>
                        <h3 className="text-sm font-semibold text-slate-200">Seeded PPIFlow Generator</h3>
                        <p className="text-xs text-slate-500 mt-1">
                            Start from existing antibody-target complexes, run seeded partial-flow backbone generation, then reopen shortlisted outputs in Antibody Refinement.
                        </p>
                    </div>
                    <span className="rounded-full border border-teal-500/30 bg-teal-500/10 px-2.5 py-1 text-[11px] text-teal-200">
                        Core Step
                    </span>
                </div>

                <div className="space-y-3">
                    <label className="block text-xs text-slate-500">
                        Seed complex directory
                        <input
                            type="text"
                            value={ppiflowSeedInputDir}
                            onChange={(e) => setPpiflowSeedInputDir(e.target.value)}
                            placeholder="/path/to/seed_complexes"
                            className="mt-1 w-full rounded-lg border border-slate-700 bg-slate-900 px-3 py-2 text-sm text-white outline-none focus:ring-2 focus:ring-teal-500 font-mono"
                        />
                    </label>

                    <div className="rounded-lg border border-slate-700/60 bg-slate-950/40 p-3">
                        <div className="text-xs text-slate-500">Or upload one seed complex PDB</div>
                        <input
                            type="file"
                            accept=".pdb,.cif,.mmcif"
                            onChange={(e) => {
                                const file = e.target.files?.[0] || null;
                                setPpiflowSeedComplexFile(file);
                                if (file) {
                                    setPpiflowSeedComplexPath(null);
                                }
                            }}
                            className="mt-2 block w-full text-xs text-slate-300 file:mr-3 file:rounded-lg file:border-0 file:bg-teal-500/20 file:px-3 file:py-2 file:text-xs file:font-medium file:text-teal-100 hover:file:bg-teal-500/30"
                        />
                        {(ppiflowSeedComplexFile || ppiflowSeedComplexPath) && (
                            <div className="mt-2 text-[11px] text-slate-400">
                                {ppiflowSeedComplexFile
                                    ? `Queued upload: ${ppiflowSeedComplexFile.name}`
                                    : `Resolved seed path: ${ppiflowSeedComplexPath}`}
                            </div>
                        )}
                    </div>
                </div>

                <p className="mt-3 text-[11px] text-slate-500">
                    Seed complexes should already contain both antibody and antigen chains. The target structure and hotspots above remain useful context for campaign setup, but the generator itself runs from the seeded complex set.
                </p>
            </div>

            <div className="rounded-lg border border-slate-700/50 bg-slate-900/30 p-4">
                <div className="mb-3">
                    <h3 className="text-sm font-semibold text-slate-200">Chain Roles</h3>
                    <p className="text-xs text-slate-500 mt-1">
                        Tell PPIFlow which chains belong to the binder versus the antigen inside the seed complexes.
                    </p>
                </div>
                <div className="grid grid-cols-1 gap-3 sm:grid-cols-2">
                    <label className="text-xs text-slate-500">
                        Antibody chain(s)
                        <input
                            type="text"
                            value={ppiflowSeedAntibodyChains}
                            onChange={(e) => setPpiflowSeedAntibodyChains(e.target.value.toUpperCase())}
                            placeholder="H"
                            className="mt-1 w-full rounded-lg border border-slate-700 bg-slate-900 px-3 py-2 text-sm text-white outline-none focus:ring-2 focus:ring-teal-500"
                        />
                    </label>
                    <label className="text-xs text-slate-500">
                        Antigen chain(s)
                        <input
                            type="text"
                            value={ppiflowSeedAntigenChains}
                            onChange={(e) => setPpiflowSeedAntigenChains(e.target.value.toUpperCase())}
                            placeholder={selectedChain || 'A'}
                            className="mt-1 w-full rounded-lg border border-slate-700 bg-slate-900 px-3 py-2 text-sm text-white outline-none focus:ring-2 focus:ring-teal-500"
                        />
                    </label>
                </div>
            </div>

            <div className="rounded-lg border border-slate-700/50 bg-slate-900/30 p-4">
                <div className="mb-3">
                    <h3 className="text-sm font-semibold text-slate-200">PPIFlow Generator Controls</h3>
                    <p className="text-xs text-slate-500 mt-1">
                        Tune the seeded backbone-generation pass only. Sequence design, maturation, and validation stay in the shared refinement loop.
                    </p>
                </div>
                <div className="grid grid-cols-1 gap-3 sm:grid-cols-2">
                    <label className="text-xs text-slate-500">
                        Samples per seed
                        <input
                            type="number"
                            min={1}
                            max={64}
                            value={qualitySettings.ppiflow_samples_per_target}
                            onChange={(e) => setQualitySettings((current) => ({
                                ...current,
                                ppiflow_samples_per_target: Math.max(1, Number(e.target.value) || 1),
                            }))}
                            className="mt-1 w-full rounded-lg border border-slate-700 bg-slate-900 px-3 py-2 text-sm text-white outline-none focus:ring-2 focus:ring-teal-500"
                        />
                    </label>
                    <label className="text-xs text-slate-500">
                        Partial-flow start t
                        <input
                            type="number"
                            min={0}
                            max={1}
                            step={0.05}
                            value={qualitySettings.ppiflow_start_t}
                            onChange={(e) => setQualitySettings((current) => ({
                                ...current,
                                ppiflow_start_t: Math.max(0, Math.min(1, Number(e.target.value) || 0)),
                            }))}
                            className="mt-1 w-full rounded-lg border border-slate-700 bg-slate-900 px-3 py-2 text-sm text-white outline-none focus:ring-2 focus:ring-teal-500"
                        />
                    </label>
                    <label className="text-xs text-slate-500">
                        Objective mode
                        <select
                            value={qualitySettings.ppiflow_objective_mode}
                            onChange={(e) => setQualitySettings((current) => ({
                                ...current,
                                ppiflow_objective_mode: e.target.value as PPIFlowObjectiveMode,
                            }))}
                            className="mt-1 w-full rounded-lg border border-slate-700 bg-slate-900 px-3 py-2 text-sm text-white outline-none focus:ring-2 focus:ring-teal-500"
                        >
                            <option value="balanced">Balanced</option>
                            <option value="loop_epitope">Loop epitope</option>
                            <option value="loop_target">Loop target</option>
                            <option value="selected_interface">Selected interface</option>
                        </select>
                    </label>
                    <label className="text-xs text-slate-500">
                        Objective threshold
                        <input
                            type="number"
                            step={0.1}
                            value={qualitySettings.ppiflow_objective_threshold}
                            onChange={(e) => setQualitySettings((current) => ({
                                ...current,
                                ppiflow_objective_threshold: Number(e.target.value) || 0,
                            }))}
                            className="mt-1 w-full rounded-lg border border-slate-700 bg-slate-900 px-3 py-2 text-sm text-white outline-none focus:ring-2 focus:ring-teal-500"
                        />
                    </label>
                </div>
                <div className="mt-4 flex flex-wrap gap-4">
                    <label className="flex items-center gap-2 text-sm text-slate-300">
                        <input
                            type="checkbox"
                            checked={qualitySettings.ppiflow_require_anchors}
                            onChange={(e) => setQualitySettings((current) => ({
                                ...current,
                                ppiflow_require_anchors: e.target.checked,
                            }))}
                            className="h-4 w-4 rounded border-slate-700 bg-slate-900 text-teal-500 focus:ring-teal-500"
                        />
                        Require anchors
                    </label>
                    <label className="flex items-center gap-2 text-sm text-slate-300">
                        <input
                            type="checkbox"
                            checked={qualitySettings.ppiflow_rotamer_enrichment_enabled}
                            onChange={(e) => setQualitySettings((current) => ({
                                ...current,
                                ppiflow_rotamer_enrichment_enabled: e.target.checked,
                            }))}
                            className="h-4 w-4 rounded border-slate-700 bg-slate-900 text-teal-500 focus:ring-teal-500"
                        />
                        Rotamer enrichment
                    </label>
                </div>
                <p className="mt-3 text-[11px] text-slate-500">
                    The seeded batch stays generator-only here. Use the review gate to shortlist top candidates, then reopen them in Antibody Refinement for sequence design, maturation, and validation.
                </p>
            </div>
        </div>
    );
};
