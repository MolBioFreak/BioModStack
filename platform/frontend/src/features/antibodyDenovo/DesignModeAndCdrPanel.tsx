import { DesignModeSelector } from '../../components/DesignModeSelector';
import { FrameworkEditor } from '../../components/FrameworkEditor';
import { CDRRangeSelector } from '../../components/CDRRangeSelector';
import { DEFAULT_RFA_LOOP_LENGTH_RANGES, normalizeRfScreeningScope } from './helpers';
import type { AntibodyDenovoController } from './useAntibodyDenovoController';

interface DesignModeAndCdrPanelProps {
    controller: AntibodyDenovoController;
}

export const DesignModeAndCdrPanel = ({ controller }: DesignModeAndCdrPanelProps) => {
    const {
        designMode, setDesignMode, selectedCDRLoops, setSelectedCDRLoops, protectTetrad,
        setProtectTetrad, rfantibodyLoopLengthMode, setRfantibodyLoopLengthMode, rfantibodyLoopLengthRanges, setRfantibodyLoopLengthRanges,
        enableRfantibodyFilter, setEnableRfantibodyFilter, rfantibodyScreenReferenceScope, setRfantibodyScreenReferenceScope, rfantibodyMinEpitopeContacts,
        setRfantibodyMinEpitopeContacts, rfantibodyMaxEpitopeDistance, setRfantibodyMaxEpitopeDistance, rfantibodyMinTargetContacts, setRfantibodyMinTargetContacts,
        rfantibodyMaxTargetDistance, setRfantibodyMaxTargetDistance, rfantibodyMaxEpitopeCentroidDistance, setRfantibodyMaxEpitopeCentroidDistance, rfantibodyContactDistanceThreshold,
        setRfantibodyContactDistanceThreshold, rfantibodyTargetContactDistanceThreshold, setRfantibodyTargetContactDistanceThreshold, rfantibodyScopeLabel, manualCDRDefinitions,
        setManualCDRDefinitions, showCDREditor, setShowCDREditor, targetDnaSeq, setTargetDnaSeq,
        showDnaInput, setShowDnaInput,
    } = controller;
    const { isRefinementMode } = controller.refinement;
    const {
        frameworkType, frameworkProtection, setFrameworkProtection, availableDesignLoops, cdrEditorChains,
        cdrEditorActiveChain,
    } = controller.framework;
    return (
        <>
        {/* Optional DNA/RNA Sequence for Complex Prediction */}
        {!isRefinementMode && (
            <div className="bg-slate-900/30 border border-slate-700/50 rounded-lg p-4">
                <div className="flex items-center justify-between mb-3">
                    <div>
                        <h4 className="text-sm font-medium text-slate-300">DNA/RNA Binding Partner (Optional)</h4>
                        <p className="text-xs text-slate-500">For proteins that form optimal structures when bound to nucleic acid</p>
                    </div>
                    <button
                        onClick={() => setShowDnaInput(!showDnaInput)}
                        className={`px-3 py-1.5 rounded-lg text-xs font-medium transition-colors ${showDnaInput
                            ? 'bg-cyan-500/20 text-cyan-400 border border-cyan-500/30'
                            : 'bg-slate-700/50 text-slate-400 hover:bg-slate-600/50'
                            }`}
                    >
                        {showDnaInput ? 'Enabled' : '+ Add DNA/RNA'}
                    </button>
                </div>
                {showDnaInput && (
                    <div className="mt-3">
                        <textarea
                            value={targetDnaSeq}
                            onChange={(e) => setTargetDnaSeq(e.target.value.toUpperCase().replace(/[^ATGCU\s]/gi, ''))}
                            placeholder="Enter DNA (ATGC) or RNA (AUGC) sequence..."
                            className="w-full bg-slate-900 border border-slate-700 rounded-lg px-4 py-2.5 text-white font-mono text-sm focus:ring-2 focus:ring-cyan-500 outline-none h-24 resize-none"
                        />
                        <div className="flex items-center justify-between mt-2">
                            <p className="text-xs text-slate-500">
                                {targetDnaSeq.replace(/\s/g, '').length > 0
                                    ? `${targetDnaSeq.replace(/\s/g, '').length} nucleotides`
                                    : 'DNA sequence for protein-DNA complex prediction'
                                }
                            </p>
                            {targetDnaSeq && (
                                <span className="text-xs text-cyan-400">Complex prediction will precede antibody design</span>
                            )}
                        </div>
                    </div>
                )}
            </div>
        )}

        {/* Design Mode Selector */}
        <div className="space-y-3">
            {isRefinementMode && (
                <div className="rounded-lg border border-cyan-500/20 bg-cyan-500/5 px-4 py-3 text-xs text-cyan-100">
                    Refinement mode reuses the selected backbone inputs. The design-mode controls here affect downstream redesign steps like FAMPNN and PPIFlow rather than RFantibody backbone generation.
                </div>
            )}
            <DesignModeSelector
                mode={designMode}
                onModeChange={setDesignMode}
                selectedLoops={selectedCDRLoops}
                onLoopsChange={setSelectedCDRLoops}
                protectTetrad={protectTetrad}
                onProtectTetradChange={setProtectTetrad}
                frameworkType={frameworkType}
            />
        </div>

        {!isRefinementMode ? (
            <div className="bg-slate-900/30 border border-slate-700/50 rounded-lg p-4 space-y-4">
                    <div>
                        <h3 className="text-sm font-semibold text-slate-200">Initial Loop Length Variability</h3>
                        <p className="text-xs text-slate-500 mt-1">
                            Control RFantibody’s initial CDR loop-length search space independently from the downstream manual CDR position map used by FAMPNN.
                        </p>
                    </div>

                    <div className="grid grid-cols-2 gap-3">
                        <button
                            type="button"
                            onClick={() => setRfantibodyLoopLengthMode('defaults')}
                            className={`rounded-lg border px-3 py-2 text-sm transition-colors ${rfantibodyLoopLengthMode === 'defaults'
                                ? 'border-emerald-400 bg-emerald-400/10 text-emerald-300'
                                : 'border-slate-700 bg-slate-800/60 text-slate-300 hover:border-slate-600'
                                }`}
                        >
                            Default Ranges
                        </button>
                        <button
                            type="button"
                            onClick={() => setRfantibodyLoopLengthMode('custom_ranges')}
                            className={`rounded-lg border px-3 py-2 text-sm transition-colors ${rfantibodyLoopLengthMode === 'custom_ranges'
                                ? 'border-cyan-400 bg-cyan-400/10 text-cyan-300'
                                : 'border-slate-700 bg-slate-800/60 text-slate-300 hover:border-slate-600'
                                }`}
                        >
                            Custom Ranges
                        </button>
                    </div>

                    <p className="text-xs text-slate-500">
                        {rfantibodyLoopLengthMode === 'defaults'
                            ? 'Use RFantibody’s standard loop-length priors for the selected CDRs.'
                            : 'Expand or tighten the initial de novo backbone search space per selected loop. This affects RFantibody generation, not the later fixed-position FAMPNN constraint map.'}
                    </p>

                    {rfantibodyLoopLengthMode === 'custom_ranges' && (
                        <div className="grid grid-cols-1 sm:grid-cols-2 gap-3">
                            {Array.from(selectedCDRLoops)
                                .sort()
                                .filter((loopId) => availableDesignLoops.includes(loopId))
                                .map((loopId) => {
                                    const range = rfantibodyLoopLengthRanges[loopId] || DEFAULT_RFA_LOOP_LENGTH_RANGES[loopId];
                                    return (
                                        <div key={loopId} className="rounded-lg border border-slate-700/60 bg-slate-950/40 p-3">
                                            <div className="flex items-center justify-between mb-2">
                                                <div className="text-sm font-medium text-slate-200">{loopId}</div>
                                                <div className="text-[11px] text-slate-500">
                                                    default {DEFAULT_RFA_LOOP_LENGTH_RANGES[loopId]?.min}
                                                    {DEFAULT_RFA_LOOP_LENGTH_RANGES[loopId]?.max !== DEFAULT_RFA_LOOP_LENGTH_RANGES[loopId]?.min
                                                        ? `-${DEFAULT_RFA_LOOP_LENGTH_RANGES[loopId]?.max}`
                                                        : ''}
                                                </div>
                                            </div>
                                            <div className="grid grid-cols-2 gap-3">
                                                <label className="text-xs text-slate-500">
                                                    Min
                                                    <input
                                                        type="number"
                                                        min={1}
                                                        value={range.min}
                                                        onChange={(e) => {
                                                            const min = Math.max(1, Number(e.target.value) || 1);
                                                            setRfantibodyLoopLengthRanges((current) => ({
                                                                ...current,
                                                                [loopId]: {
                                                                    min,
                                                                    max: Math.max(min, current[loopId]?.max ?? DEFAULT_RFA_LOOP_LENGTH_RANGES[loopId]?.max ?? min),
                                                                },
                                                            }));
                                                        }}
                                                        className="mt-1 w-full rounded-lg border border-slate-700 bg-slate-900 px-3 py-2 text-sm text-white focus:ring-2 focus:ring-cyan-500 outline-none"
                                                    />
                                                </label>
                                                <label className="text-xs text-slate-500">
                                                    Max
                                                    <input
                                                        type="number"
                                                        min={range.min}
                                                        value={range.max}
                                                        onChange={(e) => {
                                                            const max = Math.max(range.min, Number(e.target.value) || range.min);
                                                            setRfantibodyLoopLengthRanges((current) => ({
                                                                ...current,
                                                                [loopId]: {
                                                                    min: current[loopId]?.min ?? DEFAULT_RFA_LOOP_LENGTH_RANGES[loopId]?.min ?? 1,
                                                                    max,
                                                                },
                                                            }));
                                                        }}
                                                        className="mt-1 w-full rounded-lg border border-slate-700 bg-slate-900 px-3 py-2 text-sm text-white focus:ring-2 focus:ring-cyan-500 outline-none"
                                                    />
                                                </label>
                                            </div>
                                        </div>
                                    );
                                })}
                        </div>
                    )}
                </div>
        ) : (
            <div className="rounded-lg border border-slate-700/50 bg-slate-900/30 p-4 text-xs text-slate-400">
                RFantibody loop-length variability is only used for de novo backbone generation. In refinement mode, use{' '}
                <span className="text-fuchsia-300">Manual mutagenesis methodology &rarr; CDR indels</span>{' '}
                when you want loop insertions/deletions and downstream backbone rebuilding.
            </div>
        )}

        {!isRefinementMode && (
            <div className="bg-slate-900/30 border border-slate-700/50 rounded-lg p-4 space-y-4">
                <div>
                    <h3 className="text-sm font-semibold text-slate-200">
                        {isRefinementMode ? 'Optional Input Re-screening' : 'RFantibody Backbone Screening'}
                    </h3>
                    <p className="text-xs text-slate-500 mt-1">
                        {isRefinementMode
                            ? 'Re-screen selected inputs before downstream refinement. Turn off if already curated.'
                            : 'Optional coarse contact screen before expensive downstream stages.'}
                    </p>
                </div>

                <label className="flex items-center justify-between rounded-lg border border-slate-700/50 bg-slate-950/40 px-3 py-2 text-sm text-slate-300">
                    <span>{isRefinementMode ? 'Re-screen Selected Inputs' : 'Enable Automatic Screening'}</span>
                    <input
                        type="checkbox"
                        checked={enableRfantibodyFilter}
                        onChange={(e) => setEnableRfantibodyFilter(e.target.checked)}
                        className="rounded border-slate-600 bg-slate-900 text-emerald-500 focus:ring-emerald-500"
                    />
                </label>

                <label className="text-xs text-slate-500">
                    Screening reference scope
                    <select
                        value={rfantibodyScreenReferenceScope}
                        onChange={(e) => setRfantibodyScreenReferenceScope(normalizeRfScreeningScope(e.target.value))}
                        className="mt-1 w-full rounded-lg border border-slate-700 bg-slate-900 px-3 py-2 text-sm text-white focus:ring-2 focus:ring-emerald-500 outline-none"
                    >
                        <option value="cdr_loops">CDR loops</option>
                        <option value="whole_antibody">Whole antibody</option>
                    </select>
                    <span className="mt-1 block text-[11px] text-slate-500">
                        Headline screening metrics and review defaults will follow the selected reference. Use `CDR loops` as the default screen, then switch to `Whole antibody` when you want to inspect framework-mediated nanobody engagement.
                    </span>
                </label>

                <div className="grid grid-cols-1 gap-3 sm:grid-cols-2">
                    <label className="text-xs text-slate-500">
                        Min {rfantibodyScopeLabel} epitope contacts
                        <input
                            type="number"
                            min={0}
                            step={1}
                            value={rfantibodyMinEpitopeContacts}
                            onChange={(e) => setRfantibodyMinEpitopeContacts(Math.max(0, Number(e.target.value) || 0))}
                            disabled={!enableRfantibodyFilter}
                            className="mt-1 w-full rounded-lg border border-slate-700 bg-slate-900 px-3 py-2 text-sm text-white focus:ring-2 focus:ring-emerald-500 outline-none disabled:opacity-50"
                        />
                    </label>
                    <label className="text-xs text-slate-500">
                        Max {rfantibodyScopeLabel} epitope distance (A)
                        <input
                            type="number"
                            min={0}
                            step={0.5}
                            value={rfantibodyMaxEpitopeDistance}
                            onChange={(e) => setRfantibodyMaxEpitopeDistance(Math.max(0, Number(e.target.value) || 0))}
                            disabled={!enableRfantibodyFilter}
                            className="mt-1 w-full rounded-lg border border-slate-700 bg-slate-900 px-3 py-2 text-sm text-white focus:ring-2 focus:ring-emerald-500 outline-none disabled:opacity-50"
                        />
                    </label>
                    <label className="text-xs text-slate-500">
                        Min {rfantibodyScopeLabel} target contacts
                        <input
                            type="number"
                            min={0}
                            step={1}
                            value={rfantibodyMinTargetContacts}
                            onChange={(e) => setRfantibodyMinTargetContacts(Math.max(0, Number(e.target.value) || 0))}
                            disabled={!enableRfantibodyFilter}
                            className="mt-1 w-full rounded-lg border border-slate-700 bg-slate-900 px-3 py-2 text-sm text-white focus:ring-2 focus:ring-emerald-500 outline-none disabled:opacity-50"
                        />
                    </label>
                    <label className="text-xs text-slate-500">
                        Max {rfantibodyScopeLabel} target distance (A)
                        <input
                            type="number"
                            min={0}
                            step={0.5}
                            value={rfantibodyMaxTargetDistance}
                            onChange={(e) => setRfantibodyMaxTargetDistance(Math.max(0, Number(e.target.value) || 0))}
                            disabled={!enableRfantibodyFilter}
                            className="mt-1 w-full rounded-lg border border-slate-700 bg-slate-900 px-3 py-2 text-sm text-white focus:ring-2 focus:ring-emerald-500 outline-none disabled:opacity-50"
                        />
                    </label>
                    <label className="text-xs text-slate-500">
                        Max {rfantibodyScopeLabel} epitope centroid distance (A)
                        <input
                            type="number"
                            min={0}
                            step={0.5}
                            value={rfantibodyMaxEpitopeCentroidDistance}
                            onChange={(e) => setRfantibodyMaxEpitopeCentroidDistance(Math.max(0, Number(e.target.value) || 0))}
                            disabled={!enableRfantibodyFilter}
                            className="mt-1 w-full rounded-lg border border-slate-700 bg-slate-900 px-3 py-2 text-sm text-white focus:ring-2 focus:ring-emerald-500 outline-none disabled:opacity-50"
                        />
                    </label>
                </div>

                <div className="grid grid-cols-1 gap-3 sm:grid-cols-2">
                    <label className="text-xs text-slate-500">
                        {rfantibodyScopeLabel} epitope contact cutoff (A)
                        <input
                            type="number"
                            min={0}
                            step={0.5}
                            value={rfantibodyContactDistanceThreshold}
                            onChange={(e) => setRfantibodyContactDistanceThreshold(Math.max(0, Number(e.target.value) || 0))}
                            disabled={!enableRfantibodyFilter}
                            className="mt-1 w-full rounded-lg border border-slate-700 bg-slate-900 px-3 py-2 text-sm text-white focus:ring-2 focus:ring-emerald-500 outline-none disabled:opacity-50"
                        />
                    </label>
                    <label className="text-xs text-slate-500">
                        {rfantibodyScopeLabel} target contact cutoff (A)
                        <input
                            type="number"
                            min={0}
                            step={0.5}
                            value={rfantibodyTargetContactDistanceThreshold}
                            onChange={(e) => setRfantibodyTargetContactDistanceThreshold(Math.max(0, Number(e.target.value) || 0))}
                            disabled={!enableRfantibodyFilter}
                            className="mt-1 w-full rounded-lg border border-slate-700 bg-slate-900 px-3 py-2 text-sm text-white focus:ring-2 focus:ring-emerald-500 outline-none disabled:opacity-50"
                        />
                    </label>
                </div>

                <p className="text-xs text-slate-500">
                    Defaults: CDR loops, 1 epitope contact @8 A, 3 target contacts @12 A. Switch scope only when framework engagement should count.
                </p>
            </div>
        )}

        {/* Manual CDR Definition - Toggle */}
        {!isRefinementMode && designMode === 'cdr_only' && (
            <div className="bg-slate-900/30 border border-slate-700/50 rounded-lg p-4">
                <div className="flex items-center justify-between mb-3">
                    <div>
                        <h3 className="text-sm font-semibold text-slate-200">Custom CDR Positions</h3>
                        <p className="text-xs text-slate-500 mt-0.5">
                            Define custom loop positions instead of IMGT defaults
                        </p>
                    </div>
                    <button
                        onClick={() => setShowCDREditor(!showCDREditor)}
                        className={`text-xs px-3 py-1.5 rounded transition-colors ${showCDREditor
                            ? 'bg-blue-600 text-white'
                            : 'bg-slate-700 text-slate-300 hover:bg-slate-600'
                            }`}
                    >
                        {showCDREditor ? 'Use Defaults' : 'Define Manually'}
                    </button>
                </div>
                {showCDREditor && cdrEditorChains.length > 0 && (
                    <CDRRangeSelector
                        chains={cdrEditorChains}
                        cdrDefinitions={manualCDRDefinitions}
                        onDefinitionsChange={setManualCDRDefinitions}
                        activeChain={cdrEditorActiveChain}
                    />
                )}
                {showCDREditor && cdrEditorChains.length === 0 && (
                    <p className="text-sm text-amber-400 italic">
                        {frameworkType === 'sabdab'
                            ? 'Select and parse a SAbDab framework first to map CDR positions correctly.'
                            : frameworkType === 'custom'
                                ? 'Upload and parse a custom framework PDB first to map CDR positions correctly.'
                                : 'Manual CDR mapping requires a parsed framework (SAbDab or Custom).'}
                    </p>
                )}
                {manualCDRDefinitions.length > 0 && !showCDREditor && (
                    <p className="text-xs text-emerald-400">
                        ✓ {manualCDRDefinitions.length} custom CDR(s) defined
                    </p>
                )}
            </div>
        )}

        {/* Framework Editor - shown for framework_allowed and full_design modes */}
        {!isRefinementMode && (designMode === 'framework_allowed' || designMode === 'full_design') && (
            <div className="bg-slate-900/30 border border-slate-700/50 rounded-lg p-4">
                <FrameworkEditor
                    state={frameworkProtection}
                    onChange={setFrameworkProtection}
                    frameworkType={frameworkType}
                    compact={true}
                />
                <p className="mt-2 text-xs text-slate-500">
                    Configure which framework positions should remain fixed during sequence design.
                    Protected positions will not be mutated by FAMPNN/ProteinMPNN.
                </p>
            </div>
        )}

        </>
    );
};
