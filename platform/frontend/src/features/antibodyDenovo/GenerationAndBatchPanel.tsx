import { themedInsetStyle, themedPanelStyle, themedSelectedStyle } from './helpers';
import type { AntibodyDenovoController } from './useAntibodyDenovoController';

interface GenerationAndBatchPanelProps {
    controller: AntibodyDenovoController;
}

export const GenerationAndBatchPanel = ({ controller }: GenerationAndBatchPanelProps) => {
    const {
        deNovoGenerator, sectionHidden, numDesigns, setNumDesigns, seqDesigner,
        setSeqDesigner, fampnnConstraintMode, setFampnnConstraintMode, seqsPerDesign, setSeqsPerDesign,
        parallelMode, setParallelMode, designsPerJob, setDesignsPerJob, pdBsPerJob,
        setPdBsPerJob, seqsPerBoltzJob, setSeqsPerBoltzJob, qualitySettings, setQualitySettings,
        effectiveSeqDesigner, anyPpiFlowStageEnabled, showSequenceDesignerPanel, showOrchestratorPanel,
    } = controller;
    const { isRefinementMode, setRefinementPreset, setUseManualMutagenesis } = controller.refinement;
    const {
        boltzgenBatchSize, setBoltzgenBatchSize, boltzgenParallelMode, setBoltzgenParallelMode, boltzgenDesignsPerJob,
        setBoltzgenDesignsPerJob,
    } = controller.generators;
    return (
        <div hidden={sectionHidden('generation')} className="space-y-5">
        {/* Number of Backbones */}
        {!isRefinementMode && deNovoGenerator !== 'ppiflow' && (
            <div>
                <label className="block text-sm font-medium text-slate-400 mb-2">
                    {deNovoGenerator === 'boltzgen' ? 'Number of Designs' : 'Number of Backbones'}
                </label>
                <input
                    type="number"
                    value={numDesigns}
                    onChange={(e) => setNumDesigns(parseInt(e.target.value) || 10)}
                    min={1}
                    max={100}
                    className="w-32 bg-slate-900 border border-slate-700 rounded-lg px-4 py-2.5 text-white focus:ring-2 focus:ring-blue-500 outline-none"
                />
            </div>
        )}

        {/* Sequences per Design */}
        {showSequenceDesignerPanel && (
        <>
            <div>
                <label className="block text-sm font-medium text-slate-400 mb-2">
                    Sequences per Design
                    <span className="ml-2 text-xs text-slate-500 font-normal">({seqsPerDesign})</span>
                </label>
                <div className="flex items-center gap-4">
                    <input
                        type="range"
                        value={seqsPerDesign}
                        onChange={(e) => setSeqsPerDesign(parseInt(e.target.value))}
                        min={1}
                        max={64}
                        step={1}
                        className="flex-1 h-2 bg-slate-700 rounded-lg appearance-none cursor-pointer accent-blue-500"
                    />
                    <input
                        type="number"
                        value={seqsPerDesign}
                        onChange={(e) => setSeqsPerDesign(Math.max(1, Math.min(64, parseInt(e.target.value) || 8)))}
                        min={1}
                        max={64}
                        className="w-16 bg-slate-900 border border-slate-700 rounded-lg px-2 py-1 text-white text-center"
                    />
                </div>
                <p className="mt-1 text-xs text-slate-500">Number of sequence variants to generate per backbone design</p>
            </div>

            {/* Sequence Designer */}
            <div>
                <label className="block text-sm font-medium text-slate-400 mb-2">Sequence Designer</label>
                <div className="flex gap-3">
                    {([...(isRefinementMode ? (['none'] as const) : []), 'fampnn', 'caliby', ...(seqDesigner === 'antifold' ? (['antifold'] as const) : []), 'proteinmpnn'] as const).map((designer) => (
                        <button
                            key={designer}
                            onClick={() => {
                                setSeqDesigner(designer);
                                if (isRefinementMode) {
                                    setRefinementPreset('custom');
                                    setUseManualMutagenesis(false);
                                }
                            }}
                            className={`px-4 py-2 rounded-lg font-medium transition-all ${seqDesigner === designer
                                ? 'bg-blue-600 text-white'
                                : 'bg-slate-800 text-slate-400 hover:bg-slate-700'
                                }`}
                        >
                            {designer === 'none' ? 'SKIP' : designer === 'caliby' ? 'CALIBY' : designer.toUpperCase()}
                        </button>
                    ))}
                </div>
            </div>
        </>
        )}

        {showSequenceDesignerPanel && effectiveSeqDesigner === 'fampnn' && (
            <div>
                <label className="block text-sm font-medium text-slate-400 mb-2">FAMPNN Constraints</label>
                <div className="flex gap-3">
                    {(['generic', 'antibody'] as const).map((mode) => (
                        <button
                            key={mode}
                            onClick={() => setFampnnConstraintMode(mode)}
                            className={`px-4 py-2 rounded-lg font-medium transition-all ${fampnnConstraintMode === mode
                                ? 'bg-emerald-600 text-white'
                                : 'bg-slate-800 text-slate-400 hover:bg-slate-700'
                                }`}
                        >
                            {mode === 'generic' ? 'GENERIC' : 'ANTIBODY (CDR)'}
                        </button>
                    ))}
                </div>
                <p className="mt-1 text-xs text-slate-500">
                    Generic applies no fixed positions; Antibody uses CDR-aware constraints.
                </p>
            </div>
        )}

        {/* Validation Options - removed, now controlled via QualitySettingsPanel */}

        {/* Orchestrator Parallelism Settings */}
        {showOrchestratorPanel && (
        <div className="space-y-4 rounded-lg border p-4" style={themedPanelStyle}>
            {!isRefinementMode && deNovoGenerator === 'boltzgen' ? (
                <>
                    <div>
                        <h3 className="text-sm font-semibold text-[var(--text-primary)]">Batch &amp; Parallelization</h3>
                        <p className="mt-1 text-xs text-[var(--text-secondary)]">
                            Tune how the initial BoltzGen nanobody batch is chunked. These controls apply to the generator pass only; downstream refinement still happens after you reopen selected outputs.
                        </p>
                    </div>

                    <div className="grid grid-cols-1 gap-4 xl:grid-cols-2">
                        <div className="rounded-lg border p-3" style={themedInsetStyle}>
                            <label className="block text-sm font-medium text-[var(--text-primary)]">BoltzGen Batch Size</label>
                            <p className="mt-1 text-xs text-[var(--text-secondary)]">
                                Number of designs sampled per BoltzGen generator batch before the job moves to the next batch.
                            </p>
                            <div className="mt-3 flex items-center gap-3">
                                <input
                                    type="range"
                                    min="1"
                                    max="16"
                                    value={boltzgenBatchSize}
                                    onChange={(e) => setBoltzgenBatchSize(Math.max(1, parseInt(e.target.value) || 1))}
                                    className="flex-1 accent-amber-500"
                                />
                                <input
                                    type="number"
                                    min="1"
                                    max="64"
                                    value={boltzgenBatchSize}
                                    onChange={(e) => setBoltzgenBatchSize(Math.max(1, parseInt(e.target.value) || 1))}
                                    className="w-20 rounded-lg border border-slate-700 bg-slate-900 px-2 py-1 text-sm text-white"
                                />
                            </div>
                        </div>

                        <div className="rounded-lg border p-3" style={themedInsetStyle}>
                            <label className="block text-sm font-medium text-[var(--text-primary)]">Campaign Execution</label>
                            <p className="mt-1 text-xs text-[var(--text-secondary)]">
                                Choose whether the full batch runs as one BoltzGen campaign or is split into queue-managed child jobs for larger screens.
                            </p>
                            <div className="mt-3 flex gap-3">
                                <button
                                    type="button"
                                    onClick={() => setBoltzgenParallelMode(false)}
                                    className="rounded-lg border px-4 py-2 text-sm transition-colors"
                                    style={!boltzgenParallelMode ? themedSelectedStyle('var(--success)') : themedInsetStyle}
                                >
                                    Single Job
                                </button>
                                <button
                                    type="button"
                                    onClick={() => setBoltzgenParallelMode(true)}
                                    className="rounded-lg border px-4 py-2 text-sm transition-colors"
                                    style={boltzgenParallelMode ? themedSelectedStyle('var(--warning)') : themedInsetStyle}
                                >
                                    Child Jobs
                                </button>
                            </div>
                        </div>
                    </div>

                    {boltzgenParallelMode && (
                        <div className="rounded-lg border border-amber-500/20 bg-amber-500/5 p-4">
                            <div className="flex flex-col gap-3 lg:flex-row lg:items-center lg:justify-between">
                                <div>
                                    <div className="text-sm font-medium text-amber-200">BoltzGen Child-Job Chunking</div>
                                    <p className="mt-1 text-xs text-slate-400">
                                        Split large campaigns into queue-managed child jobs. Each child generates this many designs before the outputs are collected into the parent campaign.
                                    </p>
                                </div>
                                <div className="min-w-[260px] lg:max-w-sm">
                                    <label className="text-xs text-slate-500">Designs per child job</label>
                                    <input
                                        type="range"
                                        min="1"
                                        max="1000"
                                        value={boltzgenDesignsPerJob}
                                        onChange={(e) => setBoltzgenDesignsPerJob(Math.max(1, parseInt(e.target.value) || 1))}
                                        className="mt-2 w-full accent-amber-500"
                                    />
                                    <div className="mt-1 flex items-center justify-between text-xs text-slate-400">
                                        <span>1</span>
                                        <span className="font-medium text-amber-200">{boltzgenDesignsPerJob}</span>
                                        <span>1000</span>
                                    </div>
                                </div>
                            </div>
                        </div>
                    )}
                </>
            ) : !isRefinementMode && deNovoGenerator === 'ppiflow' ? (
                <>
                    <div>
                        <h3 className="text-sm font-semibold text-[var(--text-primary)]">Seeded Batch Execution</h3>
                        <p className="mt-1 text-xs text-[var(--text-secondary)]">
                            Seeded PPIFlow runs as a generator pass over the provided seed complexes. Downstream fanout happens after you shortlist and reopen outputs in Antibody Refinement.
                        </p>
                    </div>
                    <div className="rounded-lg border p-3" style={themedInsetStyle}>
                        <div className="text-sm font-medium text-[var(--text-primary)]">Per-seed sampling</div>
                        <p className="mt-1 text-xs text-[var(--text-secondary)]">
                            `Samples per seed` in the left column controls how many backbones PPIFlow generates for each seed complex. Use the review gate to prune the batch before unknown heavier downstream work.
                        </p>
                    </div>
                </>
            ) : (
                <>
                    <div>
                        <h3 className="text-sm font-semibold text-[var(--text-primary)]">Orchestrator Mode</h3>
                        <p className="mt-1 text-xs text-[var(--text-secondary)]">
                            Control how the de novo or refinement workflow fans work out across GPUs and child jobs.
                        </p>
                    </div>
                    <div className="flex gap-3">
                        <button
                            onClick={() => setParallelMode('standard')}
                            className={`px-4 py-2 rounded-lg font-medium transition-all ${parallelMode === 'standard'
                                ? 'bg-blue-600 text-white'
                                : 'bg-slate-800 text-slate-400 hover:bg-slate-700'
                                }`}
                        >
                            Nextflow Split
                        </button>
                        <button
                            onClick={() => setParallelMode('full_orchestrator')}
                            className={`px-4 py-2 rounded-lg font-medium transition-all ${parallelMode === 'full_orchestrator'
                                ? 'bg-orange-600 text-white'
                                : 'bg-slate-800 text-slate-400 hover:bg-slate-700'
                                }`}
                        >
                            Orchestrator Jobs
                        </button>
                    </div>
                    <p className="text-xs text-slate-500">
                        {parallelMode === 'standard'
                            ? 'Standard: split work across pinned GPUs within Nextflow.'
                            : 'Orchestrator: spawn child jobs that move through the GPU queue independently.'}
                    </p>

                    {anyPpiFlowStageEnabled && (
                        <div className="rounded-lg border border-teal-500/20 bg-teal-500/5 p-4">
                            <div className="flex flex-col gap-3 lg:flex-row lg:items-center lg:justify-between">
                                <div>
                                    <div className="text-sm font-medium text-teal-200">PPIFlow Child-Job Chunking</div>
                                    <p className="mt-1 text-xs text-slate-400">
                                        Both PPIFlow backbone refinement and PPIFlow maturation run through orchestrated child jobs, independent of the RFantibody/FAMPNN parallel mode above.
                                        This setting controls how many input PDBs each PPIFlow child processes serially on its assigned GPU.
                                    </p>
                                </div>
                                <div className="min-w-[260px] lg:max-w-sm">
                                    <label className="text-xs text-slate-500">PDBs per PPIFlow job</label>
                                    <input
                                        type="range"
                                        min="1"
                                        max="1000"
                                        value={qualitySettings.maturation_designs_per_job}
                                        onChange={(e) => setQualitySettings((current) => ({
                                            ...current,
                                            maturation_designs_per_job: parseInt(e.target.value),
                                        }))}
                                        className="mt-2 w-full accent-teal-500"
                                    />
                                    <div className="mt-1 flex items-center justify-between text-xs text-slate-400">
                                        <span>1</span>
                                        <span className="font-medium text-teal-200">{qualitySettings.maturation_designs_per_job}</span>
                                        <span>1000</span>
                                    </div>
                                </div>
                            </div>
                        </div>
                    )}

                    {parallelMode === 'full_orchestrator' && (
                        <div className="grid grid-cols-2 gap-4">
                            <div>
                                <label className="text-xs text-slate-500">Backbones per job</label>
                                <input
                                    type="range"
                                    min="1"
                                    max="1000"
                                    value={designsPerJob}
                                    onChange={(e) => setDesignsPerJob(parseInt(e.target.value))}
                                    className="w-full accent-orange-500"
                                />
                                <span className="text-sm text-slate-300">{designsPerJob}</span>
                            </div>
                            <div>
                                <label className="text-xs text-slate-500">PDBs per FAMPNN job</label>
                                <input
                                    type="range"
                                    min="1"
                                    max="1000"
                                    value={pdBsPerJob}
                                    onChange={(e) => setPdBsPerJob(parseInt(e.target.value))}
                                    className="w-full accent-orange-500"
                                />
                                <span className="text-sm text-slate-300">{pdBsPerJob}</span>
                            </div>
                            <div>
                                <label className="text-xs text-slate-500">Sequences per validation job</label>
                                <input
                                    type="range"
                                    min="1"
                                    max="1000"
                                    value={seqsPerBoltzJob}
                                    onChange={(e) => setSeqsPerBoltzJob(parseInt(e.target.value))}
                                    className="w-full accent-orange-500"
                                />
                                <span className="text-sm text-slate-300">{seqsPerBoltzJob}</span>
                            </div>
                        </div>
                    )}
                </>
            )}
        </div>
        )}

        </div>
    );
};
