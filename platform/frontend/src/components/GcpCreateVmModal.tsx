import { useEffect, useState } from 'react';
import {
    formatGcpProvisioningModelLabel, formatGcpQuotaEntries, isGcpModelAvailableForFamily, validateGcpCreateInput,
    type GcpCreateInstanceRequest, type GcpMachinePreset, type GcpProviderConfigStatus, type GcpProvisioningModel,
    type GcpTerminationAction,
} from '../lib/api';
import {
    estimateGcpDiskCost, formatProvisioningTradeoff, GCP_WORKLOAD_RECOMMENDATIONS, groupGcpZonesByRegion,
    readGcpRegionQuota, resolveRecommendedModel, sortAndFilterGcpPresets, zoneToGcpRegion,
    type GcpWorkloadRecommendation,
} from '../lib/api/gcpAdvisor';

type CreateFormState = {
    machineOption: string; customMachine: string; model: GcpProvisioningModel; termination: GcpTerminationAction;
    region: string; zone: string; diskGb: string; maxRun: string; reqValid: string; name: string;
    error: string | null; confirmOpen: boolean;
};

const INITIAL_FORM: CreateFormState = {
    machineOption: 'g4-standard-48', customMachine: '', model: 'SPOT', termination: 'DELETE',
    region: 'auto', zone: 'auto', diskGb: '200', maxRun: '14400', reqValid: '0', name: '', error: null, confirmOpen: false,
};
const MODELS: ReadonlyArray<GcpProvisioningModel> = ['SPOT', 'FLEX_START', 'STANDARD'];
const CUSTOM_MACHINE = '__custom__';
const FLEX_PRESETS = [{ label: '1h', s: 3600 }, { label: '4h', s: 14400 }, { label: '8h', s: 28800 }, { label: '24h', s: 86400 }, { label: '7d', s: 604800 }] as const;
const INPUT_CLS = 'rounded-lg border border-[var(--border-primary)] bg-[var(--bg-primary)] px-2 py-1 text-xs text-[var(--text-primary)] disabled:opacity-50';
const LBL_CLS = 'flex flex-col gap-1 text-[var(--text-secondary)]';

const numVal = (v: unknown): number | null => (typeof v === 'number' && Number.isFinite(v) ? v : null);
const inferFamily = (mt: string, preset?: GcpMachinePreset) => preset?.family || (mt.startsWith('g2-') ? 'g2' : mt.startsWith('g4-') ? 'g4' : mt.split('-')[0] || 'g4');

