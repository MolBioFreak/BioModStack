import type { Dispatch, SetStateAction } from 'react';
import type {
    CmBioEmu2Mode,
    CmBioEmu2PhysicalityMode,
    CmBioEmu2Precision,
    CmBioEmu2PropagationMode,
    CmBioEmu2SamplerPreset,
    CmBioEmu2SamplingKind,
    CmFeaturePolicy,
    CmSource,
} from '../conformationalMappingApi';
import { HostedMsaControls } from '../../HostedMsaControls';
import { x0SourceOptionLabel } from './helpers';
import { StateComparisonControls } from './StateComparisonControls';
import {
    BIOEMU2_CONTACT_MAX_MAX_DISTANCE,
    BIOEMU2_CONTACT_MIN_MAX_DISTANCE,
    checkClass,
    inputClass,
    type BioEmu2ContactDraft,
    type LauncherState,
} from './types';

interface BioEmu2ControlsPanelProps {
    form: LauncherState;
    setForm: Dispatch<SetStateAction<LauncherState>>;
    update: <K extends keyof LauncherState>(key: K, value: LauncherState[K]) => void;
    structureSources: CmSource[];
    addBioEmu2Contact: () => void;
    updateBioEmu2Contact: (id: string, field: keyof Omit<BioEmu2ContactDraft, 'id'>, value: string) => void;
    removeBioEmu2Contact: (id: string) => void;
    contactErrors?: string[];
    contactRowErrors?: Record<string, string[]>;
}

