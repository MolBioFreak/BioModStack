import { FrameworkBrowser } from '../../components/FrameworkBrowser';
import { deriveBoltzgenScaffoldSelectionUpdate } from '../../components/antibodyDenovoBoltzgenScaffold';
import { DEFAULT_BOLTZGEN_ENSEMBLE, DEFAULT_BOLTZGEN_VHH_FRAMEWORK, themedInsetStyle, themedSelectedStyle } from './helpers';
import type { BoltzgenCheckpointMode, BoltzgenScaffoldSource } from './types';
import type { AntibodyDenovoController } from './useAntibodyDenovoController';

interface BoltzgenConfigPanelProps {
    controller: AntibodyDenovoController;
}

export const BoltzgenConfigPanel = ({ controller }: BoltzgenConfigPanelProps) => {
    const {
        sabdabFramework, setSabdabFramework, setParsedFrameworkChains, setShow3DViewer, viewerMode,
        setViewerMode, replaceFrameworkPdbUrl,
    } = controller.framework;
    const {
        boltzgenUseFrameworkTemplate, setBoltzgenUseFrameworkTemplate, boltzgenScaffoldSource, setBoltzgenScaffoldSource, boltzgenNanobodyFramework,
        setBoltzgenNanobodyFramework, boltzgenScaffoldLength, setBoltzgenScaffoldLength, boltzgenCdrH1Length, setBoltzgenCdrH1Length,
        boltzgenCdrH2Length, setBoltzgenCdrH2Length, boltzgenCdrH3Length, setBoltzgenCdrH3Length, showBoltzgenFrameworkBrowser,
        setShowBoltzgenFrameworkBrowser, boltzgenViewReferenceStructure, setBoltzgenViewReferenceStructure, boltzgenCheckpointMode, setBoltzgenCheckpointMode,
        boltzgenSkipInverseFolding, setBoltzgenSkipInverseFolding, boltzgenInverseFoldAvoid, setBoltzgenInverseFoldAvoid, boltzgenInverseFoldNumSequences,
        setBoltzgenInverseFoldNumSequences, boltzgenAvoidCysteine, setBoltzgenAvoidCysteine, boltzgenStepScale, setBoltzgenStepScale,
        boltzgenNoiseScale, setBoltzgenNoiseScale, boltzgenBudget, setBoltzgenBudget, boltzgenFilterBiased,
        setBoltzgenFilterBiased, boltzgenSizeBuckets, setBoltzgenSizeBuckets, showBoltzgenPreview, boltzgenPreview,
        boltzgenPreviewMutation,
    } = controller.generators;
    const { handleBoltzgenPreview } = controller.submission;
    return (
        <div className="space-y-5">
            <div className="rounded-lg border border-slate-700/50 bg-slate-900/30 p-4">
                <div className="flex items-center justify-between mb-3">
                    <div>
                        <h3 className="text-sm font-semibold text-slate-200">Antibody Framework</h3>
                        <p className="text-xs text-slate-500 mt-1">
                            Keep the same antibody shell as RFantibody, but drive the generator with native BoltzGen nanobody scaffold or sequence-template inputs.
                        </p>
                    </div>
                    <div className="flex items-center gap-2">
                        <button
                            type="button"
                            onClick={handleBoltzgenPreview}
                            disabled={boltzgenPreviewMutation.isPending}
                            className="rounded-lg border px-2.5 py-1 text-[11px] transition-colors disabled:opacity-50"
                            style={themedInsetStyle}
                        >
                            {boltzgenPreviewMutation.isPending ? 'Previewing...' : 'Preview Spec'}
                        </button>
                        <span className="rounded-full border border-amber-500/30 bg-amber-500/10 px-2.5 py-1 text-[11px] text-amber-200">
                            Core Step
                        </span>
                    </div>
                </div>

                <div className="grid grid-cols-2 gap-3 mb-4">
                    <button
                        type="button"
                        onClick={() => setBoltzgenUseFrameworkTemplate(true)}
                        className="rounded-lg border px-3 py-2 text-sm transition-colors"
                        style={boltzgenUseFrameworkTemplate ? themedSelectedStyle('var(--warning)') : themedInsetStyle}
                    >
                        Scaffold / Template
                    </button>
                    <button
                        type="button"
                        onClick={() => setBoltzgenUseFrameworkTemplate(false)}
                        className="rounded-lg border px-3 py-2 text-sm transition-colors"
                        style={!boltzgenUseFrameworkTemplate ? themedSelectedStyle('var(--accent-secondary)') : themedInsetStyle}
                    >
                        Full De Novo
                    </button>
                </div>

                {boltzgenUseFrameworkTemplate && (
                    <div className="mb-4 space-y-3">
                        <div className="grid grid-cols-1 gap-2 sm:grid-cols-3">
                            {[
                                ['default_ensemble', 'Default Ensemble', `${DEFAULT_BOLTZGEN_ENSEMBLE.join(', ')}`],
                                ['selected_scaffold', 'Selected Scaffold', 'One SAbDab/custom framework'],
                                ['sequence_template', 'Sequence Template', 'Legacy editable VHH sequence'],
                            ].map(([id, label, detail]) => (
                                <button
                                    key={id}
                                    type="button"
                                    onClick={() => setBoltzgenScaffoldSource(id as BoltzgenScaffoldSource)}
                                    className="rounded-lg border px-3 py-2 text-left text-sm transition-colors"
                                    style={boltzgenScaffoldSource === id ? themedSelectedStyle('var(--warning)') : themedInsetStyle}
                                >
                                    <div className="font-medium text-slate-200">{label}</div>
                                    <div className="text-[11px] text-slate-500">{detail}</div>
                                </button>
                            ))}
                        </div>

                        {boltzgenScaffoldSource === 'default_ensemble' && (
                            <div className="rounded-lg border border-amber-500/20 bg-amber-500/5 p-3 text-[11px] text-slate-400">
                                Curated nanobody ensemble. The backend hydrates scaffold-backed specs from {DEFAULT_BOLTZGEN_ENSEMBLE.join(', ')} and preserves their framework geometry while replacing the CDR loops.
                            </div>
                        )}

                        {boltzgenScaffoldSource === 'selected_scaffold' && (
                            <div>
                                <div className="mb-2 flex items-center justify-between gap-3">
                                    <div className="text-xs text-slate-500">SAbDab scaffold source</div>
                                    <button
                                        type="button"
                                        onClick={() => setShowBoltzgenFrameworkBrowser((current) => !current)}
                                        className="rounded-lg border px-2.5 py-1 text-[11px] transition-colors"
                                        style={showBoltzgenFrameworkBrowser ? themedSelectedStyle('var(--warning)') : themedInsetStyle}
                                    >
                                        {showBoltzgenFrameworkBrowser ? 'Hide SAbDab Browser' : 'Browse SAbDab'}
                                    </button>
                                </div>

                                <label className="mb-3 flex items-center gap-2 text-xs text-slate-400">
                                    <input
                                        type="checkbox"
                                        checked={boltzgenViewReferenceStructure}
                                        onChange={(e) => setBoltzgenViewReferenceStructure(e.target.checked)}
                                        className="h-4 w-4 rounded border-slate-700 bg-slate-900 text-amber-500 focus:ring-amber-500"
                                    />
                                    Open the selected reference structure in the framework viewer
                                </label>

                                {sabdabFramework?.pdbCode && (
                                    <div className="mb-3 flex items-center gap-2 text-xs">
                                        <span className="rounded border border-amber-500/30 bg-amber-500/10 px-2 py-1 text-amber-200">
                                            {sabdabFramework.pdbCode}
                                        </span>
                                        <button
                                            type="button"
                                            onClick={() => {
                                                setSabdabFramework(null);
                                                setBoltzgenNanobodyFramework(DEFAULT_BOLTZGEN_VHH_FRAMEWORK);
                                                replaceFrameworkPdbUrl(null);
                                                setParsedFrameworkChains([]);
                                                if (viewerMode === 'framework') {
                                                    setShow3DViewer(false);
                                                }
                                            }}
                                            className="text-slate-400 hover:text-red-400"
                                        >
                                            Clear
                                        </button>
                                    </div>
                                )}

                                {showBoltzgenFrameworkBrowser && (
                                    <div className="mb-3 rounded-lg border border-slate-700 bg-slate-900/60 p-3">
                                        <FrameworkBrowser
                                            onSelect={(framework) => {
                                                const scaffoldSelection = deriveBoltzgenScaffoldSelectionUpdate({
                                                    framework,
                                                    viewReferenceStructure: boltzgenViewReferenceStructure,
                                                });
                                                setSabdabFramework(framework);
                                                if (scaffoldSelection.nextFrameworkSequence) {
                                                    setBoltzgenNanobodyFramework(scaffoldSelection.nextFrameworkSequence);
                                                }
                                                if (scaffoldSelection.nextCdrH3Length) {
                                                    setBoltzgenCdrH3Length(scaffoldSelection.nextCdrH3Length);
                                                }
                                                if (scaffoldSelection.shouldOpenReferencePreview && scaffoldSelection.referencePdbUrl) {
                                                    replaceFrameworkPdbUrl(scaffoldSelection.referencePdbUrl);
                                                    setViewerMode('framework');
                                                    setShow3DViewer(true);
                                                } else {
                                                    replaceFrameworkPdbUrl(null);
                                                    setParsedFrameworkChains([]);
                                                    if (viewerMode === 'framework') {
                                                        setShow3DViewer(false);
                                                    }
                                                }
                                                setShowBoltzgenFrameworkBrowser(false);
                                            }}
                                            selectedFramework={sabdabFramework}
                                            showCustomUpload={false}
                                        />
                                    </div>
                                )}
                            </div>
                        )}

                        {boltzgenScaffoldSource === 'sequence_template' && (
                            <label className="block text-xs text-slate-500">
                                VHH framework sequence
                                <textarea
                                    value={boltzgenNanobodyFramework}
                                    onChange={(e) => setBoltzgenNanobodyFramework(e.target.value.toUpperCase().replace(/[^A-Z]/g, ''))}
                                    rows={3}
                                    className="mt-1 w-full rounded-lg border border-slate-700 bg-slate-900 px-3 py-2 text-sm text-white focus:ring-2 focus:ring-amber-500 outline-none"
                                />
                            </label>
                        )}
                    </div>
                )}
                <p className="mt-2 text-[11px] text-slate-500">
                    The target chain and selected epitope residues above feed the same batch-run-filter loop, but BoltzGen now owns the initial generator spec, filtering, and checkpoint settings in this section.
                </p>
            </div>

            <div className="rounded-lg border border-slate-700/50 bg-slate-900/30 p-4">
                <div className="mb-3">
                    <h3 className="text-sm font-semibold text-slate-200">CDR Loop Length Variability</h3>
                    <p className="text-xs text-slate-500 mt-1">
                        Configure the BoltzGen nanobody loop search space for the initial batch generation.
                    </p>
                </div>
                <div className="grid grid-cols-1 gap-3 sm:grid-cols-3">
                    {([
                        ['CDR-H1', boltzgenCdrH1Length, setBoltzgenCdrH1Length],
                        ['CDR-H2', boltzgenCdrH2Length, setBoltzgenCdrH2Length],
                        ['CDR-H3', boltzgenCdrH3Length, setBoltzgenCdrH3Length],
                    ] as Array<[string, string, React.Dispatch<React.SetStateAction<string>>]>).map(([label, value, setter]) => (
                        <label key={label} className="text-xs text-slate-500">
                            {label}
                            <input
                                type="text"
                                value={value}
                                onChange={(e) => setter(e.target.value)}
                                className="mt-1 w-full rounded-lg border border-slate-700 bg-slate-900 px-3 py-2 text-sm text-white focus:ring-2 focus:ring-amber-500 outline-none"
                                placeholder="e.g. 5-8"
                            />
                        </label>
                    ))}
                </div>
                <div className="mt-4">
                    <label className="text-xs text-slate-500">
                        Nanobody size envelope
                        <input
                            type="text"
                            value={boltzgenScaffoldLength}
                            onChange={(e) => setBoltzgenScaffoldLength(e.target.value)}
                            className="mt-1 w-full rounded-lg border border-slate-700 bg-slate-900 px-3 py-2 text-sm text-white focus:ring-2 focus:ring-amber-500 outline-none"
                            placeholder="e.g. 100-135"
                        />
                    </label>
                </div>
                <p className="mt-2 text-[11px] text-slate-500">
                    Keep the initial batch broad enough to seed a useful refinement set. Most campaigns should leave downstream modules off here, rank the batch outputs, then continue with the selected subset.
                </p>
            </div>

            <div className="rounded-lg border border-slate-700/50 bg-slate-900/30 p-4">
                <div className="mb-3">
                    <h3 className="text-sm font-semibold text-slate-200">BoltzGen Controls</h3>
                    <p className="text-xs text-slate-500 mt-1">
                        Late-alpha runtime controls wired directly into the BoltzGen launcher and filter pass.
                    </p>
                </div>
                <div className="grid grid-cols-1 gap-3 sm:grid-cols-2">
                    <label className="text-xs text-slate-500">
                        Checkpoint mode
                        <select
                            value={boltzgenCheckpointMode}
                            onChange={(e) => setBoltzgenCheckpointMode(e.target.value as BoltzgenCheckpointMode)}
                            className="mt-1 w-full rounded-lg border border-slate-700 bg-slate-900 px-3 py-2 text-sm text-white outline-none focus:ring-2 focus:ring-amber-500"
                        >
                            <option value="both">Both checkpoints</option>
                            <option value="diverse">Diverse only</option>
                            <option value="adherence">Adherence only</option>
                        </select>
                    </label>
                    <label className="text-xs text-slate-500">
                        Inverse-fold sequences
                        <input
                            type="number"
                            min={1}
                            value={boltzgenInverseFoldNumSequences}
                            onChange={(e) => setBoltzgenInverseFoldNumSequences(Math.max(1, Number(e.target.value) || 1))}
                            className="mt-1 w-full rounded-lg border border-slate-700 bg-slate-900 px-3 py-2 text-sm text-white outline-none focus:ring-2 focus:ring-amber-500"
                        />
                    </label>
                    <label className="text-xs text-slate-500">
                        Inverse-fold avoid AA set
                        <input
                            type="text"
                            value={boltzgenInverseFoldAvoid}
                            onChange={(e) => setBoltzgenInverseFoldAvoid(e.target.value.toUpperCase().replace(/[^A-Z]/g, ''))}
                            placeholder="e.g. CM"
                            className="mt-1 w-full rounded-lg border border-slate-700 bg-slate-900 px-3 py-2 text-sm text-white outline-none focus:ring-2 focus:ring-amber-500"
                        />
                    </label>
                    <label className="text-xs text-slate-500">
                        Diversity budget
                        <input
                            type="number"
                            min={1}
                            value={boltzgenBudget}
                            onChange={(e) => setBoltzgenBudget(e.target.value ? Math.max(1, Number(e.target.value) || 1) : '')}
                            className="mt-1 w-full rounded-lg border border-slate-700 bg-slate-900 px-3 py-2 text-sm text-white outline-none focus:ring-2 focus:ring-amber-500"
                        />
                    </label>
                    <label className="text-xs text-slate-500">
                        Step scale
                        <input
                            type="number"
                            min={0}
                            step={0.01}
                            value={boltzgenStepScale}
                            onChange={(e) => setBoltzgenStepScale(e.target.value ? Number(e.target.value) : '')}
                            className="mt-1 w-full rounded-lg border border-slate-700 bg-slate-900 px-3 py-2 text-sm text-white outline-none focus:ring-2 focus:ring-amber-500"
                        />
                    </label>
                    <label className="text-xs text-slate-500">
                        Noise scale
                        <input
                            type="number"
                            min={0}
                            step={0.01}
                            value={boltzgenNoiseScale}
                            onChange={(e) => setBoltzgenNoiseScale(e.target.value ? Number(e.target.value) : '')}
                            className="mt-1 w-full rounded-lg border border-slate-700 bg-slate-900 px-3 py-2 text-sm text-white outline-none focus:ring-2 focus:ring-amber-500"
                        />
                    </label>
                    <label className="text-xs text-slate-500 sm:col-span-2">
                        Size buckets
                        <input
                            type="text"
                            value={boltzgenSizeBuckets}
                            onChange={(e) => setBoltzgenSizeBuckets(e.target.value)}
                            placeholder="1-5:4 6-10:8 11-18:8"
                            className="mt-1 w-full rounded-lg border border-slate-700 bg-slate-900 px-3 py-2 text-sm text-white outline-none focus:ring-2 focus:ring-amber-500"
                        />
                    </label>
                </div>
                <div className="mt-4 flex flex-wrap gap-4">
                    <label className="flex items-center gap-2 text-sm text-slate-300">
                        <input
                            type="checkbox"
                            checked={boltzgenSkipInverseFolding}
                            onChange={(e) => setBoltzgenSkipInverseFolding(e.target.checked)}
                            className="h-4 w-4 rounded border-slate-700 bg-slate-900 text-amber-500 focus:ring-amber-500"
                        />
                        Skip inverse folding
                    </label>
                    <label className="flex items-center gap-2 text-sm text-slate-300">
                        <input
                            type="checkbox"
                            checked={boltzgenAvoidCysteine}
                            onChange={(e) => setBoltzgenAvoidCysteine(e.target.checked)}
                            className="h-4 w-4 rounded border-slate-700 bg-slate-900 text-amber-500 focus:ring-amber-500"
                        />
                        Avoid cysteine
                    </label>
                    <label className="flex items-center gap-2 text-sm text-slate-300">
                        <input
                            type="checkbox"
                            checked={boltzgenFilterBiased}
                            onChange={(e) => setBoltzgenFilterBiased(e.target.checked)}
                            className="h-4 w-4 rounded border-slate-700 bg-slate-900 text-amber-500 focus:ring-amber-500"
                        />
                        Filter biased compositions
                    </label>
                </div>
            </div>

            {showBoltzgenPreview && boltzgenPreview && (
                <div className="rounded-lg border border-slate-700/50 bg-slate-900/30 p-4">
                    <div className="mb-3 flex items-center justify-between gap-3">
                        <div>
                            <h3 className="text-sm font-semibold text-slate-200">BoltzGen Preflight</h3>
                            <p className="text-xs text-slate-500 mt-1">
                                Generated design spec plus `boltzgen check` status from the current nanobody settings.
                            </p>
                        </div>
                        <span className={`rounded-full px-2.5 py-1 text-[11px] ${boltzgenPreview.check_ok ? 'border border-emerald-500/30 bg-emerald-500/10 text-emerald-200' : 'border border-amber-500/30 bg-amber-500/10 text-amber-200'}`}>
                            {boltzgenPreview.check_ok ? 'Check Passed' : 'Check Pending / Warn'}
                        </span>
                    </div>
                    {boltzgenPreview.notes?.length > 0 && (
                        <div className="mb-3 rounded-lg border border-slate-700 bg-slate-950/60 p-3 text-[11px] text-slate-400">
                            {boltzgenPreview.notes.join(' | ')}
                        </div>
                    )}
                    {boltzgenPreview.scaffold_specs?.length > 0 && (
                        <div className="mb-3 flex flex-wrap gap-2 text-[11px]">
                            {boltzgenPreview.scaffold_specs.map((spec, index) => (
                                <span key={`${spec.name || spec.path || index}`} className="rounded border border-amber-500/30 bg-amber-500/10 px-2 py-1 text-amber-200">
                                    {spec.name || spec.path || `scaffold_${index + 1}`}
                                </span>
                            ))}
                        </div>
                    )}
                    <pre className="max-h-80 overflow-auto rounded-lg border border-slate-700 bg-slate-950/80 p-3 text-[11px] text-slate-200">{boltzgenPreview.yaml_text}</pre>
                    {(boltzgenPreview.check_stdout || boltzgenPreview.check_stderr) && (
                        <pre className="mt-3 max-h-48 overflow-auto rounded-lg border border-slate-700 bg-slate-950/80 p-3 text-[11px] text-slate-400">{[boltzgenPreview.check_stdout, boltzgenPreview.check_stderr].filter(Boolean).join('\n\n')}</pre>
                    )}
                </div>
            )}
        </div>
    );
};
