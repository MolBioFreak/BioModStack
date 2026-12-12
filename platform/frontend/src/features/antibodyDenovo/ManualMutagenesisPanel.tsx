import { MSA_POLICY } from '../../lib/msaPolicy';
import type { MutagenesisPredictor } from './types';
import type { AntibodyDenovoController } from './useAntibodyDenovoController';

interface ManualMutagenesisPanelProps {
    controller: AntibodyDenovoController;
}

export const ManualMutagenesisPanel = ({ controller }: ManualMutagenesisPanelProps) => {
    const {
        refinementInputCount, useManualMutagenesis, mutagenesisMethod, setMutagenesisMethod, mutagenesisLaunchMode,
        setMutagenesisLaunchMode, manualMutagenesisConfig, setManualMutagenesisConfig, cdrIndelConfig, setCdrIndelConfig,
    } = controller.refinement;
    const { isSingleDomainFramework } = controller.framework;
    const availableMutagenesisLoops = controller.framework.availableDesignLoops;
    if (!useManualMutagenesis) return null;
    return (
        <div className="mt-3 space-y-4">
            <div className="grid grid-cols-1 gap-3 lg:grid-cols-2">
                <button
                    type="button"
                    onClick={() => setMutagenesisLaunchMode('seeded_refinement')}
                    className={`rounded-lg border px-3 py-2 text-left transition-colors ${mutagenesisLaunchMode === 'seeded_refinement'
                        ? 'border-cyan-400 bg-cyan-400/10 text-cyan-200'
                        : 'border-slate-700 bg-slate-900/70 text-slate-300 hover:border-slate-600'
                        }`}
                >
                    <div className="text-sm font-medium">Mutation-Seeded Refinement</div>
                    <div className="mt-1 text-[11px] text-slate-400">
                        Use the manual variants as new workflow seeds, then continue through the selected refinement stages like FAMPNN, PPIFlow, and validation.
                    </div>
                </button>
                <button
                    type="button"
                    onClick={() => setMutagenesisLaunchMode('exact_evaluation')}
                    className={`rounded-lg border px-3 py-2 text-left transition-colors ${mutagenesisLaunchMode === 'exact_evaluation'
                        ? 'border-amber-400 bg-amber-400/10 text-amber-200'
                        : 'border-slate-700 bg-slate-900/70 text-slate-300 hover:border-slate-600'
                        }`}
                >
                    <div className="text-sm font-medium">Exact Mutant Evaluation</div>
                    <div className="mt-1 text-[11px] text-slate-400">
                        Evaluate the exact manual variants directly with Protenix, OpenDDE v2, Boltz-2, or ESMFold2. This bypasses the antibody refinement orchestrator.
                    </div>
                </button>
            </div>

            <div className="rounded-lg border border-slate-700/60 bg-slate-900/60 p-3 text-[11px] text-slate-400">
                {mutagenesisLaunchMode === 'seeded_refinement'
                    ? 'Seeded refinement locks requested residues, rebuilds indel seeds, then relaunches refinement.'
                    : 'Exact evaluation checks the requested mutant directly; it is not a redesign round.'}
            </div>

            <div className="grid grid-cols-1 gap-3 lg:grid-cols-2">
                <button
                    type="button"
                    onClick={() => setMutagenesisMethod('explicit_substitutions')}
                    className={`rounded-lg border px-3 py-2 text-left transition-colors ${mutagenesisMethod === 'explicit_substitutions'
                        ? 'border-emerald-400 bg-emerald-400/10 text-emerald-200'
                        : 'border-slate-700 bg-slate-900/70 text-slate-300 hover:border-slate-600'
                        }`}
                >
                    <div className="text-sm font-medium">Explicit substitutions</div>
                    <div className="mt-1 text-[11px] text-slate-400">
                        Apply manual residue substitutions like <span className="font-mono">A27Y</span>. This preserves sequence length and does not insert or delete residues.
                    </div>
                </button>
                <button
                    type="button"
                    onClick={() => setMutagenesisMethod('cdr_indels')}
                    className={`rounded-lg border px-3 py-2 text-left transition-colors ${mutagenesisMethod === 'cdr_indels'
                        ? 'border-fuchsia-400 bg-fuchsia-400/10 text-fuchsia-200'
                        : 'border-slate-700 bg-slate-900/70 text-slate-300 hover:border-slate-600'
                        }`}
                >
                    <div className="text-sm font-medium">CDR indels</div>
                    <div className="mt-1 text-[11px] text-slate-400">
                        Insert and delete residues within selected CDR loops, then regenerate structure. This is the backbone-changing mutagenesis path.
                    </div>
                </button>
            </div>

            {mutagenesisMethod === 'explicit_substitutions' ? (
                <div className="grid grid-cols-1 gap-3 lg:grid-cols-3">
                    <label className="text-xs text-slate-400">
                        Binder chain ID (optional)
                        <input
                            type="text"
                            value={manualMutagenesisConfig.chain_id}
                            onChange={(e) => setManualMutagenesisConfig((current) => ({ ...current, chain_id: e.target.value }))}
                            placeholder={isSingleDomainFramework ? 'H' : 'H or L'}
                            className="mt-1 w-full rounded border border-slate-700 bg-slate-900 px-3 py-2 text-sm text-white focus:ring-2 focus:ring-emerald-500 outline-none"
                        />
                    </label>
                    <label className="text-xs text-slate-400">
                        Predictor
                        <select
                            aria-label="Manual mutagenesis predictor"
                            value={manualMutagenesisConfig.predictor}
                            onChange={(e) => setManualMutagenesisConfig((current) => ({ ...current, predictor: e.target.value as MutagenesisPredictor }))}
                            className="mt-1 w-full rounded border border-slate-700 bg-slate-900 px-3 py-2 text-sm text-white focus:ring-2 focus:ring-emerald-500 outline-none"
                        >
                            <option value="protenix">Protenix</option>
                            <option value="opendde">OpenDDE v2</option>
                            <option value="boltz2">Boltz-2</option>
                            <option value="esmfold2">ESMFold2</option>
                        </select>
                    </label>
                    <label className="text-xs text-slate-400">
                        MSA Provider
                        <select
                            value={manualMutagenesisConfig.msa_provider}
                            onChange={(e) => setManualMutagenesisConfig((current) => ({ ...current, msa_provider: e.target.value as 'local' | 'colabfold_api' | 'neurosnap_api' }))}
                            className="mt-1 w-full rounded border border-slate-700 bg-slate-900 px-3 py-2 text-sm text-white focus:ring-2 focus:ring-emerald-500 outline-none"
                        >
                            {manualMutagenesisConfig.msa_provider === 'local' && (
                                <option value="local" disabled>Local search disabled — choose an API provider</option>
                            )}
                            <option value="colabfold_api">ColabFold Server</option>
                            <option value="neurosnap_api">Neurosnap API — external keyed service</option>
                        </select>
                    </label>
                    <label className="lg:col-span-3 text-xs text-slate-400">
                        Mutation sets
                        <textarea
                            value={manualMutagenesisConfig.mutation_sets_text}
                            onChange={(e) => setManualMutagenesisConfig((current) => ({ ...current, mutation_sets_text: e.target.value }))}
                            rows={5}
                            placeholder={"A27Y,H31W\nS52R"}
                            className="mt-1 w-full rounded border border-slate-700 bg-slate-900 px-3 py-2 text-sm text-white focus:ring-2 focus:ring-emerald-500 outline-none font-mono"
                        />
                        <div className="mt-1 text-[11px] text-slate-500">
                            One variant per line. This path supports substitutions only. It does not add residues to the existing output PDB; it edits sequence and sends the new sequence back through the predictor.
                        </div>
                    </label>
                </div>
            ) : (
                <div className="grid grid-cols-1 gap-4 lg:grid-cols-2">
                    <div className="space-y-4">
                        <div>
                            <div className="text-xs text-slate-400 mb-2">Target loops</div>
                            <div className="flex flex-wrap gap-2">
                                {availableMutagenesisLoops.map((loopId) => {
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
                                                : 'border-slate-700 bg-slate-900/70 text-slate-300 hover:border-slate-600'
                                                }`}
                                        >
                                            {loopId}
                                        </button>
                                    );
                                })}
                            </div>
                            <p className="mt-2 text-[11px] text-slate-500">
                                {isSingleDomainFramework
                                    ? 'Single-domain refinement limits indels to H1/H2/H3.'
                                    : 'Keep loop edits within one chain family per round when possible so variant generation stays interpretable.'}
                            </p>
                        </div>

                        <div className="grid grid-cols-2 gap-3">
                            <label className="text-xs text-slate-400">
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
                                    className="mt-1 w-full rounded border border-slate-700 bg-slate-900 px-3 py-2 text-sm text-white focus:ring-2 focus:ring-fuchsia-500 outline-none"
                                />
                            </label>
                            <label className="text-xs text-slate-400">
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
                                    className="mt-1 w-full rounded border border-slate-700 bg-slate-900 px-3 py-2 text-sm text-white focus:ring-2 focus:ring-fuchsia-500 outline-none"
                                    placeholder="1,2"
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

                        <div className="grid grid-cols-1 gap-3 sm:grid-cols-2">
                            <label className="text-xs text-slate-400">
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
                                    className="mt-1 w-full rounded border border-slate-700 bg-slate-900 px-3 py-2 text-sm text-white focus:ring-2 focus:ring-fuchsia-500 outline-none"
                                    placeholder="Leave blank for full set"
                                />
                            </label>
                            <label className="text-xs text-slate-400">
                                Excluded insertion amino acids
                                <input
                                    type="text"
                                    value={(cdrIndelConfig.blocked_aas || []).join('')}
                                    onChange={(e) => {
                                        const aas = Array.from(new Set(
                                            e.target.value.toUpperCase().replace(/[^A-Z]/g, '').split('')
                                        )).filter((aa) => 'ACDEFGHIKLMNPQRSTVWY'.includes(aa));
                                        setCdrIndelConfig((current) => ({ ...current, blocked_aas: aas }));
                                    }}
                                    className="mt-1 w-full rounded border border-slate-700 bg-slate-900 px-3 py-2 text-sm text-white focus:ring-2 focus:ring-fuchsia-500 outline-none"
                                    placeholder="Optional"
                                />
                            </label>
                        </div>
                    </div>

                    <div className="space-y-4">
                        <div className="grid grid-cols-2 gap-3">
                            <label className="text-xs text-slate-400">
                                Predictor
                                <select
                                    aria-label="CDR indel predictor"
                                    value={cdrIndelConfig.predictor}
                                    onChange={(e) => setCdrIndelConfig((current) => ({
                                        ...current,
                                        predictor: e.target.value as MutagenesisPredictor,
                                    }))}
                                    className="mt-1 w-full rounded border border-slate-700 bg-slate-900 px-3 py-2 text-sm text-white focus:ring-2 focus:ring-fuchsia-500 outline-none"
                                >
                                    <option value="protenix">Protenix</option>
                                    <option value="opendde">OpenDDE v2</option>
                                    <option value="boltz2">Boltz-2</option>
                                    <option value="esmfold2">ESMFold2</option>
                                </select>
                            </label>
                            <label className="text-xs text-slate-400">
                                MSA provider
                                <select
                                    value={cdrIndelConfig.msa_provider}
                                    onChange={(e) => setCdrIndelConfig((current) => ({
                                        ...current,
                                        msa_provider: e.target.value as 'local' | 'colabfold_api' | 'neurosnap_api',
                                    }))}
                                    className="mt-1 w-full rounded border border-slate-700 bg-slate-900 px-3 py-2 text-sm text-white focus:ring-2 focus:ring-fuchsia-500 outline-none"
                                >
                                    {cdrIndelConfig.msa_provider === 'local' && (
                                        <option value="local" disabled>Local search disabled — choose an API provider</option>
                                    )}
                                    <option value="colabfold_api">{MSA_POLICY.label}</option>
                            <option value="neurosnap_api">Neurosnap API — external keyed service</option>
                                </select>
                            </label>
                        </div>

                        <label className="block text-xs text-slate-400">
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
                                className="mt-1 w-full rounded border border-slate-700 bg-slate-900 px-3 py-2 text-sm text-white focus:ring-2 focus:ring-fuchsia-500 outline-none"
                            />
                        </label>

                        <div className="rounded-lg border border-slate-700/60 bg-slate-900/60 p-3 text-xs text-slate-400">
                            <div className="text-slate-200 font-medium mb-1">Launch summary</div>
                            <div>{refinementInputCount} input design{refinementInputCount === 1 ? '' : 's'}</div>
                            <div>{cdrIndelConfig.variants_per_design} variant{cdrIndelConfig.variants_per_design === 1 ? '' : 's'} per design</div>
                            <div>{cdrIndelConfig.loop_ids.join(', ') || 'No loops selected'}</div>
                            <div className="mt-1 text-fuchsia-200">
                                {refinementInputCount * cdrIndelConfig.variants_per_design} total variant predictions
                            </div>
                            {cdrIndelConfig.msa_provider === 'colabfold_api' && refinementInputCount * cdrIndelConfig.variants_per_design > 1 && (
                                <div className="mt-2 text-amber-300">
                                    API batch search is blocked; no local fallback. {MSA_POLICY.disclosure}
                                </div>
                            )}
                        </div>

                        <div className="rounded-lg border border-slate-700/60 bg-slate-900/60 p-3 text-[11px] text-slate-500">
                            The workflow does not splice residues directly into the existing output PDB. It edits the binder sequence, preserves the other chains, then asks the selected predictor to rebuild the complex for that new sequence.
                        </div>
                    </div>
                </div>
            )}
        </div>
    );
};