export function BioEmu2ControlsPanel({
    form,
    setForm,
    update,
    structureSources,
    addBioEmu2Contact,
    updateBioEmu2Contact,
    removeBioEmu2Contact,
    contactErrors = [],
    contactRowErrors = {},
}: BioEmu2ControlsPanelProps) {
    return (
        <div className="mt-4 space-y-4" data-bioemu2-controls="true">
            <div className="grid gap-4 md:grid-cols-2">
                <label className="space-y-1 text-sm md:col-span-2">
                    Sampling workflow
                    <select
                        aria-label="BioEmu2 sampling workflow"
                        value={form.bioemu2SamplingKind}
                        onChange={(event) => {
                            const nextKind = event.target.value as CmBioEmu2SamplingKind;
                            setForm((current) => ({
                                ...current,
                                bioemu2SamplingKind: nextKind,
                                bioemu2Mode: nextKind === 'propagation' ? 'equilibrium' : current.bioemu2Mode,
                            }));
                        }}
                        className={inputClass}
                    >
                        <option value="equilibrium">Equilibrium / Structure</option>
                        <option value="propagation">Time-lagged propagation</option>
                    </select>
                </label>
                <label className="space-y-1 text-sm">
                    Ordered seeds
                    <input aria-label="Ordered seeds" value={form.seeds} onChange={(event) => update('seeds', event.target.value)} className={inputClass} inputMode="numeric" />
                </label>
                <label className="space-y-1 text-sm">
                    Samples per seed
                    <span className="flex items-center gap-3">
                        <input aria-label="Samples per seed" type="range" min={1} max={100} value={form.samples} onChange={(event) => update('samples', Number(event.target.value))} className="w-full accent-orange-500" />
                        <output className="w-10 text-right text-white">{form.samples}</output>
                    </span>
                </label>
                <label className="space-y-1 text-sm">
                    Mode
                    <select
                        aria-label="BioEmu2 mode"
                        value={form.bioemu2SamplingKind === 'propagation' ? 'equilibrium' : form.bioemu2Mode}
                        disabled={form.bioemu2SamplingKind === 'propagation'}
                        onChange={(event) => update('bioemu2Mode', event.target.value as CmBioEmu2Mode)}
                        className={inputClass}
                    >
                        <option value="equilibrium">Equilibrium sampling</option>
                        <option value="structure">Structure prediction</option>
                    </select>
                    {form.bioemu2SamplingKind === 'propagation' && (
                        <span className="block text-[11px] text-indigo-200">Locked to equilibrium mode for time-lagged propagation.</span>
                    )}
                </label>
                <label className="space-y-1 text-sm">
                    Sampler preset
                    <select aria-label="BioEmu2 sampler preset" value={form.bioemu2SamplerPreset} onChange={(event) => update('bioemu2SamplerPreset', event.target.value as CmBioEmu2SamplerPreset)} className={inputClass}>
                        <option value="default">Default</option>
                        <option value="physicality">Physicality steering</option>
                    </select>
                </label>
                <label className="space-y-1 text-sm">
                    Denoising steps
                    <input aria-label="BioEmu2 denoising steps" type="number" min={1} max={2000} step={1} value={form.bioemu2NumSteps} onChange={(event) => update('bioemu2NumSteps', Number(event.target.value))} className={inputClass} />
                </label>
                <label className="space-y-1 text-sm">
                    Batch size
                    <input aria-label="BioEmu2 batch size" type="number" min={1} max={128} step={1} value={form.bioemu2BatchSize} onChange={(event) => update('bioemu2BatchSize', Number(event.target.value))} className={inputClass} />
                </label>
                <label className="space-y-1 text-sm">
                    Precision
                    <select aria-label="BioEmu2 precision" value={form.bioemu2Precision} onChange={(event) => update('bioemu2Precision', event.target.value as CmBioEmu2Precision)} className={inputClass}>
                        <option value="bf16-mixed">bf16-mixed</option>
                        <option value="32-true">32-true</option>
                    </select>
                </label>
                <label className="space-y-1 text-sm">
                    Physicality check mode
                    <select aria-label="BioEmu2 physicality check mode" value={form.bioemu2PhysicalityFilterMode} onChange={(event) => update('bioemu2PhysicalityFilterMode', event.target.value as CmBioEmu2PhysicalityMode)} className={inputClass}>
                        <option value="high_quality">High quality</option>
                        <option value="high_quality_per_residue">High quality per residue</option>
                        <option value="no_violations">No violations</option>
                        <option value="no_filter">No filter</option>
                    </select>
                    <span className="block text-[11px] text-slate-500">All generated frames are retained in the ensemble with physicality status annotations.</span>
                </label>
            </div>
            {form.bioemu2SamplingKind === 'propagation' && (
                <div className="space-y-3 rounded-xl border border-indigo-500/30 bg-indigo-500/5 p-3" data-bioemu2-propagation-controls="true">
                    <div>
                        <h4 className="text-sm font-medium text-white">Time-lagged propagation &amp; rollouts</h4>
                        <p className="text-xs text-slate-400">Condition propagation on verified registered mmCIF starting conformations (x0), including promoted prior CM equilibrium candidates.</p>
                    </div>
                    <div className="grid gap-3 md:grid-cols-2">
                        <label className="space-y-1 text-sm">
                            Propagation mode
                            <select aria-label="BioEmu2 propagation mode" value={form.bioemu2PropagationMode} onChange={(event) => update('bioemu2PropagationMode', event.target.value as CmBioEmu2PropagationMode)} className={inputClass}>
                                <option value="endpoints">Endpoints (single lag step)</option>
                                <option value="rollout">Sequential rollout (multi-step)</option>
                            </select>
                        </label>
                        <label className="space-y-1 text-sm">
                            Lag time (ns)
                            <input aria-label="BioEmu2 lag time (ns)" type="number" min={0.001} max={1000000} step="any" value={Number.isFinite(form.bioemu2LagTimeNs) ? form.bioemu2LagTimeNs : ''} onChange={(event) => update('bioemu2LagTimeNs', event.target.value === '' ? Number.NaN : Number(event.target.value))} className={inputClass} />
                        </label>
                        {form.bioemu2PropagationMode === 'rollout' && (
                            <label className="space-y-1 text-sm md:col-span-2">
                                Rollout steps
                                <input aria-label="BioEmu2 rollout steps" type="number" min={1} max={2000} step={1} value={Number.isFinite(form.bioemu2RolloutSteps) ? form.bioemu2RolloutSteps : ''} onChange={(event) => update('bioemu2RolloutSteps', event.target.value === '' ? Number.NaN : Number(event.target.value))} className={inputClass} />
                                <span className="block text-[11px] text-slate-400">≥ 11 steps yields 12+ frames (including step 0) for BioModStack Stats Toolkit convergence diagnostics.</span>
                            </label>
                        )}
                    </div>
                    <div className="space-y-2" data-bioemu2-x0-picker="true">
                        <label className="block space-y-1 text-sm">
                            Starting conformations (x0)
                            <select
                                multiple
                                aria-label="Starting conformations (x0)"
                                value={form.bioemu2X0Ids}
                                onChange={(event) => update('bioemu2X0Ids', Array.from(event.target.selectedOptions, (option) => option.value).slice(0, 64))}
                                className={`${inputClass} min-h-24`}
                            >
                                {structureSources.map((source) => (
                                    <option key={source.source_id} value={source.source_id}>{x0SourceOptionLabel(source)}</option>
                                ))}
                            </select>
                            <span className="block text-[11px] text-slate-400">Select 1 to 64 registered mmCIF structure uploads or prior CM equilibrium structure artifacts.</span>
                        </label>
                        {structureSources.length === 0 && (
                            <p className="text-xs text-amber-200">No registered mmCIF starting conformations available yet. Upload an mmCIF or register a prior run artifact in Source browser.</p>
                        )}
                        {form.bioemu2X0Ids.length > 0 && (
                            <div className="flex flex-wrap gap-1.5" data-bioemu2-x0-selected="true">
                                {form.bioemu2X0Ids.map((id, idx) => {
                                    const matched = structureSources.find((source) => source.source_id === id);
                                    return (
                                        <span key={id} className="inline-flex items-center gap-1.5 rounded-lg border border-indigo-400/40 bg-slate-950/70 px-2 py-1 text-[11px] text-indigo-100">
                                            <span>x0 #{idx + 1}: {matched ? x0SourceOptionLabel(matched) : id}</span>
                                            <button type="button" aria-label={`Remove x0 ${id}`} onClick={() => update('bioemu2X0Ids', form.bioemu2X0Ids.filter((item) => item !== id))} className="text-rose-300 hover:text-rose-200">×</button>
                                        </span>
                                    );
                                })}
                            </div>
                        )}
                    </div>
                </div>
            )}
            <label className="flex cursor-pointer items-center gap-2 rounded-lg border border-slate-800 p-3 text-sm">
                <input type="checkbox" aria-label="Compute pairwise CA-RMSD" checked={form.bioemu2ComputePairwiseRmsd} onChange={(event) => update('bioemu2ComputePairwiseRmsd', event.target.checked)} className={checkClass} />
                Compute pairwise CA-RMSD (for controller Stats Toolkit MDS)
            </label>
            <div className="space-y-3 rounded-xl border border-slate-800 bg-slate-950/40 p-3" data-bioemu2-contacts-editor="true">
                <div className="flex flex-wrap items-center justify-between gap-2">
                    <div>
                        <h4 className="text-sm font-medium text-white">Contact conditioning</h4>
                        <p className="text-xs text-slate-500">Optional inter-residue upper-bound distance constraints ({BIOEMU2_CONTACT_MIN_MAX_DISTANCE.toFixed(1)}–{BIOEMU2_CONTACT_MAX_MAX_DISTANCE.toFixed(1)} Å; BioEmu2 Contact supports max distance only).</p>
                    </div>
                    <button type="button" onClick={addBioEmu2Contact} className="rounded-lg border border-orange-400/40 px-3 py-1.5 text-xs font-medium text-orange-200 hover:border-orange-400">Add contact</button>
                </div>
                {form.bioemu2Contacts.length > 512 && contactErrors.length > 0 && (
                    <p role="alert" className="rounded-lg border border-red-500/30 bg-red-500/10 px-2.5 py-1.5 text-xs text-red-200">BioEmu2 contact conditioning cannot exceed 512 constraints.</p>
                )}
                {form.bioemu2Contacts.length === 0 ? (
                    <p className="text-xs text-slate-500">No contact constraints configured.</p>
                ) : (
                    <div className="space-y-2">
                        {form.bioemu2Contacts.map((row, idx) => {
                            const rowErrs = contactRowErrors[row.id] || [];
                            const hasUnsupportedMin = row.min_distance_angstrom.trim() !== '';
                            return (
                                <div
                                    key={row.id}
                                    data-bioemu2-contact-row={idx}
                                    className={`space-y-2 rounded-lg border bg-slate-900/60 p-2.5 ${rowErrs.length ? 'border-red-500/50' : 'border-slate-800'}`}
                                >
                                    <div className="grid gap-2 sm:grid-cols-6">
                                        <label className="space-y-1 text-[11px] text-slate-400">Chain A<input aria-label={`Contact ${idx + 1} chain A`} value={row.chain_a} onChange={(event) => updateBioEmu2Contact(row.id, 'chain_a', event.target.value)} className={inputClass} /></label>
                                        <label className="space-y-1 text-[11px] text-slate-400">Residue A<input aria-label={`Contact ${idx + 1} residue A`} type="number" min={1} step={1} value={row.residue_a} onChange={(event) => updateBioEmu2Contact(row.id, 'residue_a', event.target.value)} className={inputClass} /></label>
                                        <label className="space-y-1 text-[11px] text-slate-400">Chain B<input aria-label={`Contact ${idx + 1} chain B`} value={row.chain_b} onChange={(event) => updateBioEmu2Contact(row.id, 'chain_b', event.target.value)} className={inputClass} /></label>
                                        <label className="space-y-1 text-[11px] text-slate-400">Residue B<input aria-label={`Contact ${idx + 1} residue B`} type="number" min={1} step={1} value={row.residue_b} onChange={(event) => updateBioEmu2Contact(row.id, 'residue_b', event.target.value)} className={inputClass} /></label>
                                        <label className="space-y-1 text-[11px] text-slate-400">Max dist (Å)<input aria-label={`Contact ${idx + 1} max distance (Å)`} type="number" min={BIOEMU2_CONTACT_MIN_MAX_DISTANCE} max={BIOEMU2_CONTACT_MAX_MAX_DISTANCE} step={0.5} value={row.max_distance_angstrom} onChange={(event) => updateBioEmu2Contact(row.id, 'max_distance_angstrom', event.target.value)} className={inputClass} /></label>
                                        <div className="flex items-end justify-end gap-1.5">
                                            <button type="button" aria-label={`Remove contact ${idx + 1}`} onClick={() => removeBioEmu2Contact(row.id)} className="rounded-lg border border-red-500/40 px-2.5 py-2 text-xs text-red-200 hover:border-red-400">Remove</button>
                                        </div>
                                    </div>
                                    {hasUnsupportedMin && (
                                        <div className="flex flex-wrap items-center justify-between gap-2 rounded border border-amber-500/30 bg-amber-500/10 px-2.5 py-1.5 text-xs text-amber-100">
                                            <span>Unsupported min_distance_angstrom: <code className="font-mono">{row.min_distance_angstrom}</code> (BioEmu2 Contact supports max distance only).</span>
                                            <button type="button" aria-label={`Clear contact ${idx + 1} min distance`} onClick={() => updateBioEmu2Contact(row.id, 'min_distance_angstrom', '')} className="rounded border border-amber-400/40 px-2 py-0.5 text-[11px] text-amber-100 hover:border-amber-300">Clear min distance</button>
                                        </div>
                                    )}
                                    {rowErrs.length > 0 && (
                                        <p role="alert" data-bioemu2-contact-error={row.id} className="text-xs text-red-300">{rowErrs.join(' ')}</p>
                                    )}
                                </div>
                            );
                        })}
                    </div>
                )}
            </div>
            <label className="block space-y-1 text-sm">
                Feature policy
                <select value={form.featureMode} onChange={(event) => update('featureMode', event.target.value as CmFeaturePolicy['mode'])} className={inputClass}>
                    <option value="regenerate_mutated_protein_v1">Regenerate changed protein</option>
                    <option value="paired_regenerate_changed_protein_v1">Regenerate matched WT and mutant</option>
                    <option value="features_disabled_control_v1">Feature-disabled control</option>
                </select>
            </label>
            <label className="flex items-center gap-2 rounded-lg border border-slate-800 p-3 text-sm">
                <input type="checkbox" checked={form.proteinMsa} onChange={(event) => update('proteinMsa', event.target.checked)} className={checkClass} />
                Protein MSA (via BMS MSA policy)
            </label>
            <HostedMsaControls value={form.msaSettings} onChange={(value) => update('msaSettings', value)} />
            <StateComparisonControls form={form} update={update} />
        </div>
    );
}