/** Modal dialog for workload advisor, region/zone selection, cost & quota checks, presets, and confirmed VM launch. */
export function GcpCreateVmModal({ open, config, presets, isPending, errorMessage, onSubmit, onClose }: {
    open: boolean; config: GcpProviderConfigStatus | null; presets: GcpMachinePreset[];
    isPending: boolean; errorMessage: string | null;
    onSubmit: (payload: GcpCreateInstanceRequest) => void; onClose: () => void;
}) {
    const [form, setForm] = useState<CreateFormState>(INITIAL_FORM);
    const [activeWorkloadId, setActiveWorkloadId] = useState<GcpWorkloadRecommendation['id'] | null>(null);
    const [familyFilter, setFamilyFilter] = useState<'all' | 'g4' | 'g2' | 'quota_ready'>('all');
    const [sortBy, setSortBy] = useState<'recommended' | 'cheapest' | 'vram'>('recommended');
    const patchForm = (patch: Partial<CreateFormState>) => setForm((prev) => ({ ...prev, confirmOpen: false, error: null, ...patch }));

    useEffect(() => {
        if (!open) return;
        const onKeyDown = (event: KeyboardEvent) => { if (event.key === 'Escape' && !isPending) onClose(); };
        window.addEventListener('keydown', onKeyDown);
        return () => window.removeEventListener('keydown', onKeyDown);
    }, [open, isPending, onClose]);

    if (!open) return null;

    const quotas = config ? config.quotas : null;
    const quotaEntries = formatGcpQuotaEntries(quotas);
    const resolvedMachineOption = form.machineOption === CUSTOM_MACHINE
        ? CUSTOM_MACHINE
        : presets.length === 0 || presets.some((p) => p.machine_type === form.machineOption) ? form.machineOption : presets[0].machine_type;
    const effectiveMachineType = resolvedMachineOption === CUSTOM_MACHINE ? form.customMachine.trim() : resolvedMachineOption;
    const selectedPreset = presets.find((p) => p.machine_type === effectiveMachineType);
    const selectedFamily = inferFamily(effectiveMachineType, selectedPreset);
    const selectedDiskType = selectedPreset?.disk_type ?? (selectedFamily === 'g2' ? 'pd-balanced' : 'hyperdisk-balanced');
    const rawZones = selectedPreset?.candidate_zones.length ? selectedPreset.candidate_zones
        : selectedFamily === 'g2' && Array.isArray(config?.default_g2_zones) ? config.default_g2_zones
            : Array.isArray(config?.default_zones) ? config.default_zones : [];
    const candidateZones = rawZones.filter((z): z is string => typeof z === 'string' && Boolean(z.trim()));
    const regionGroups = groupGcpZonesByRegion(candidateZones);
    const effectiveRegion = form.region !== 'auto' && regionGroups.some((g) => g.region === form.region) ? form.region : 'auto';
    const visibleZones = effectiveRegion === 'auto' ? candidateZones : (regionGroups.find((g) => g.region === effectiveRegion)?.zones ?? candidateZones);
    const effectiveZone = form.zone !== 'auto' && visibleZones.includes(form.zone)
        ? form.zone
        : effectiveRegion === 'auto' ? 'auto' : (visibleZones[0] ?? 'auto');

    const selectedModelAvail = isGcpModelAvailableForFamily(quotas, selectedFamily, form.model);
    const selectedEstRate = selectedPreset ? numVal(selectedPreset.estimated_hourly_usd[form.model]) : null;
    const parsedDiskGb = Number(form.diskGb);
    const diskCost = estimateGcpDiskCost(selectedDiskType, parsedDiskGb);
    const totalHourly = selectedEstRate != null ? selectedEstRate + diskCost.hourlyUsd : null;
    const inspectRegion = effectiveZone !== 'auto' ? zoneToGcpRegion(effectiveZone) : (regionGroups[0]?.region ?? 'us-central1');
    const regionQuota = readGcpRegionQuota(quotas, selectedFamily, form.model, inspectRegion);
    const diskOverQuota = selectedDiskType === 'hyperdisk-balanced' && regionQuota.hyperdiskGb != null && Number.isFinite(parsedDiskGb) && parsedDiskGb > regionQuota.hyperdiskGb;
    const trimmedName = form.name.trim();
    const displayedPresets = sortAndFilterGcpPresets(presets, quotas, familyFilter, sortBy, form.model);
    const activeWorkload = GCP_WORKLOAD_RECOMMENDATIONS.find((w) => w.id === activeWorkloadId) ?? null;

    const selectPreset = (preset: GcpMachinePreset, preferred?: GcpProvisioningModel) => {
        const nextModel = preferred ?? resolveRecommendedModel(quotas, preset.family, form.model);
        const keepZone = form.zone !== 'auto' && preset.candidate_zones.includes(form.zone);
        const keepRegion = form.region !== 'auto' && preset.candidate_zones.some((z) => zoneToGcpRegion(z) === form.region);
        patchForm({
            machineOption: preset.machine_type, customMachine: '', model: nextModel,
            region: keepRegion ? form.region : 'auto',
            zone: keepZone ? form.zone : 'auto',
        });
    };
    const applyWorkload = (rec: GcpWorkloadRecommendation) => {
        setActiveWorkloadId(rec.id);
        const preset = presets.find((p) => p.machine_type === rec.machineType);
        const family = inferFamily(rec.machineType, preset);
        const model = resolveRecommendedModel(quotas, family, rec.preferredModel);
        patchForm({
            machineOption: preset ? preset.machine_type : CUSTOM_MACHINE,
            customMachine: preset ? '' : rec.machineType,
            model,
            region: 'auto',
            zone: 'auto',
            diskGb: String(rec.diskGb),
            ...(rec.maxRunSeconds ? { maxRun: String(rec.maxRunSeconds) } : {}),
        });
    };
    const validateForm = () => validateGcpCreateInput({
        machineType: effectiveMachineType, family: selectedFamily, model: form.model, modelAvail: selectedModelAvail,
        termination: form.termination, zone: effectiveZone, diskGb: form.diskGb, maxRun: form.maxRun, reqValid: form.reqValid, name: form.name,
    });
    const handleClose = () => {
        if (isPending) return;
        setForm(INITIAL_FORM);
        setActiveWorkloadId(null);
        onClose();
    };

    return (
        <div
            className="fixed inset-0 z-50 flex items-center justify-center bg-black/65 p-4 backdrop-blur-sm"
            onClick={(e) => { if (e.target === e.currentTarget) handleClose(); }}
        >
            <div
                role="dialog"
                aria-modal="true"
                aria-label="Create GCP Compute Engine VM"
                className="flex max-h-[90vh] w-full max-w-5xl flex-col overflow-hidden rounded-2xl border border-[var(--border-primary)] bg-[var(--bg-primary)] shadow-2xl"
            >
                <div className="flex items-center justify-between gap-3 border-b border-[var(--border-primary)] bg-[var(--surface-control,var(--bg-secondary))] px-4 py-3">
                    <div className="flex flex-wrap items-center gap-x-2.5 gap-y-1">
                        <h3 className="text-sm font-semibold text-[var(--text-primary)]">Create GCP Compute Engine VM</h3>
                        {config?.project && <span className="text-xs text-[var(--text-secondary)]">Project: {config.project}</span>}
                        {config?.auth_mode && <span className="text-xs text-[var(--text-muted)]">Auth: {config.auth_mode}</span>}
                    </div>
                    <button type="button" disabled={isPending} onClick={handleClose} aria-label="Close create GCP VM dialog"
                        className="rounded-lg border border-[var(--border-primary)] bg-[var(--bg-primary)] px-2.5 py-1 text-xs text-[var(--text-secondary)] hover:text-[var(--text-primary)] disabled:opacity-50">
                        Close
                    </button>
                </div>

                <div className="space-y-3 overflow-y-auto p-4 text-xs">
                    {config?.configured && quotas && (quotas.quotas_available ? (
                        <div aria-label="GCP quota summary" className="flex flex-wrap items-center gap-x-3 gap-y-1 rounded-xl border border-[var(--border-primary)] bg-[var(--surface-control,var(--bg-secondary))] px-3 py-2 text-xs text-[var(--text-secondary)]">
                            <span className="font-semibold text-[var(--text-primary)]">Quotas</span>
                            {quotaEntries.map(([lbl, val]) => <span key={lbl} className="tabular-nums"><span className="text-[var(--text-muted)]">{lbl}:</span> {val}</span>)}
                            {quotas.notice && <span className="text-[var(--text-muted)]">{quotas.notice}</span>}
                        </div>
                    ) : (
                        <div aria-label="GCP quota notice" className="rounded-xl border border-[var(--border-primary)] bg-[var(--surface-control,var(--bg-secondary))] px-3 py-2 text-xs text-[var(--text-muted)]">
                            {quotas.notice || 'Cloud Quotas unavailable; refresh and VM creation remain enabled.'}
                        </div>
                    ))}

                    <div aria-label="GCP workload advisor" className="space-y-1.5 rounded-xl border border-[var(--border-primary)] bg-[var(--surface-control,var(--bg-secondary))] px-3 py-2.5">
                        <div className="flex flex-wrap items-center justify-between gap-2">
                            <span className="font-semibold text-[var(--text-primary)]">Workload advisor — pick what you are running:</span>
                            <div className="flex flex-wrap gap-1.5">
                                {GCP_WORKLOAD_RECOMMENDATIONS.map((rec) => (
                                    <button key={rec.id} type="button" disabled={isPending} onClick={() => applyWorkload(rec)}
                                        className={`rounded-lg border px-2 py-1 text-[11px] font-medium transition-colors ${activeWorkloadId === rec.id ? 'border-emerald-500/50 bg-emerald-500/15 text-emerald-200' : 'border-[var(--border-primary)] bg-[var(--bg-primary)] text-[var(--text-secondary)] hover:text-[var(--text-primary)]'}`}>
                                        {rec.label}
                                    </button>
                                ))}
                            </div>
                        </div>
                        {activeWorkload && (
                            <p className="text-[11px] text-emerald-200/90">
                                Recommended: <span className="font-mono font-semibold">{activeWorkload.machineType}</span> ({formatGcpProvisioningModelLabel(form.model)}, {activeWorkload.diskGb} GB disk) — {activeWorkload.why}
                            </p>
                        )}
                    </div>

                    {config?.configured && presets.length > 0 && (
                        <div className="space-y-2">
                            <div className="flex flex-wrap items-center justify-between gap-2">
                                <div className="flex flex-wrap items-center gap-1" role="group" aria-label="Filter GCP presets">
                                    {([['all', 'All shapes'], ['g4', 'G4 Blackwell'], ['g2', 'G2 L4'], ['quota_ready', 'Quota ready']] as const).map(([key, label]) => (
                                        <button key={key} type="button" onClick={() => setFamilyFilter(key)}
                                            className={`rounded-lg border px-2 py-0.5 text-[11px] ${familyFilter === key ? 'border-emerald-500/50 bg-emerald-500/15 text-emerald-200' : 'border-[var(--border-primary)] bg-[var(--bg-primary)] text-[var(--text-muted)]'}`}>
                                            {label}
                                        </button>
                                    ))}
                                </div>
                                <label className="flex items-center gap-1.5 text-[11px] text-[var(--text-muted)]">
                                    <span>Sort</span>
                                    <select aria-label="Sort GCP presets" value={sortBy} onChange={(e) => setSortBy(e.target.value as 'recommended' | 'cheapest' | 'vram')} className={INPUT_CLS}>
                                        <option value="recommended">Recommended</option>
                                        <option value="cheapest">Lowest $/hr</option>
                                        <option value="vram">Most VRAM</option>
                                    </select>
                                </label>
                            </div>
                            <div aria-label="GCP machine presets" className="grid gap-2 md:grid-cols-2 lg:grid-cols-3">
                                {displayedPresets.map((preset) => {
                                    const isSelected = effectiveMachineType === preset.machine_type;
                                    const isRecommended = activeWorkload?.machineType === preset.machine_type;
                                    return (
                                        <div key={preset.machine_type}
                                            className={`flex flex-col justify-between gap-1 rounded-2xl border p-2.5 text-xs ${isSelected ? 'border-emerald-500/50 bg-emerald-500/5' : 'border-[var(--border-primary)] bg-[var(--surface-control,var(--bg-secondary))]'}`}>
                                            <div className="flex flex-wrap items-center justify-between gap-1">
                                                <span className="font-semibold text-[var(--text-primary)]">{preset.label}</span>
                                                <div className="flex items-center gap-1">
                                                    {isRecommended && <span className="rounded-full border border-sky-500/40 bg-sky-500/15 px-1.5 py-0.5 text-[10px] font-semibold text-sky-200">Best match</span>}
                                                    {preset.machine_type === 'g4-standard-48' && <span className="rounded-full border border-emerald-500/40 bg-emerald-500/15 px-1.5 py-0.5 text-[10px] font-semibold text-emerald-200">Default</span>}
                                                </div>
                                            </div>
                                            <div className="font-mono text-[11px] text-[var(--text-muted)]">{preset.machine_type} · {preset.disk_type}</div>
                                            <div className="text-[11px] text-[var(--text-secondary)]">{preset.gpu_count} × {preset.gpu_name} · {Math.round(preset.gpu_vram_mb / 1024)} GB VRAM · {preset.vcpus} vCPU · {preset.memory_gb} GB RAM</div>
                                            <div className="flex flex-wrap gap-1 pt-0.5">
                                                {MODELS.map((model) => {
                                                    const rate = numVal(preset.estimated_hourly_usd[model]);
                                                    const noQuota = isGcpModelAvailableForFamily(quotas, preset.family, model) === false;
                                                    return (
                                                        <button key={model} type="button" disabled={noQuota || isPending} onClick={() => selectPreset(preset, model)}
                                                            title={noQuota ? `${formatGcpProvisioningModelLabel(model)} has 0 quota for ${preset.family.toUpperCase()}` : `Configure ${preset.machine_type} (${formatGcpProvisioningModelLabel(model)})`}
                                                            className={`rounded-lg border px-2 py-0.5 text-[11px] tabular-nums transition-colors ${noQuota ? 'cursor-not-allowed border-slate-600/40 bg-slate-800/40 text-slate-500 line-through' : 'border-[var(--border-primary)] bg-[var(--bg-primary)] text-[var(--text-secondary)] hover:border-emerald-500/40 hover:text-[var(--text-primary)]'}`}>
                                                            {formatGcpProvisioningModelLabel(model)} {rate != null ? `est. $${rate.toFixed(3)}/hr` : 'n/a'}{noQuota ? ' (0 quota)' : ''}
                                                        </button>
                                                    );
                                                })}
                                            </div>
                                            {preset.advisory && <p className="text-[11px] text-amber-200/90">{preset.advisory}</p>}
                                        </div>
                                    );
                                })}
                            </div>
                        </div>
                    )}

                    <div aria-label="Create GCP VM form" className="space-y-3 rounded-2xl border border-[var(--border-primary)] bg-[var(--surface-control,var(--bg-secondary))] p-3">
                        <div className="grid gap-3 sm:grid-cols-2 lg:grid-cols-3">
                            <label className={LBL_CLS}>Machine type
                                <select aria-label="GCP machine type" value={resolvedMachineOption} disabled={isPending} className={INPUT_CLS} onChange={(e) => {
                                    const next = e.target.value; const np = presets.find((p) => p.machine_type === next);
                                    const keepZone = form.zone !== 'auto' && (!np || np.candidate_zones.includes(form.zone));
                                    const keepRegion = form.region !== 'auto' && (!np || np.candidate_zones.some((z) => zoneToGcpRegion(z) === form.region));
                                    patchForm({ machineOption: next, region: keepRegion ? form.region : 'auto', zone: keepZone ? form.zone : 'auto' });
                                }}>
                                    {presets.length > 0 ? presets.map((p) => <option key={p.machine_type} value={p.machine_type}>{p.label} ({p.machine_type})</option>)
                                        : <option value="g4-standard-48">G4 · 1× RTX PRO 6000 (g4-standard-48)</option>}
                                    <option value={CUSTOM_MACHINE}>Custom machine type…</option>
                                </select>
                            </label>
                            {form.machineOption === CUSTOM_MACHINE && (
                                <label className={LBL_CLS}>Custom machine type
                                    <input type="text" aria-label="Custom GCP machine type" value={form.customMachine} maxLength={63} disabled={isPending} placeholder="e.g. g4-standard-96" className={INPUT_CLS}
                                        onChange={(e) => patchForm({ customMachine: e.target.value })} />
                                </label>
                            )}
                            <label className={LBL_CLS}>Provisioning model
                                <select aria-label="GCP provisioning model" value={form.model} disabled={isPending} className={INPUT_CLS}
                                    onChange={(e) => patchForm({ model: e.target.value as GcpProvisioningModel })}>
                                    {MODELS.map((m) => {
                                        const noQuota = isGcpModelAvailableForFamily(quotas, selectedFamily, m) === false;
                                        const r = selectedPreset ? numVal(selectedPreset.estimated_hourly_usd[m]) : null;
                                        return <option key={m} value={m} disabled={noQuota}>{formatGcpProvisioningModelLabel(m)}{r != null ? ` · est. $${r.toFixed(3)}/hr` : ''}{noQuota ? ' (0 quota)' : ''}</option>;
                                    })}
                                </select>
                            </label>
                            <label className={LBL_CLS}>Termination action
                                <select aria-label="GCP termination action" value={form.termination} disabled={isPending} className={INPUT_CLS}
                                    onChange={(e) => patchForm({ termination: e.target.value as GcpTerminationAction })}>
                                    <option value="DELETE">DELETE (destroy VM &amp; disk)</option>
                                    <option value="STOP">STOP (keep boot disk)</option>
                                </select>
                            </label>
                            <label className={LBL_CLS}>Region
                                <select aria-label="GCP region" value={effectiveRegion} disabled={isPending} className={INPUT_CLS} onChange={(e) => {
                                    const nextRegion = e.target.value;
                                    const firstZone = regionGroups.find((g) => g.region === nextRegion)?.zones[0] ?? 'auto';
                                    patchForm({ region: nextRegion, zone: nextRegion === 'auto' ? 'auto' : firstZone, ...(nextRegion === 'auto' ? { reqValid: '0' } : {}) });
                                }}>
                                    <option value="auto">All verified regions (auto)</option>
                                    {regionGroups.map((g) => {
                                        const rq = readGcpRegionQuota(quotas, selectedFamily, form.model, g.region);
                                        const qSuffix = rq.gpuLimit != null ? ` · GPU quota: ${rq.gpuLimit}` : '';
                                        return <option key={g.region} value={g.region}>{g.label}{qSuffix}</option>;
                                    })}
                                </select>
                            </label>
                            <label className={LBL_CLS}>Zone
                                <select aria-label="GCP zone" value={effectiveZone} disabled={isPending} className={INPUT_CLS} onChange={(e) => {
                                    const nextZone = e.target.value;
                                    patchForm({ zone: nextZone, region: nextZone === 'auto' ? 'auto' : zoneToGcpRegion(nextZone), ...(nextZone === 'auto' ? { reqValid: '0' } : {}) });
                                }}>
                                    {effectiveRegion === 'auto' && <option value="auto">Auto (fail-fast verified zones)</option>}
                                    {visibleZones.map((z) => <option key={z} value={z}>{z}</option>)}
                                </select>
                            </label>
                            <label className={LBL_CLS}>Boot disk size (GB, 50–450)
                                <input type="number" aria-label="GCP boot disk size (GB)" min={50} max={450} step={1} value={form.diskGb} disabled={isPending} className={INPUT_CLS}
                                    onChange={(e) => patchForm({ diskGb: e.target.value })} />
                                <span className="text-[11px] text-[var(--text-muted)]">
                                    {selectedDiskType === 'hyperdisk-balanced' ? 'Hyperdisk Balanced (free 3,000 IOPS / 140 MiB/s)' : `${selectedDiskType} persistent boot disk`}
                                </span>
                            </label>
                            <label className={LBL_CLS}>VM name (optional)
                                <input type="text" aria-label="GCP VM name" value={form.name} maxLength={63} disabled={isPending} placeholder="Auto-generated if blank" className={INPUT_CLS}
                                    onChange={(e) => patchForm({ name: e.target.value })} />
                            </label>
                        </div>

                        {form.model === 'FLEX_START' && (
                            <div className="grid gap-3 rounded-xl border border-[var(--border-primary)] bg-[var(--bg-primary)]/50 p-2.5 sm:grid-cols-2">
                                <div className="space-y-1.5">
                                    <label className={LBL_CLS}>Max run duration (seconds, 600–604800)
                                        <input type="number" aria-label="Flex-start max run duration (seconds)" min={600} max={604800} step={60} value={form.maxRun} disabled={isPending} className={INPUT_CLS}
                                            onChange={(e) => patchForm({ maxRun: e.target.value })} />
                                    </label>
                                    <div className="flex flex-wrap gap-1">
                                        {FLEX_PRESETS.map((p) => (
                                            <button key={p.label} type="button" disabled={isPending} onClick={() => patchForm({ maxRun: String(p.s) })}
                                                className={`rounded border px-2 py-0.5 text-[11px] ${form.maxRun === String(p.s) ? 'border-emerald-500/50 bg-emerald-500/15 text-emerald-200' : 'border-[var(--border-primary)] bg-[var(--bg-primary)] text-[var(--text-muted)]'}`}>
                                                {p.label}
                                            </button>
                                        ))}
                                    </div>
                                </div>
                                <label className={LBL_CLS}>Request valid for (seconds, 0 or 90–7200)
                                    <input type="number" aria-label="Flex-start request valid for (seconds)" min={0} max={7200} step={1} value={effectiveZone === 'auto' ? '0' : form.reqValid}
                                        disabled={effectiveZone === 'auto' || isPending} className={INPUT_CLS} onChange={(e) => patchForm({ reqValid: e.target.value })} />
                                    <span className="text-[11px] text-[var(--text-muted)]">
                                        {effectiveZone === 'auto' ? '0s enforced for auto multi-zone fail-fast sweep.' : 'Use 0 for immediate fail-fast or 90–7200s to queue in this single zone.'}
                                    </span>
                                </label>
                            </div>
                        )}

                        <div aria-label="GCP cost and quota estimate" className="grid gap-2 rounded-xl border border-[var(--border-primary)] bg-[var(--bg-primary)]/60 p-2.5 text-[11px] sm:grid-cols-3">
                            <div>
                                <div className="font-semibold text-[var(--text-primary)]">Estimated cost</div>
                                <div className="tabular-nums text-[var(--text-secondary)]">
                                    {totalHourly != null ? `~$${totalHourly.toFixed(3)}/hr · ~$${(totalHourly * 4).toFixed(2)} / 4h` : 'Custom rate (see GCP pricing)'}
                                </div>
                                <div className="text-[var(--text-muted)]">
                                    Disk: ~${diskCost.hourlyUsd.toFixed(3)}/hr (~${diskCost.monthlyUsd.toFixed(0)}/mo{form.termination === 'DELETE' ? ', $0 idle' : ' if stopped'})
                                </div>
                            </div>
                            <div>
                                <div className="font-semibold text-[var(--text-primary)]">Quota headroom ({inspectRegion})</div>
                                <div className={`tabular-nums ${selectedModelAvail === false ? 'text-amber-200' : 'text-[var(--text-secondary)]'}`}>
                                    GPU ({formatGcpProvisioningModelLabel(form.model)}): {regionQuota.gpuLimit != null ? `${regionQuota.gpuLimit} regional` : 'n/a'}{regionQuota.globalGpuLimit != null ? ` · ${regionQuota.globalGpuLimit} global` : ''}
                                </div>
                                <div className={`tabular-nums ${diskOverQuota ? 'text-amber-200' : 'text-[var(--text-muted)]'}`}>
                                    {selectedDiskType === 'hyperdisk-balanced' && regionQuota.hyperdiskGb != null ? `Hyperdisk: ${form.diskGb || '0'} / ${regionQuota.hyperdiskGb} GB` : `Boot disk: ${form.diskGb || '0'} GB ${selectedDiskType}`}
                                </div>
                            </div>
                            <div>
                                <div className="font-semibold text-[var(--text-primary)]">Provisioning profile</div>
                                <div className="text-[var(--text-muted)]">{formatProvisioningTradeoff(form.model, selectedFamily)}</div>
                            </div>
                        </div>

                        <div className="space-y-1 text-[11px] text-[var(--text-muted)]">
                            {selectedPreset?.advisory && <p className="text-amber-200">{selectedPreset.advisory}</p>}
                            {selectedModelAvail === false && <p className="text-amber-200">{formatGcpProvisioningModelLabel(form.model)} has 0 quota for {selectedFamily.toUpperCase()} in configured regions. Select a provisioning model with available quota.</p>}
                            {diskOverQuota && <p className="text-amber-200">Requested {form.diskGb} GB exceeds {inspectRegion} Hyperdisk Balanced quota ({regionQuota.hyperdiskGb} GB).</p>}
                            <p>{form.termination === 'DELETE' ? 'On preemption or max-run termination, DELETE destroys the VM and boot disk so no idle disk charges accrue.' : 'STOP retains the boot disk after preemption or manual stop; persistent disk storage billing continues until the VM is deleted.'}</p>
                        </div>

                        {(form.error || errorMessage) && (
                            <div role="alert" className="rounded-xl border border-red-500/30 bg-red-500/10 p-2 text-xs text-red-200">
                                {form.error ?? `Create GCP VM failed: ${errorMessage}`}
                            </div>
                        )}

                        {!form.confirmOpen ? (
                            <div className="flex flex-wrap items-center gap-2">
                                <button type="button" disabled={isPending || selectedModelAvail === false} onClick={() => {
                                    const res = validateForm();
                                    setForm((prev) => res.ok ? { ...prev, error: null, confirmOpen: true } : { ...prev, error: res.error, confirmOpen: false });
                                }} className="rounded-lg border border-emerald-500/40 bg-emerald-500/10 px-3 py-1.5 text-xs font-semibold text-emerald-200 disabled:opacity-50">Review &amp; create VM</button>
                                <button type="button" disabled={isPending} onClick={handleClose}
                                    className="rounded-lg border border-[var(--border-primary)] bg-[var(--bg-primary)] px-2.5 py-1.5 text-xs text-[var(--text-secondary)]">Cancel</button>
                            </div>
                        ) : (
                            <div role="region" aria-label="Confirm GCP VM creation" className="flex flex-wrap items-center justify-between gap-2 rounded-xl border border-amber-500/30 bg-amber-500/10 p-2.5 text-xs text-amber-100">
                                <span>
                                    Confirm creating GCP {effectiveMachineType} ({formatGcpProvisioningModelLabel(form.model)}
                                    {selectedEstRate != null ? `, est. $${selectedEstRate.toFixed(3)}/hr` : ''}, {form.termination}, zone {effectiveZone}, {form.diskGb.trim()} GB {selectedDiskType}
                                    {form.model === 'FLEX_START' ? `, max ${form.maxRun.trim()}s` : ''}{trimmedName ? `, name ${trimmedName}` : ''})? This allocates a paid GCP Compute Engine VM.
                                </span>
                                <div className="flex items-center gap-2">
                                    <button type="button" disabled={isPending} onClick={() => {
                                        const res = validateForm();
                                        if (res.ok) onSubmit(res.payload);
                                        else setForm((p) => ({ ...p, error: res.error, confirmOpen: false }));
                                    }} className="rounded-lg border border-amber-500/50 bg-amber-500/20 px-2.5 py-1 text-xs font-semibold text-amber-100 disabled:opacity-50">
                                        {isPending ? 'Creating…' : 'Confirm create'}
                                    </button>
                                    <button type="button" disabled={isPending} onClick={() => setForm((p) => ({ ...p, confirmOpen: false }))}
                                        className="rounded-lg border border-[var(--border-primary)] bg-[var(--bg-primary)] px-2.5 py-1 text-xs text-[var(--text-secondary)]">Cancel</button>
                                </div>
                            </div>
                        )}
                    </div>
                </div>
            </div>
        </div>
    );
}
