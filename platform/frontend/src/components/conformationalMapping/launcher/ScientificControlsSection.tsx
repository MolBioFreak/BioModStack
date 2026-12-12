import {
    cmApiError,
    type CmBioEmu2MatmulPrecision,
    type CmFeaturePolicy,
    type CmOpenDDEControls,
    type CmTask,
} from '../conformationalMappingApi';
import { FrustratometerSettingsPanel } from '../../frustratometer/FrustratometerSettingsPanel';
import { HostedMsaControls } from '../../HostedMsaControls';
import { BioEmu2ControlsPanel } from './BioEmu2ControlsPanel';
import { sourceLabel } from './helpers';
import { StateComparisonControls } from './StateComparisonControls';
import { cardClass, checkClass, inputClass } from './types';
import type { useConformationalMappingController } from './useConformationalMappingController';

type Controller = ReturnType<typeof useConformationalMappingController>;

interface ScientificControlsSectionProps {
    controller: Controller;
}

export function ScientificControlsSection({ controller }: ScientificControlsSectionProps) {
    const {
        form, setForm, update, backendChanged, taskChanged, candidatePoolCount, structureSources, byKind,
        checkpointSources, frustratometerConfigurationReady, updateFrustratometerSettings, inspectedChains,
        frustratometerSourceInspection, frustratometerInspectionSourceId,
        addBioEmu2Contact, updateBioEmu2Contact, removeBioEmu2Contact,
        bioemu2ContactErrors, bioemu2ContactRowErrors,
    } = controller;

    return (
        <section className={cardClass} aria-labelledby="cm-science-heading">
            <p className="text-[10px] font-semibold uppercase tracking-[0.18em] text-orange-300">2</p>
            <h3 id="cm-science-heading" className="mt-1 font-semibold text-white">Scientific controls</h3>
            <p className="mt-1 text-xs text-slate-500">One workflow and backend authority</p>
            <div className="mt-4 grid gap-2 sm:grid-cols-2">
                {([
                    ['protenix_v2_ensemble', 'Complete-complex ensemble', 'Target × seed × sample'],
                    ['opendde_v2_ensemble', 'OpenDDE v2 ensemble', 'Unbiased v2 Target × seed × sample'],
                    ['bioemu2_ensemble', 'BioEmu2 (All-Atom Ensemble)', 'All-atom sampling + physicality'],
                    ['confornets', 'Canonical ConforNets', 'One explicit seed and chain'],
                    ['external_import', 'Immutable import', 'One registered protein mmCIF'],
                ] as const).map(([value, title, detail]) => (
                    <button
                        key={value}
                        type="button"
                        onClick={() => backendChanged(value)}
                        aria-pressed={form.backend === value}
                        className={`rounded-xl border p-3 text-left ${form.backend === value ? 'border-orange-400/60 bg-orange-500/10' : 'border-slate-800 bg-slate-950/30 hover:border-slate-700'}`}
                    >
                        <span className="text-sm font-medium text-white">{title}</span>
                        <span className="mt-1 block text-xs text-slate-500">{detail}</span>
                    </button>
                ))}
            </div>
            {(form.backend === 'protenix_v2_ensemble' || form.backend === 'opendde_v2_ensemble') && (
                <div className="mt-4 space-y-4">
                    <div className="grid gap-4 md:grid-cols-2">
                        <label className="space-y-1 text-sm">Ordered seeds<input value={form.seeds} onChange={(event) => update('seeds', event.target.value)} className={inputClass} inputMode="numeric" /></label>
                        <label className="space-y-1 text-sm">Samples per seed<span className="flex items-center gap-3"><input type="range" min={1} max={100} value={form.samples} onChange={(event) => update('samples', Number(event.target.value))} className="w-full accent-orange-500" /><output className="w-10 text-right text-white">{form.samples}</output></span></label>
                        <label className="space-y-1 text-sm md:col-span-2">Feature policy<select value={form.featureMode} onChange={(event) => update('featureMode', event.target.value as CmFeaturePolicy['mode'])} className={inputClass}><option value="regenerate_mutated_protein_v1">Regenerate changed protein</option><option value="paired_regenerate_changed_protein_v1">Regenerate matched WT and mutant</option><option value="features_disabled_control_v1">Feature-disabled control</option></select></label>
                    </div>
                    {form.backend === 'protenix_v2_ensemble' ? (
                        <div className="grid gap-2 sm:grid-cols-3">
                            {([['proteinMsa', 'Protein MSA'], ['templates', 'Templates'], ['rnaMsa', 'RNA MSA']] as const).map(([key, label]) => (
                                <label key={key} className="flex items-center gap-2 rounded-lg border border-slate-800 p-3 text-sm">
                                    <input type="checkbox" checked={form[key]} onChange={(event) => update(key, event.target.checked)} className={checkClass} />{label}
                                </label>
                            ))}
                        </div>
                    ) : (
                        <div className="space-y-2">
                            <label className="flex items-center gap-2 rounded-lg border border-slate-800 p-3 text-sm">
                                <input type="checkbox" checked={form.proteinMsa} onChange={(event) => update('proteinMsa', event.target.checked)} className={checkClass} />Protein MSA (controller-prepared Neurosnap / ColabFold)
                            </label>
                            <p className="text-xs text-slate-500">OpenDDE v2 CM runs unbiased with templates and RNA MSA disabled (--use_template false --use_rna_msa false).</p>
                        </div>
                    )}
                    <HostedMsaControls value={form.msaSettings} onChange={(value) => update('msaSettings', value)} />
                    {form.backend === 'protenix_v2_ensemble' && form.rnaMsa && <p role="alert">RNA MSA is selected and preserved, but is not supported by the hosted protein-MSA consumer. Execution will reject this selection; it is never silently disabled.</p>}
                    <StateComparisonControls form={form} update={update} />
                </div>
            )}
            {form.backend === 'bioemu2_ensemble' && (
                <BioEmu2ControlsPanel
                    form={form}
                    setForm={setForm}
                    update={update}
                    structureSources={structureSources}
                    addBioEmu2Contact={addBioEmu2Contact}
                    updateBioEmu2Contact={updateBioEmu2Contact}
                    removeBioEmu2Contact={removeBioEmu2Contact}
                    contactErrors={bioemu2ContactErrors}
                    contactRowErrors={bioemu2ContactRowErrors}
                />
            )}
            {form.backend === 'confornets' && (
                <div className="mt-4 space-y-4">
                    <HostedMsaControls value={form.msaSettings} onChange={(value) => update('msaSettings', value)} />
                    <div className="grid gap-4 md:grid-cols-2">
                        <label className="space-y-1 text-sm">Task<select value={form.task} onChange={(event) => taskChanged(event.target.value as CmTask)} className={inputClass}><option value="diversity">Diversity</option><option value="mse">Reference-guided MSE</option><option value="transfer">Transfer state</option></select></label>
                        <label className="space-y-1 text-sm">Explicit seed<input type="number" value={form.seeds} onChange={(event) => update('seeds', event.target.value)} className={inputClass} /></label>
                        <label className="space-y-1 text-sm">Diffusion samples per network checkpoint<span className="flex items-center gap-3"><input type="range" min={1} max={100} value={form.samples} onChange={(event) => update('samples', Number(event.target.value))} className="w-full accent-orange-500" /><output className="w-10 text-right text-white">{form.samples}</output></span></label>
                        {form.task === 'diversity' && (
                            <label className="space-y-1 text-sm">
                                Returned outputs
                                <input type="number" min={1} max={candidatePoolCount} value={form.outputCount ?? ''} placeholder="Full pool" onChange={(event) => update('outputCount', event.target.value === '' ? null : Number(event.target.value))} className={inputClass} />
                                <span className="block text-xs text-slate-500">{form.outputCount === null ? 'Legacy full-pool behavior is preserved.' : `Selected from ${candidatePoolCount.toLocaleString()} configured run/checkpoint/network/sample candidates.`}</span>
                            </label>
                        )}
                    </div>
                    {(form.task === 'diversity' || form.task === 'mse') && (
                        <div className="grid gap-4 md:grid-cols-2">
                            <label className="space-y-1 text-sm">Runs<input type="number" min={1} value={form.runs} onChange={(event) => update('runs', Number(event.target.value))} className={inputClass} /></label>
                            {form.task === 'diversity' && <label className="space-y-1 text-sm">Scientific ConforNet count (k)<input type="number" min={2} value={form.networks} onChange={(event) => update('networks', Number(event.target.value))} className={inputClass} /></label>}
                            {form.task === 'diversity' && <label className="space-y-1 text-sm">Saved steps<input value={form.savedSteps} onChange={(event) => update('savedSteps', event.target.value)} className={inputClass} /></label>}
                            <label className="space-y-1 text-sm">Maximum step index<input type="number" min={1} value={form.maxSteps} onChange={(event) => update('maxSteps', Number(event.target.value))} className={inputClass} /></label>
                        </div>
                    )}
                    {form.task === 'mse' && (
                        <label className="block space-y-1 text-sm">One or two registered references<select multiple value={form.referenceIds} onChange={(event) => update('referenceIds', Array.from(event.target.selectedOptions, (option) => option.value).slice(0, 2))} className={`${inputClass} min-h-24`}>{structureSources.map((source) => <option key={source.source_id} value={source.source_id}>{sourceLabel(source)}</option>)}</select></label>
                    )}
                    {form.task === 'transfer' && (
                        <label className="block space-y-1 text-sm">Registered transfer state<select value={form.transferId} onChange={(event) => update('transferId', event.target.value)} className={inputClass}><option value="">Select…</option>{byKind('confornets_state').map((source) => <option key={source.source_id} value={source.source_id}>{sourceLabel(source)}</option>)}</select></label>
                    )}
                    <StateComparisonControls form={form} update={update} />
                </div>
            )}
            {form.backend === 'external_import' && (
                <div className="mt-4 rounded-xl border border-sky-500/20 bg-sky-500/5 p-3 text-sm text-sky-100">
                    <strong>External import accepts registered mmCIF handles only.</strong>
                    <p className="mt-1 text-xs leading-5 text-slate-400">Snapshot and residue identity are derived server-side from immutable staged bytes. Ambiguous structures fail closed.</p>
                </div>
            )}
            <div className="mt-4 rounded-xl border border-cyan-500/20 bg-cyan-500/5 p-3" data-model-integration="pytorch_frustratometer">
                <label className="flex cursor-pointer items-start gap-2.5 text-sm text-slate-100">
                    <input
                        type="checkbox"
                        aria-label="Run PyTorch Frustratometer"
                        checked={form.frustratometerEnabled}
                        onChange={(event) => {
                            const enabled = event.target.checked;
                            setForm((current) => ({
                                ...current,
                                frustratometerEnabled: enabled,
                                stateComparisonMode: enabled ? current.stateComparisonMode : 'off',
                            }));
                        }}
                        className={`${checkClass} mt-0.5`}
                    />
                    <span>
                        <span className="block font-medium text-white">Run PyTorch Frustratometer</span>
                        <span className="block text-xs text-slate-400">
                            {form.frustratometerEnabled
                                ? 'Post-hoc PyTorch Frustratometer scoring will run on the ensemble.'
                                : 'Optional (off by default). Enable to compute post-hoc frustration landscapes, cross-conformer analysis, or state-landscape comparisons.'}
                        </span>
                    </span>
                </label>
                {form.frustratometerEnabled && (
                    <div className="mt-3 space-y-3">
                        {frustratometerConfigurationReady ? (
                            <>
                                <FrustratometerSettingsPanel value={form.frustratometerSettings} onChange={updateFrustratometerSettings} availableChains={inspectedChains} lockSingleresidueScan title="PyTorch Frustratometer settings" />
                                <div className="grid gap-3 rounded-xl border border-slate-800 bg-slate-950/40 p-3 sm:grid-cols-2">
                                    <label className="space-y-1 text-xs text-slate-300">
                                        Max candidates to score
                                        <input aria-label="Max candidates to score" type="number" min={1} step={1} value={form.frustratometerMaxCandidates ?? ''} placeholder="All candidates" onChange={(event) => { const raw = event.target.value.trim(); update('frustratometerMaxCandidates', raw === '' ? null : Number(raw)); }} className={inputClass} />
                                        <span className="block text-[11px] text-slate-500">Leave blank to score all candidates. Set a positive integer to cap candidate fanout.</span>
                                    </label>
                                    {form.frustratometerMaxCandidates !== null && (
                                        <label className="space-y-1 text-xs text-slate-300">
                                            Candidate selection mode
                                            <select aria-label="Selection mode" value={form.frustratometerSelectionMode} onChange={(event) => update('frustratometerSelectionMode', event.target.value as 'evenly_spaced' | 'first_n')} className={inputClass}>
                                                <option value="evenly_spaced">Evenly spaced</option>
                                                <option value="first_n">First N</option>
                                            </select>
                                            <span className="block text-[11px] text-slate-500">Deterministic subset order over canonical ensemble candidates.</span>
                                        </label>
                                    )}
                                    {form.backend === 'bioemu2_ensemble' && (
                                        <label className="sm:col-span-2 flex cursor-pointer items-start gap-2.5 rounded-lg border border-slate-800 bg-slate-900/50 p-2.5 text-xs text-slate-200">
                                            <input type="checkbox" aria-label="Exclude physicality-rejected frames from Frustratometer" checked={form.frustratometerExcludePhysicalityRejected} onChange={(event) => update('frustratometerExcludePhysicalityRejected', event.target.checked)} className={`${checkClass} mt-0.5`} />
                                            <span>
                                                <span className="block font-medium text-white">Exclude physicality-rejected frames from Frustratometer</span>
                                                <span className="block text-[11px] text-slate-400">Opt-in filter (off by default). Rejected frames remain retained in the canonical ensemble; enabling this skips them during PyTorch Frustratometer scoring.</span>
                                            </span>
                                        </label>
                                    )}
                                </div>
                                {frustratometerSourceInspection.isFetching && <p className="mt-2 text-xs text-cyan-100" role="status">Resolving exact source sequence identities…</p>}
                                {frustratometerSourceInspection.isError && (
                                    <div role="alert" className="mt-2 rounded-lg border border-red-500/30 bg-red-500/10 p-3 text-xs text-red-200">
                                        {cmApiError(frustratometerSourceInspection.error, 'PyTorch Frustratometer source inspection failed.')}
                                    </div>
                                )}
                                {!frustratometerInspectionSourceId && <p className="mt-2 text-xs text-slate-400">Chain controls require one registered protein source. All-chain single-residue analysis remains available for this input.</p>}
                            </>
                        ) : (
                            <div role="alert" className="rounded-lg border border-red-500/30 bg-red-500/10 p-3 text-xs text-red-200">PyTorch Frustratometer integration configuration is loading or unavailable. Launch remains blocked.</div>
                        )}
                    </div>
                )}
            </div>
            {form.backend !== 'external_import' && (
                <details className="mt-4 rounded-xl border border-slate-800 p-3">
                    <summary className="cursor-pointer text-sm font-medium text-slate-300">Advanced settings</summary>
                    {(form.backend === 'protenix_v2_ensemble' || form.backend === 'opendde_v2_ensemble') && <label className="mt-3 flex items-center gap-2 text-xs"><input type="checkbox" checked={form.defaultRuntime} onChange={(event) => update('defaultRuntime', event.target.checked)} className={checkClass} />Use installed runtime defaults</label>}
                    {!form.defaultRuntime && (form.backend === 'protenix_v2_ensemble' || form.backend === 'opendde_v2_ensemble') && (
                        <div className="mt-3 grid gap-3 sm:grid-cols-2">
                            <label className="space-y-1 text-xs text-slate-400">Recycling cycles<input type="number" min={1} value={form.nCycle} onChange={(event) => update('nCycle', Number(event.target.value))} className={inputClass} /></label>
                            <label className="space-y-1 text-xs text-slate-400">Sampling steps<input type="number" min={1} value={form.nStep} onChange={(event) => update('nStep', Number(event.target.value))} className={inputClass} /></label>
                        </div>
                    )}
                    {form.backend === 'opendde_v2_ensemble' && (
                        <div className="mt-3 grid gap-3 sm:grid-cols-2">
                            <label className="space-y-1 text-xs text-slate-400">OpenDDE dtype<select aria-label="OpenDDE dtype" value={form.openddeDtype} onChange={(event) => update('openddeDtype', event.target.value as CmOpenDDEControls['dtype'])} className={inputClass}><option value="bf16">bf16</option><option value="fp32">fp32</option></select></label>
                            <label className="space-y-1 text-xs text-slate-400">Kernel mode<select aria-label="OpenDDE kernel mode" value={form.openddeKernelMode} onChange={(event) => update('openddeKernelMode', event.target.value as CmOpenDDEControls['kernel_mode'])} className={inputClass}><option value="auto">auto</option><option value="1">1 (OpenDDE-Kernel)</option><option value="0">0 (PyTorch fallback)</option></select></label>
                            <label className="space-y-1 text-xs text-slate-400">Numeric mode<select aria-label="OpenDDE numeric mode" value={form.openddeNumericMode} onChange={(event) => update('openddeNumericMode', event.target.value as CmOpenDDEControls['numeric_mode'])} className={inputClass}><option value="default">default</option><option value="compat">compat</option></select></label>
                            <label className="space-y-1 text-xs text-slate-400">Context-parallel GPUs<input aria-label="OpenDDE context-parallel GPUs" type="number" min={1} max={8} value={form.openddeCpSize} onChange={(event) => update('openddeCpSize', Number(event.target.value))} className={inputClass} /></label>
                            <label className="flex items-center gap-2 text-xs"><input type="checkbox" checked={form.openddeLowMemory} onChange={(event) => update('openddeLowMemory', event.target.checked)} className={checkClass} />Low-memory kernel mode</label>
                            <label className="flex items-center gap-2 text-xs"><input type="checkbox" checked={form.openddeDeterministic} onChange={(event) => update('openddeDeterministic', event.target.checked)} className={checkClass} />Deterministic kernels</label>
                        </div>
                    )}
                    {form.backend === 'bioemu2_ensemble' && (
                        <label className="mt-3 block max-w-xs space-y-1 text-xs text-slate-400">
                            Matmul precision
                            <select aria-label="BioEmu2 matmul precision" value={form.bioemu2MatmulPrecision} onChange={(event) => update('bioemu2MatmulPrecision', event.target.value as CmBioEmu2MatmulPrecision)} className={inputClass}>
                                <option value="high">high</option>
                                <option value="highest">highest</option>
                                <option value="medium">medium</option>
                            </select>
                        </label>
                    )}
                    {form.backend === 'confornets' && (
                        <>
                            {checkpointSources.length > 1 ? (
                                <label className="mt-3 block space-y-1 text-xs text-slate-400">Checkpoint authority<select value={form.checkpointId} onChange={(event) => update('checkpointId', event.target.value)} className={inputClass}><option value="">Select…</option>{checkpointSources.map((source) => <option key={source.source_id} value={source.source_id}>{sourceLabel(source)}</option>)}</select></label>
                            ) : (
                                <div className="mt-3 rounded-lg border border-slate-800 p-3 text-xs"><span className="text-slate-500">Canonical checkpoint</span><div className="mt-1 text-slate-200">{checkpointSources[0] ? sourceLabel(checkpointSources[0]) : 'No registered checkpoint authority'}</div></div>
                            )}
                            <label className="mt-3 block space-y-1 text-xs text-slate-400">Registered ConforNets config<select aria-label="Registered ConforNets config" value={form.configId} onChange={(event) => update('configId', event.target.value)} className={inputClass}><option value="">Installed defaults</option>{byKind('confornets_config').map((source) => <option key={source.source_id} value={source.source_id}>{sourceLabel(source)}</option>)}</select></label>
                            <div className="mt-3 grid gap-3 sm:grid-cols-2">
                                <label className="space-y-1 text-xs text-slate-400">Recycles<input type="number" min={0} value={form.numRecycles} onChange={(event) => update('numRecycles', Number(event.target.value))} className={inputClass} /></label>
                                <label className="space-y-1 text-xs text-slate-400">Diffusion steps<input type="number" min={1} value={form.numDiffusionSteps} onChange={(event) => update('numDiffusionSteps', Number(event.target.value))} className={inputClass} /></label>
                                <label className="space-y-1 text-xs text-slate-400">Learning rate<input type="number" min="0.0000001" step="0.0001" value={form.learningRate} onChange={(event) => update('learningRate', Number(event.target.value))} className={inputClass} /></label>
                                <label className="space-y-1 text-xs text-slate-400">Gradient clip<input type="number" min="0.0000001" value={form.gradientClip} onChange={(event) => update('gradientClip', Number(event.target.value))} className={inputClass} /></label>
                            </div>
                            <div className="mt-3 grid gap-2 sm:grid-cols-2">
                                {([['skipMsa', 'Skip MSA'], ['computeConfidence', 'Compute confidence'], ['saveFullConfidence', 'Save full confidence'], ['computeEvaluation', 'Compute evaluation']] as const).map(([key, label]) => (
                                    <label key={key} className="flex items-center gap-2 text-xs">
                                        <input type="checkbox" checked={form[key]} onChange={(event) => update(key, event.target.checked)} className={checkClass} />{label}
                                    </label>
                                ))}
                            </div>
                        </>
                    )}
                    <p className="mt-3 text-xs text-slate-500">Backend identity, detector identity, benchmark IDs, and admission policy remain server-derived.</p>
                </details>
            )}
        </section>
    );
}
