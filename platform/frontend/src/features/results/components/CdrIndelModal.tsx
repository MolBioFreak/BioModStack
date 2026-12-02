import { MSA_POLICY } from '../../../lib/msaPolicy';
import { useResultsView } from '../resultsViewContext';

export function CdrIndelModal() {
    const {
        setIterationMessage,
        isAntibodyContext,
        availableCdrLoopIds,
        showCdrIndelModal,
        setShowCdrIndelModal,
        cdrIndelConfig,
        setCdrIndelConfig,
        pipelineOverrides,
        frustratometerSettings,
        workflowOnlyRefinement,
        showParamOverrides,
        launchIterationMutation,
        launchBusy,
        activeLaunchDesignCount,
        canLaunchWorkingSet,
    } = useResultsView();
    if (workflowOnlyRefinement || !showCdrIndelModal || !isAntibodyContext) return null;
    return (
        <div className="mb-4 rounded-xl border border-fuchsia-500/30 bg-slate-950/95 p-4 shadow-2xl">
            <div className="flex items-start justify-between gap-4">
                <div>
                    <div className="text-sm font-medium text-fuchsia-200">CDR Indel Round</div>
                    <p className="mt-1 text-xs text-slate-400">
                        Generate explicit insertion/deletion variants on the selected CDR loops, preserve the full complex context, then launch a new validation round.
                    </p>
                </div>
                <button
                    type="button"
                    onClick={() => setShowCdrIndelModal(false)}
                    className="rounded-lg border border-slate-700 bg-slate-800/80 px-3 py-1.5 text-xs text-slate-300 transition-colors hover:border-slate-600"
                >
                    Close
                </button>
            </div>

            <div className="mt-4 grid grid-cols-1 lg:grid-cols-2 gap-4">
                <div className="space-y-4">
                    <div>
                        <div className="text-xs text-slate-500 mb-2">Target loops</div>
                        <div className="flex flex-wrap gap-2">
                            {availableCdrLoopIds.map((loopId) => {
                                const selected = cdrIndelConfig.loop_ids.includes(loopId);
                                return (
                                    <button
                                        key={loopId}
                                        type="button"
                                        onClick={() => {
                                            setCdrIndelConfig((current) => {
                                                const next = new Set(current.loop_ids);
                                                if (next.has(loopId)) next.delete(loopId);
                                                else next.add(loopId);
                                                return { ...current, loop_ids: Array.from(next).sort() };
                                            });
                                        }}
                                        className={`rounded-lg border px-3 py-2 text-xs transition-colors ${selected
                                            ? 'border-fuchsia-400 bg-fuchsia-400/10 text-fuchsia-200'
                                            : 'border-slate-700 bg-slate-800/70 text-slate-300 hover:border-slate-600'
                                            }`}
                                    >
                                        {loopId}
                                    </button>
                                );
                            })}
                        </div>
                        <p className="mt-2 text-[11px] text-slate-500">
                            Keep all loops on one chain family per round. Mixed H/L indels are rejected because variant generation is chain-specific.
                        </p>
                    </div>

                    <div className="grid grid-cols-2 gap-3">
                        <label className="text-xs text-slate-500">
                            Variants / design
                            <input
                                type="number"
                                min={1}
                                max={200}
                                value={cdrIndelConfig.variants_per_design}
                                onChange={(e) => setCdrIndelConfig((current) => ({
                                    ...current,
                                    variants_per_design: Math.max(1, Math.min(200, Number(e.target.value) || 1)),
                                }))}
                                className="mt-1 w-full rounded-lg border border-slate-700 bg-slate-900 px-3 py-2 text-sm text-white focus:ring-2 focus:ring-fuchsia-500 outline-none"
                            />
                        </label>
                        <label className="text-xs text-slate-500">
                            Indel sizes
                            <input
                                type="text"
                                value={cdrIndelConfig.indel_sizes.join(',')}
                                onChange={(e) => {
                                    const sizes = e.target.value
                                        .split(',')
                                        .map((token) => Number(token.trim()))
                                        .filter((value) => Number.isFinite(value) && value > 0)
                                        .map((value) => Math.floor(value));
                                    setCdrIndelConfig((current) => ({
                                        ...current,
                                        indel_sizes: sizes.length > 0 ? Array.from(new Set(sizes)).sort((a, b) => a - b) : [1],
                                    }));
                                }}
                                className="mt-1 w-full rounded-lg border border-slate-700 bg-slate-900 px-3 py-2 text-sm text-white focus:ring-2 focus:ring-fuchsia-500 outline-none"
                                placeholder="1,2,3"
                            />
                        </label>
                    </div>

                    <div className="grid grid-cols-2 gap-3">
                        <label className="flex items-center gap-2 rounded-lg border border-slate-700 bg-slate-900/60 px-3 py-2 text-xs text-slate-300">
                            <input
                                type="checkbox"
                                checked={cdrIndelConfig.allow_insertions}
                                onChange={(e) => setCdrIndelConfig((current) => ({ ...current, allow_insertions: e.target.checked }))}
                                className="h-4 w-4 rounded border-slate-700 bg-slate-900 text-fuchsia-500"
                            />
                            Allow insertions
                        </label>
                        <label className="flex items-center gap-2 rounded-lg border border-slate-700 bg-slate-900/60 px-3 py-2 text-xs text-slate-300">
                            <input
                                type="checkbox"
                                checked={cdrIndelConfig.allow_deletions}
                                onChange={(e) => setCdrIndelConfig((current) => ({ ...current, allow_deletions: e.target.checked }))}
                                className="h-4 w-4 rounded border-slate-700 bg-slate-900 text-fuchsia-500"
                            />
                            Allow deletions
                        </label>
                    </div>

                    <label className="block text-xs text-slate-500">
                        Allowed insertion amino acids
                        <input
                            type="text"
                            value={(cdrIndelConfig.allowed_aas || []).join('')}
                            onChange={(e) => {
                                const aas = Array.from(new Set(
                                    e.target.value.toUpperCase().replace(/[^A-Z]/g, '').split('')
                                )).filter((aa) => 'ACDEFGHIKLMNPQRSTVWY'.includes(aa));
                                setCdrIndelConfig((current) => ({ ...current, allowed_aas: aas }));
                            }}
                            className="mt-1 w-full rounded-lg border border-slate-700 bg-slate-900 px-3 py-2 text-sm text-white focus:ring-2 focus:ring-fuchsia-500 outline-none"
                            placeholder="Leave blank for full AA set"
                        />
                    </label>
                </div>

                <div className="space-y-4">
                    <div className="grid grid-cols-2 gap-3">
                        <label className="text-xs text-slate-500">
                            Validator
                            <select
                                value={cdrIndelConfig.predictor}
                                onChange={(e) => setCdrIndelConfig((current) => ({
                                    ...current,
                                    predictor: e.target.value === 'boltz2' ? 'boltz2' : 'protenix',
                                }))}
                                className="mt-1 w-full rounded-lg border border-slate-700 bg-slate-900 px-3 py-2 text-sm text-white focus:ring-2 focus:ring-fuchsia-500 outline-none"
                            >
                                <option value="protenix">Protenix</option>
                                <option value="boltz2">Boltz-2</option>
                            </select>
                        </label>
                        <label className="text-xs text-slate-500">
                            MSA provider
                            <select
                                value={cdrIndelConfig.msa_provider}
                                onChange={(e) => setCdrIndelConfig((current) => ({
                                    ...current,
                                    msa_provider: e.target.value as 'local' | 'colabfold_api' | 'neurosnap_api',
                                }))}
                                className="mt-1 w-full rounded-lg border border-slate-700 bg-slate-900 px-3 py-2 text-sm text-white focus:ring-2 focus:ring-fuchsia-500 outline-none"
                            >
                                <option value="local" disabled>Local search disabled — re-preview with API</option>
                                <option value="colabfold_api">{MSA_POLICY.label}</option>
                            <option value="neurosnap_api">Neurosnap API — external keyed service</option>
                            </select>
                        </label>
                    </div>

                    <label className="block text-xs text-slate-500">
                        Indel probability
                        <input
                            type="number"
                            min={0}
                            max={1}
                            step={0.05}
                            value={cdrIndelConfig.indel_probability}
                            onChange={(e) => setCdrIndelConfig((current) => ({
                                ...current,
                                indel_probability: Math.max(0, Math.min(1, Number(e.target.value) || 0)),
                            }))}
                            className="mt-1 w-full rounded-lg border border-slate-700 bg-slate-900 px-3 py-2 text-sm text-white focus:ring-2 focus:ring-fuchsia-500 outline-none"
                        />
                    </label>

                    <div className="rounded-lg border border-slate-700/60 bg-slate-900/60 p-3 text-xs text-slate-400">
                        <div className="text-slate-200 font-medium mb-1">Launch summary</div>
                        <div>{activeLaunchDesignCount} input design{activeLaunchDesignCount === 1 ? '' : 's'}</div>
                        <div>{cdrIndelConfig.variants_per_design} variant{cdrIndelConfig.variants_per_design === 1 ? '' : 's'} per design</div>
                        <div className="mt-1 text-fuchsia-200">
                            {activeLaunchDesignCount * cdrIndelConfig.variants_per_design} total variant predictions
                        </div>
                        {cdrIndelConfig.msa_provider === 'colabfold_api' && activeLaunchDesignCount * cdrIndelConfig.variants_per_design > 1 && (
                            <div className="mt-2 text-amber-300">
                                API batch search is blocked; no local fallback. {MSA_POLICY.disclosure}
                            </div>
                        )}
                    </div>

                    <div className="flex justify-end gap-2">
                        <button
                            type="button"
                            onClick={() => setShowCdrIndelModal(false)}
                            className="rounded-lg border border-slate-700 bg-slate-800/80 px-3 py-2 text-xs text-slate-300 transition-colors hover:border-slate-600"
                        >
                            Cancel
                        </button>
                        <button
                            type="button"
                            onClick={() => {
                                setIterationMessage(null);
                                let paramOverrides: Record<string, unknown> | undefined = undefined;

                                if (showParamOverrides) {
                                    paramOverrides = {
                                        ...(pipelineOverrides.run_structure_validation && {
                                            run_structure_validation: true,
                                            structure_validator: pipelineOverrides.structure_validator,
                                            interactive_gate_stage: 'post_structure_validation'
                                        }),
                                        ...(pipelineOverrides.run_ppiflow && {
                                            run_ppiflow_maturation: true,
                                            run_maturation: true,
                                            ppiflow_stage_mode: 'post_fampnn',
                                            run_post_validation_maturation: false,
                                            run_post_boltz_maturation: false,
                                            maturation_redesign_temp: pipelineOverrides.maturation_redesign_temp,
                                        }),
                                        lock_target_chains: pipelineOverrides.lock_target_chains,
                                        lock_antibody_framework: pipelineOverrides.lock_antibody_framework,
                                        ...(pipelineOverrides.run_frustratometer && {
                                            run_frustratometer: true,
                                            frustratometer_settings: frustratometerSettings,
                                        }),
                                        interactive_gating: pipelineOverrides.interactive_gating
                                    };
                                }

                                launchIterationMutation.mutate({
                                    action: 'cdr_indel_round',
                                    cdrIndelConfig,
                                    paramOverrides,
                                });
                            }}
                            disabled={
                                launchBusy ||
                                !canLaunchWorkingSet ||
                                cdrIndelConfig.loop_ids.length === 0 ||
                                (!cdrIndelConfig.allow_insertions && !cdrIndelConfig.allow_deletions)
                            }
                            className="rounded-lg border border-fuchsia-500/40 bg-fuchsia-500/10 px-3 py-2 text-xs text-fuchsia-200 transition-colors hover:border-fuchsia-400 disabled:cursor-not-allowed disabled:opacity-50"
                        >
                            Launch CDR Indel Round
                        </button>
                    </div>
                </div>
            </div>
        </div>
    );
}
