import type { ContinuationRecipe } from '../../lib/deNovoContinuation';
import type { ContinuationChainItem } from './types';

interface ContinuationVerificationSectionProps {
    continuationChains: ContinuationChainItem[];
    continuationRecipe?: ContinuationRecipe;
    continuationChain: string;
    authorResidues?: unknown;
    onClear: () => void;
    onSelectChain: (key: string) => void;
    onAdoptRecipe: (chosenId: string) => void;
}

export function ContinuationVerificationSection({
    continuationChains,
    continuationRecipe,
    continuationChain,
    authorResidues,
    onClear,
    onSelectChain,
    onAdoptRecipe,
}: ContinuationVerificationSectionProps) {
    return (
        <section aria-label="Secondary verification loop" className="mb-6 space-y-4 rounded-2xl border border-slate-800 bg-[#111726] p-5 text-slate-100 shadow-lg">
            <div className="flex flex-wrap items-start justify-between gap-3">
                <div>
                    <div className="mb-1 text-xs font-medium text-slate-400">Results / De Novo → Structure Verification</div>
                    <div className="flex flex-wrap items-center gap-2.5">
                        <h3 className="text-base font-semibold tracking-tight text-slate-100">Secondary Verification Loop</h3>
                        <span className="rounded-full border border-slate-700/80 bg-[#151d2e] px-2.5 py-0.5 text-xs text-slate-300">
                            {continuationRecipe
                                ? `${continuationRecipe.complex_components.length} complex entities`
                                : `${continuationChains.length} protein chain${continuationChains.length === 1 ? '' : 's'}`}
                        </span>
                    </div>
                </div>
                <button
                    type="button"
                    className="rounded-lg border border-slate-700 bg-[#151d2e] px-3 py-1.5 text-xs font-medium text-slate-200 transition-colors hover:border-slate-500 hover:bg-slate-800"
                    onClick={onClear}
                >
                    Clear selected source
                </button>
            </div>
            {continuationRecipe && continuationRecipe.complex_components.length > 0 && (
                <div className="flex flex-wrap items-center gap-2 rounded-xl border border-slate-800 bg-[#151d2e] px-3.5 py-2.5 text-xs">
                    <span className="font-medium text-slate-400">Complex entities:</span>
                    {continuationRecipe.complex_components.map((comp, idx) => {
                        const isNa = comp.type === 'dna' || comp.type === 'rna';
                        const mods = Array.isArray(comp.modifications) ? comp.modifications : [];
                        return (
                            <span key={`${comp.id}-${idx}`} className="inline-flex items-center gap-1.5">
                                <span className={`rounded-full border px-2.5 py-0.5 font-semibold ${isNa ? 'border-emerald-500/35 bg-emerald-500/15 text-emerald-300' : 'border-blue-500/35 bg-blue-500/15 text-blue-300'}`}>
                                    Chain {comp.id} · {String(comp.type ?? 'entity').toUpperCase()}{comp.sequence ? ` · ${comp.sequence.length} ${isNa ? 'nt' : 'aa'}` : ''}
                                </span>
                                {mods.map((mod, mi) => (
                                    <span key={`${comp.id}-mod-${mi}`} className="rounded-full border border-purple-500/35 bg-purple-500/15 px-2 py-0.5 font-mono text-[10px] text-purple-200">
                                        {'ptmType' in mod ? `${mod.ptmType}@${mod.ptmPosition}` : `${mod.modificationType}@${mod.basePosition}`}
                                    </span>
                                ))}
                            </span>
                        );
                    })}
                </div>
            )}
            <div className="grid gap-3 md:grid-cols-2">
                <label className="block rounded-xl border border-slate-800 bg-[#151d2e] p-3 text-xs font-medium text-slate-300">Protein chain from selected candidate
                    <select
                        aria-label="Selected candidate protein chain"
                        className="mt-1.5 block w-full rounded-lg border border-slate-700/80 bg-[#0d1321] px-2.5 py-2 text-xs text-slate-100 focus:border-blue-500 focus:outline-none"
                        value={continuationChain}
                        onChange={(event) => onSelectChain(event.target.value)}
                    >
                        <option value="">Select a protein chain…</option>
                        {continuationChains.map((chain) => (
                            <option key={`${chain.model_number}:${chain.id}`} value={`${chain.model_number}:${chain.id}`}>
                                Model {chain.model_number} · author chain {chain.auth_asym_id ?? chain.id}
                            </option>
                        ))}
                    </select>
                </label>
                {continuationRecipe && (
                    <label className="block rounded-xl border border-slate-800 bg-[#151d2e] p-3 text-xs font-medium text-slate-300">Adopt whole molecular recipe with explicitly selected primary protein
                        <select
                            aria-label="Adopt native molecular recipe"
                            className="mt-1.5 block w-full rounded-lg border border-slate-700/80 bg-[#0d1321] px-2.5 py-2 text-xs text-slate-100 focus:border-blue-500 focus:outline-none"
                            value=""
                            onChange={(event) => onAdoptRecipe(event.target.value)}
                        >
                            <option value="">Choose primary protein and adopt…</option>
                            {continuationChains.map((c) => (
                                <option key={`${c.model_number}:${c.id}`} value={c.id}>
                                    Whole composition · primary {c.id} · model {c.model_number}
                                </option>
                            ))}
                        </select>
                    </label>
                )}
            </div>
            <div data-post-refold-slot="pytorch-frustratometer" className="flex flex-wrap items-center justify-between gap-2 rounded-xl border border-purple-500/30 bg-[#151d2e] px-3.5 py-2.5">
                <div>
                    <div className="flex items-center gap-2 text-xs font-semibold text-slate-100">
                        <span>Post-Refold Analysis · PyTorch Frustratometer</span>
                        <span className="rounded-full border border-purple-500/40 bg-purple-500/15 px-2 py-0.5 text-[10px] font-semibold text-purple-200">Slot ready</span>
                    </div>
                    <div className="mt-0.5 text-[11px] text-slate-400">Local energetic frustration &amp; interface stability on refolded complexes (PyTorch Frustratometer skipped; ready for PyTorch Frustratometer swap).</div>
                </div>
            </div>
            <p className="text-xs text-slate-400">These are the published residue sequences. Generated backbones may contain placeholder sequences; prediction does not validate a designed sequence. Edit the sequence below if needed. The generated pose is not used as conditioning.</p>
            {continuationRecipe && (
                <>
                    <p className="text-xs text-slate-400">Only explicit molecular composition is adopted. Coordinates, generated pose restraints and templates are not prediction inputs. Unresolved observations remain visible for review.</p>
                    <details className="rounded-lg border border-slate-800 bg-[#0d1321] px-3 py-2 text-xs text-slate-300">
                        <summary className="cursor-pointer font-medium">Retained molecular recipe and unresolved source evidence</summary>
                        <pre className="mt-2 max-h-64 overflow-auto whitespace-pre-wrap text-[11px] text-slate-400">{JSON.stringify(continuationRecipe, null, 2)}</pre>
                    </details>
                </>
            )}
            {!continuationRecipe && (
                <p className="text-xs text-slate-400">Native recipe unavailable. Retained author positions: {JSON.stringify(authorResidues ?? [])}</p>
            )}
        </section>
    );
}
