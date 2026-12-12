import { MSA_POLICY } from '../../../lib/msaPolicy';
import { useResultsView } from '../resultsViewContext';

export function ManualMutagenesisModal() {
    const {
        setIterationMessage,
        showManualMutagenesisModal,
        setShowManualMutagenesisModal,
        manualMutagenesisConfig,
        setManualMutagenesisConfig,
        workflowOnlyRefinement,
        launchManualMutagenesisMutation,
        launchBusy,
        manualMutationSetCount,
        activeLaunchDesignCount,
        canLaunchWorkingSet,
    } = useResultsView();
    if (workflowOnlyRefinement || !showManualMutagenesisModal) return null;
    return (
        <div className="mb-4 rounded-xl border border-emerald-500/30 bg-slate-950/95 p-4 shadow-2xl">
            <div className="flex items-start justify-between gap-4">
                <div>
                    <div className="text-sm font-medium text-emerald-200">Manual Mutagenesis Round</div>
                    <p className="mt-1 text-xs text-slate-400">
                        Apply explicit substitution sets to one protein chain while preserving every other protein chain exactly as-is.
                    </p>
                </div>
                <button
                    type="button"
                    onClick={() => setShowManualMutagenesisModal(false)}
                    className="rounded-lg border border-slate-700 bg-slate-900/70 px-3 py-1.5 text-xs text-slate-300 transition-colors hover:border-slate-600"
                >
                    Close
                </button>
            </div>

            <div className="mt-4 grid gap-4 lg:grid-cols-[1.3fr_0.7fr]">
                <div className="space-y-4">
                    <label className="block text-xs text-slate-500">
                        Mutation sets
                        <textarea
                            value={manualMutagenesisConfig.mutation_sets_text}
                            onChange={(e) => setManualMutagenesisConfig((current) => ({
                                ...current,
                                mutation_sets_text: e.target.value,
                            }))}
                            placeholder={'One variant set per line\nS31Y\nS31Y,K58R'}
                            className="mt-1 h-40 w-full rounded-lg border border-slate-700 bg-slate-900 px-3 py-2 text-sm text-white focus:ring-2 focus:ring-emerald-500 outline-none"
                        />
                        <span className="mt-1 block text-[10px] text-slate-500">
                            Use one substitution set per line. Format each mutation as `W52A` or comma-separate multiple substitutions on a line.
                        </span>
                    </label>
                </div>

                <div className="space-y-4">
                    <label className="block text-xs text-slate-500">
                        Chain to mutate
                        <input
                            type="text"
                            value={manualMutagenesisConfig.chain_id || ''}
                            onChange={(e) => setManualMutagenesisConfig((current) => ({
                                ...current,
                                chain_id: e.target.value.toUpperCase().slice(0, 2),
                            }))}
                            placeholder="H"
                            className="mt-1 w-full rounded-lg border border-slate-700 bg-slate-900 px-3 py-2 text-sm text-white focus:ring-2 focus:ring-emerald-500 outline-none"
                        />
                        <span className="mt-1 block text-[10px] text-slate-500">
                            Leave blank only for single-chain designs. Antibody jobs default to the binder chain when available.
                        </span>
                    </label>

                    <div className="grid grid-cols-2 gap-3">
                        <label className="text-xs text-slate-500">
                            Validator
                            <select
                                value={manualMutagenesisConfig.predictor}
                                onChange={(e) => setManualMutagenesisConfig((current) => ({
                                    ...current,
                                    predictor: e.target.value === 'boltz2' ? 'boltz2' : 'protenix',
                                }))}
                                className="mt-1 w-full rounded-lg border border-slate-700 bg-slate-900 px-3 py-2 text-sm text-white focus:ring-2 focus:ring-emerald-500 outline-none"
                            >
                                <option value="protenix">Protenix</option>
                                <option value="boltz2">Boltz-2</option>
                            </select>
                        </label>

                        <label className="text-xs text-slate-500">
                            MSA provider
                            <select
                                value={manualMutagenesisConfig.msa_provider}
                                onChange={(e) => setManualMutagenesisConfig((current) => ({
                                    ...current,
                                    msa_provider: e.target.value as 'local' | 'colabfold_api' | 'neurosnap_api',
                                }))}
                                className="mt-1 w-full rounded-lg border border-slate-700 bg-slate-900 px-3 py-2 text-sm text-white focus:ring-2 focus:ring-emerald-500 outline-none"
                            >
                                <option value="local" disabled>Local search disabled — re-preview with API</option>
                                <option value="colabfold_api">{MSA_POLICY.label}</option>
                            <option value="neurosnap_api">Neurosnap API — external keyed service</option>
                            </select>
                        </label>
                    </div>

                    <div className="rounded-lg border border-slate-700/60 bg-slate-900/60 p-3 text-xs text-slate-400">
                        <div className="text-slate-200 font-medium mb-1">Launch summary</div>
                        <div>{activeLaunchDesignCount} input design{activeLaunchDesignCount === 1 ? '' : 's'}</div>
                        <div>{manualMutationSetCount} manual variant set{manualMutationSetCount === 1 ? '' : 's'}</div>
                        <div className="mt-1 text-emerald-200">
                            {activeLaunchDesignCount * manualMutationSetCount} total variant predictions
                        </div>
                        {manualMutagenesisConfig.msa_provider === 'colabfold_api' && (
                            <div className="mt-2 text-amber-300">
                                API batch search is blocked; no local fallback. {MSA_POLICY.disclosure}
                            </div>
                        )}
                    </div>

                    <div className="flex justify-end gap-2">
                        <button
                            type="button"
                            onClick={() => setShowManualMutagenesisModal(false)}
                            className="rounded-lg border border-slate-700 bg-slate-800/80 px-3 py-2 text-xs text-slate-300 transition-colors hover:border-slate-600"
                        >
                            Cancel
                        </button>
                        <button
                            type="button"
                            onClick={() => {
                                setIterationMessage(null);
                                launchManualMutagenesisMutation.mutate();
                            }}
                            disabled={launchBusy || !canLaunchWorkingSet || manualMutationSetCount === 0}
                            className="rounded-lg border border-emerald-500/40 bg-emerald-500/10 px-3 py-2 text-xs text-emerald-200 transition-colors hover:border-emerald-400 disabled:cursor-not-allowed disabled:opacity-50"
                        >
                            Launch Manual Mutation Round
                        </button>
                    </div>
                </div>
            </div>
        </div>
    );
}
