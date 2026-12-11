import { useEffect, useState } from 'react';
import {
    formatGcpProvisioningModelLabel, isGcpModelAvailableForFamily, validateGcpCreateInput,
    type GcpCreateInstanceRequest, type GcpMachinePreset, type GcpProviderConfigStatus, type GcpProvisioningModel,
    type GcpMsaServerProfile, type GcpTerminationAction, type GcpWorkerRole, type GcpWorkflowPackId,
} from '../lib/api';
import {
    estimateGcpDiskCost, estimateLocalSsdHourlyUsd, formatGcpCreateConfirmSummary, formatGcpRegionOptionLabel,
    formatProvisioningTradeoff, GCP_MSA_SERVER_PROFILES, GCP_WORKFLOW_PACK_OPTIONS, GCP_WORKLOAD_RECOMMENDATIONS, groupGcpZonesByRegion,
    LOCAL_SSD_GIB_PER_DISK, maxLocalSsdsForMachine, readGcpRegionQuota, recommendBootDiskGb, resolveCandidateZones,
    resolveRecommendedModel, resolveRegionScopeSelection, sortAndFilterGcpPresets, zoneToGcpRegion,
    type GcpRegionScope, type GcpWorkloadRecommendation,
} from '../lib/api/gcpAdvisor';
import { GcpQuotaTiles } from './GcpQuotaTiles';

type CreateFormState = {
    role: GcpWorkerRole; msaServerProfile: GcpMsaServerProfile; workflowPacks: GcpWorkflowPackId[]; localSsdCount: number;
    machineOption: string; customMachine: string; model: GcpProvisioningModel; termination: GcpTerminationAction;
    regionScope: GcpRegionScope; singleRegion: string; multiRegions: string[]; zone: string;
    diskGb: string; maxRun: string; reqValid: string; name: string; error: string | null; confirmOpen: boolean;
};

const INITIAL_FORM: CreateFormState = {
    role: 'compute_worker', msaServerProfile: 'full', workflowPacks: [], localSsdCount: 0,
    machineOption: 'g4-standard-48', customMachine: '', model: 'SPOT', termination: 'DELETE',
    regionScope: 'all_us', singleRegion: '', multiRegions: [], zone: 'auto',
    diskGb: '200', maxRun: '14400', reqValid: '0', name: '', error: null, confirmOpen: false,
};
const MODELS: ReadonlyArray<GcpProvisioningModel> = ['SPOT', 'FLEX_START', 'STANDARD'];
const CUSTOM_MACHINE = '__custom__';
const FLEX_PRESETS = [{ label: '1h', s: 3600 }, { label: '4h', s: 14400 }, { label: '8h', s: 28800 }, { label: '24h', s: 86400 }, { label: '7d', s: 604800 }] as const;
const INPUT_CLS = 'rounded-lg border border-[var(--border-primary)] bg-[var(--bg-primary)] px-2 py-1 text-xs text-[var(--text-primary)] disabled:opacity-50';
const LBL_CLS = 'flex flex-col gap-1 text-[var(--text-secondary)]';
const PILL_ON = 'border-emerald-500/50 bg-emerald-500/15 text-emerald-200';
const PILL_OFF = 'border-[var(--border-primary)] bg-[var(--bg-primary)] text-[var(--text-secondary)] hover:text-[var(--text-primary)]';

const numVal = (v: unknown): number | null => (typeof v === 'number' && Number.isFinite(v) ? v : null);
const inferFamily = (mt: string, preset?: GcpMachinePreset) => preset?.family || (mt.startsWith('g2-') ? 'g2' : mt.startsWith('g4-') ? 'g4' : mt.split('-')[0] || 'g4');

function buildInitialForm(initialRole: GcpWorkerRole, quotas: GcpProviderConfigStatus['quotas'] | null): CreateFormState {
    if (initialRole === 'msa_server') {
        const spec = GCP_MSA_SERVER_PROFILES.full;
        return {
            ...INITIAL_FORM,
            role: 'msa_server',
            msaServerProfile: 'full',
            machineOption: spec.machineType,
            model: resolveRecommendedModel(quotas, 'g4', 'FLEX_START'),
            maxRun: '28800',
            localSsdCount: spec.localSsdCount,
            diskGb: String(recommendBootDiskGb('msa_server', [])),
        };
    }
    return INITIAL_FORM;
}

/** Modal dialog for role & pack selection, multi-region/zone control, Titanium NVMe Local SSDs, cost/quota checks, and confirmed VM launch. */
export function GcpCreateVmModal({ open, initialRole = 'compute_worker', config, presets, isPending, errorMessage, onSubmit, onClose }: {
    open: boolean; initialRole?: GcpWorkerRole; config: GcpProviderConfigStatus | null; presets: GcpMachinePreset[];
    isPending: boolean; errorMessage: string | null;
    onSubmit: (payload: GcpCreateInstanceRequest) => void; onClose: () => void;
}) {
    const [form, setForm] = useState<CreateFormState>(() => buildInitialForm(initialRole, config?.quotas ?? null));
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
    const resolvedMachineOption = form.machineOption === CUSTOM_MACHINE
        ? CUSTOM_MACHINE
        : presets.length === 0 || presets.some((p) => p.machine_type === form.machineOption) ? form.machineOption : presets[0].machine_type;
    const effectiveMachineType = resolvedMachineOption === CUSTOM_MACHINE ? form.customMachine.trim() : resolvedMachineOption;
    const selectedPreset = presets.find((p) => p.machine_type === effectiveMachineType);
    const selectedFamily = inferFamily(effectiveMachineType, selectedPreset);
    const selectedDiskType = selectedPreset?.disk_type ?? (selectedFamily === 'g2' ? 'pd-balanced' : 'hyperdisk-balanced');
    const maxLocalSsds = maxLocalSsdsForMachine(effectiveMachineType, selectedPreset);
    const effectiveLocalSsdCount = Math.min(form.localSsdCount, maxLocalSsds);
    const localSsdGib = effectiveLocalSsdCount * LOCAL_SSD_GIB_PER_DISK;

    const candidateZones = resolveCandidateZones(config, selectedFamily, selectedPreset);
    const regionGroups = groupGcpZonesByRegion(candidateZones);
    const { effectiveSingleRegion, effectiveMultiRegions, visibleZones, effectiveZone, payloadRegions, inspectRegion } = resolveRegionScopeSelection({
        scope: form.regionScope, singleRegion: form.singleRegion, multiRegions: form.multiRegions,
        zone: form.zone, candidateZones, regionGroups,
    });

    const selectedModelAvail = isGcpModelAvailableForFamily(quotas, selectedFamily, form.model);
    const selectedEstRate = selectedPreset ? numVal(selectedPreset.estimated_hourly_usd[form.model]) : null;
    const parsedDiskGb = Number(form.diskGb);
    const diskCost = estimateGcpDiskCost(selectedDiskType, parsedDiskGb);
    const ssdHourly = estimateLocalSsdHourlyUsd(effectiveLocalSsdCount, form.model);
    const totalHourly = selectedEstRate != null ? selectedEstRate + diskCost.hourlyUsd + ssdHourly : null;
    const regionQuota = readGcpRegionQuota(quotas, selectedFamily, form.model, inspectRegion);
    const diskOverQuota = selectedDiskType === 'hyperdisk-balanced' && regionQuota.hyperdiskGb != null && Number.isFinite(parsedDiskGb) && parsedDiskGb > regionQuota.hyperdiskGb;
    const ssdOverQuota = effectiveLocalSsdCount > 0 && regionQuota.localSsdGb != null && regionQuota.localSsdGb !== -1 && localSsdGib > regionQuota.localSsdGb;
    const activeMsaSpec = GCP_MSA_SERVER_PROFILES[form.msaServerProfile];
    const msaLowVram = form.role === 'msa_server' && selectedPreset != null && selectedPreset.gpu_vram_mb < activeMsaSpec.minVramMb;
    const msaLowSsd = form.role === 'msa_server' && effectiveLocalSsdCount < activeMsaSpec.minLocalSsds;
    const trimmedName = form.name.trim();
    const displayedPresets = sortAndFilterGcpPresets(presets, quotas, familyFilter, sortBy, form.model);
    const activeWorkload = GCP_WORKLOAD_RECOMMENDATIONS.find((w) => w.id === activeWorkloadId) ?? null;

    const applyMsaProfile = (nextProfile: GcpMsaServerProfile) => {
        const spec = GCP_MSA_SERVER_PROFILES[nextProfile];
        const preset = presets.find((p) => p.machine_type === spec.machineType);
        patchForm({
            role: 'msa_server',
            msaServerProfile: nextProfile,
            workflowPacks: [],
            machineOption: preset ? preset.machine_type : (presets.length === 0 ? spec.machineType : CUSTOM_MACHINE),
            customMachine: preset || presets.length === 0 ? '' : spec.machineType,
            model: resolveRecommendedModel(quotas, 'g4', form.role === 'msa_server' ? form.model : 'FLEX_START'),
            maxRun: '28800',
            localSsdCount: Math.min(spec.localSsdCount, maxLocalSsdsForMachine(spec.machineType, preset)),
            diskGb: String(recommendBootDiskGb('msa_server', [])),
        });
    };
    const switchRole = (nextRole: GcpWorkerRole) => {
        setActiveWorkloadId(null);
        if (nextRole === 'msa_server') {
            applyMsaProfile('full');
            return;
        }
        patchForm({ role: 'compute_worker', localSsdCount: 0, diskGb: String(recommendBootDiskGb('compute_worker', form.workflowPacks)) });
    };
    const togglePack = (packId: GcpWorkflowPackId) => {
        setActiveWorkloadId(null);
        setForm((prev) => {
            const nextPacks = prev.workflowPacks.includes(packId) ? prev.workflowPacks.filter((id) => id !== packId) : [...prev.workflowPacks, packId];
            return { ...prev, confirmOpen: false, error: null, workflowPacks: nextPacks, diskGb: String(recommendBootDiskGb('compute_worker', nextPacks)) };
        });
    };
    const selectPreset = (preset: GcpMachinePreset, preferred?: GcpProvisioningModel) => {
        const nextZones = resolveCandidateZones(config, preset.family, preset);
        patchForm({
            machineOption: preset.machine_type, customMachine: '',
            model: preferred ?? resolveRecommendedModel(quotas, preset.family, form.model),
            localSsdCount: Math.min(form.localSsdCount, maxLocalSsdsForMachine(preset.machine_type, preset)),
            zone: form.zone !== 'auto' && nextZones.includes(form.zone) ? form.zone : 'auto',
        });
    };
    const applyWorkload = (rec: GcpWorkloadRecommendation) => {
        setActiveWorkloadId(rec.id);
        const preset = presets.find((p) => p.machine_type === rec.machineType);
        const nextPacks = [...rec.workflowPacks];
        patchForm({
            role: 'compute_worker', workflowPacks: nextPacks,
            machineOption: preset ? preset.machine_type : CUSTOM_MACHINE, customMachine: preset ? '' : rec.machineType,
            model: resolveRecommendedModel(quotas, inferFamily(rec.machineType, preset), rec.preferredModel),
            localSsdCount: Math.min(form.localSsdCount, maxLocalSsdsForMachine(rec.machineType, preset)),
            regionScope: 'all_us', zone: 'auto',
            diskGb: String(nextPacks.length > 0 ? recommendBootDiskGb('compute_worker', nextPacks) : rec.diskGb),
            ...(rec.maxRunSeconds ? { maxRun: String(rec.maxRunSeconds) } : {}),
        });
    };
    const toggleMultiRegion = (region: string) => {
        setForm((prev) => {
            const current = prev.multiRegions.filter((r) => regionGroups.some((g) => g.region === r));
            const next = current.includes(region) ? current.filter((r) => r !== region) : [...current, region];
            const keepZone = prev.zone !== 'auto' && next.includes(zoneToGcpRegion(prev.zone));
            return { ...prev, confirmOpen: false, error: null, multiRegions: next, zone: keepZone ? prev.zone : 'auto', ...(keepZone ? {} : { reqValid: '0' }) };
        });
    };
    const validateForm = () => {
        if (form.regionScope === 'multi_region' && effectiveMultiRegions.length === 0) {
            return { ok: false as const, error: 'Select at least one GCP region for custom multi-region placement.' };
        }
        return validateGcpCreateInput({
            machineType: effectiveMachineType, family: selectedFamily, model: form.model, modelAvail: selectedModelAvail,
            termination: form.termination, zone: effectiveZone, regions: payloadRegions, role: form.role,
            msaServerProfile: form.role === 'msa_server' ? form.msaServerProfile : undefined,
            workflowPacks: form.role === 'compute_worker' ? form.workflowPacks : [],
            localSsdCount: effectiveLocalSsdCount, maxLocalSsds,
            diskGb: form.diskGb, maxRun: form.maxRun, reqValid: form.reqValid, name: form.name,
        });
    };
    const handleClose = () => { if (!isPending) { setForm(INITIAL_FORM); setActiveWorkloadId(null); onClose(); } };
    const confirmSummary = formatGcpCreateConfirmSummary({
        role: form.role, msaServerProfile: form.role === 'msa_server' ? form.msaServerProfile : undefined,
        machineType: effectiveMachineType, model: form.model,
        modelLabel: formatGcpProvisioningModelLabel(form.model) ?? form.model,
        estRate: selectedEstRate, termination: form.termination, zone: effectiveZone, regions: payloadRegions,
        diskGb: form.diskGb, diskType: selectedDiskType, localSsdCount: effectiveLocalSsdCount,
        workflowPacks: form.workflowPacks, maxRun: form.maxRun, name: trimmedName,
    });

    return (
        <div className="fixed inset-0 z-50 flex items-center justify-center bg-black/65 p-4 backdrop-blur-sm"
            onClick={(e) => { if (e.target === e.currentTarget) handleClose(); }}>
            <div role="dialog" aria-modal="true" aria-label="Create GCP Compute Engine VM"
                className="flex max-h-[90vh] w-full max-w-5xl flex-col overflow-hidden rounded-2xl border border-[var(--border-primary)] bg-[var(--bg-primary)] shadow-2xl">
                <div className="flex items-center justify-between gap-3 border-b border-[var(--border-primary)] bg-[var(--surface-control,var(--bg-secondary))] px-4 py-3">
                    <div className="flex flex-wrap items-center gap-x-2.5 gap-y-1">
                        <h3 className="text-sm font-semibold text-[var(--text-primary)]">Create GCP Compute Engine VM</h3>
                        {config?.project && <span className="text-xs text-[var(--text-secondary)]">Project: {config.project}</span>}
                        {config?.auth_mode && <span className="text-xs text-[var(--text-muted)]">Auth: {config.auth_mode}</span>}
                    </div>
                    <button type="button" disabled={isPending} onClick={handleClose} aria-label="Close create GCP VM dialog"
                        className="rounded-lg border border-[var(--border-primary)] bg-[var(--bg-primary)] px-2.5 py-1 text-xs text-[var(--text-secondary)] hover:text-[var(--text-primary)] disabled:opacity-50">Close</button>
                </div>

                <div className="space-y-3 overflow-y-auto p-4 text-xs">
                    {config?.configured && <GcpQuotaTiles quotas={quotas} />}

                    <div className="space-y-2 rounded-xl border border-[var(--border-primary)] bg-[var(--surface-control,var(--bg-secondary))] px-3 py-2.5">
                        <div className="flex flex-wrap items-center justify-between gap-2">
                            <span className="font-semibold text-[var(--text-primary)]">Instance role</span>
                            <div role="group" aria-label="GCP instance role" className="flex flex-wrap gap-1.5">
                                <button type="button" disabled={isPending} aria-pressed={form.role === 'compute_worker'} onClick={() => switchRole('compute_worker')}
                                    className={`rounded-lg border px-2.5 py-1 text-[11px] font-semibold transition-colors ${form.role === 'compute_worker' ? PILL_ON : PILL_OFF}`}>
                                    Compute Worker <span className="font-normal opacity-80">· Folding, Design, MD, ONT</span>
                                </button>
                                <button type="button" disabled={isPending} aria-pressed={form.role === 'msa_server'} onClick={() => switchRole('msa_server')}
                                    className={`rounded-lg border px-2.5 py-1 text-[11px] font-semibold transition-colors ${form.role === 'msa_server' ? 'border-violet-500/50 bg-violet-500/15 text-violet-200' : PILL_OFF}`}>
                                    MSA Server <span className="font-normal opacity-80">· ColabFold / MMseqs2 GPU</span>
                                </button>
                            </div>
                        </div>

                        {form.role === 'compute_worker' ? (
                            <div className="space-y-2 border-t border-[var(--border-primary)]/70 pt-2">
                                <div className="space-y-1.5">
                                    <div className="flex flex-wrap items-center justify-between gap-1">
                                        <span className="font-medium text-[var(--text-primary)]">Workflow packs to provision</span>
                                        <span className="text-[11px] text-[var(--text-muted)]">Recommended boot disk: {recommendBootDiskGb('compute_worker', form.workflowPacks)} GB (editable below)</span>
                                    </div>
                                    <div role="group" aria-label="Workflow packs to provision" className="grid gap-1.5 sm:grid-cols-2 lg:grid-cols-3">
                                        {GCP_WORKFLOW_PACK_OPTIONS.map((pack) => {
                                            const checked = form.workflowPacks.includes(pack.id);
                                            return (
                                                <label key={pack.id} className={`flex cursor-pointer items-start gap-2 rounded-lg border px-2 py-1.5 text-[11px] transition-colors ${checked ? PILL_ON : PILL_OFF}`}>
                                                    <input type="checkbox" checked={checked} disabled={isPending} onChange={() => togglePack(pack.id)} className="mt-0.5 accent-emerald-500" />
                                                    <span className="min-w-0 flex-1">
                                                        <span className="font-semibold">{pack.label}</span> <span className="tabular-nums opacity-75">(+{pack.estDiskGb} GB)</span>
                                                        <span className="block text-[10px] opacity-80">{pack.summary}</span>
                                                    </span>
                                                </label>
                                            );
                                        })}
                                    </div>
                                </div>
                                <div aria-label="GCP workload advisor" className="space-y-1 border-t border-[var(--border-primary)]/70 pt-2">
                                    <div className="flex flex-wrap items-center justify-between gap-2">
                                        <span className="font-medium text-[var(--text-primary)]">Workload advisor — quick presets:</span>
                                        <div className="flex flex-wrap gap-1.5">
                                            {GCP_WORKLOAD_RECOMMENDATIONS.map((rec) => (
                                                <button key={rec.id} type="button" disabled={isPending} onClick={() => applyWorkload(rec)}
                                                    className={`rounded-lg border px-2 py-1 text-[11px] font-medium transition-colors ${activeWorkloadId === rec.id ? PILL_ON : PILL_OFF}`}>{rec.label}</button>
                                            ))}
                                        </div>
                                    </div>
                                    {activeWorkload && <p className="text-[11px] text-emerald-200/90">Recommended: <span className="font-mono font-semibold">{activeWorkload.machineType}</span> ({formatGcpProvisioningModelLabel(form.model)}, {form.diskGb} GB disk) — {activeWorkload.why}</p>}
                                </div>
                            </div>
                        ) : (
                            <div aria-label="MSA Server guidance" className="space-y-2 border-t border-[var(--border-primary)]/70 pt-2 text-[11px] text-[var(--text-secondary)]">
                                <div className="flex flex-wrap items-center justify-between gap-2">
                                    <span className="font-medium text-[var(--text-primary)]">MSA search profile</span>
                                    <div role="group" aria-label="MSA server search profile" className="flex flex-wrap gap-1.5">
                                        {(['full', 'fast'] as const).map((profileId) => {
                                            const spec = GCP_MSA_SERVER_PROFILES[profileId];
                                            const active = form.msaServerProfile === profileId;
                                            return (
                                                <button
                                                    key={profileId}
                                                    type="button"
                                                    disabled={isPending}
                                                    aria-pressed={active}
                                                    onClick={() => applyMsaProfile(profileId)}
                                                    className={`rounded-lg border px-2.5 py-1 text-[11px] font-semibold transition-colors ${active ? 'border-violet-500/50 bg-violet-500/15 text-violet-200' : PILL_OFF}`}
                                                >
                                                    {spec.label} <span className="font-normal opacity-80">· {profileId === 'full' ? '96 GB + EnvDB' : '48 GB half-card, no EnvDB'}</span>
                                                </button>
                                            );
                                        })}
                                    </div>
                                </div>
                                <p>
                                    Configured for <span className="font-mono text-[var(--text-primary)]">mmseqs gpuserver</span> ({activeMsaSpec.shortLabel}): {activeMsaSpec.summary}.
                                </p>
                                {msaLowVram && (
                                    <p className="text-amber-200">
                                        Warning: Selected GPU has {Math.round((selectedPreset?.gpu_vram_mb ?? 0) / 1024)} GB VRAM; {form.msaServerProfile === 'full' ? 'Full MSA (UniRef30 + EnvDB) uses ~44.2 GB VRAM and needs g4-standard-48 (96 GB) for safe workspace headroom.' : 'Fast MSA (UniRef30 only) needs at least 16 GB+ VRAM (g4-standard-24 recommended).'}
                                    </p>
                                )}
                                {msaLowSsd && (
                                    <p className="text-amber-200">
                                        Warning: {localSsdGib} GiB Local NVMe scratch selected ({form.msaServerProfile === 'full' ? '< 750 GiB; Full MSA unpacked DBs exceed 500 GB — select 2–4 × 375 GiB Local SSDs.' : '< 375 GiB; Fast MSA unpacked UniRef30 needs at least 1–2 × 375 GiB Local SSDs.'})
                                    </p>
                                )}
                                <p className="text-[var(--text-muted)]">Note: Neurosnap remains the active BMS MSA provider until you register this self-hosted MSA server endpoint.</p>
                            </div>
                        )}
                    </div>

                    {config?.configured && presets.length > 0 && (
                        <div className="space-y-2">
                            <div className="flex flex-wrap items-center justify-between gap-2">
                                <div className="flex flex-wrap items-center gap-1" role="group" aria-label="Filter GCP presets">
                                    {([['all', 'All shapes'], ['g4', 'G4 Blackwell'], ['g2', 'G2 L4'], ['quota_ready', 'Quota ready']] as const).map(([key, label]) => (
                                        <button key={key} type="button" onClick={() => setFamilyFilter(key)}
                                            className={`rounded-lg border px-2 py-0.5 text-[11px] ${familyFilter === key ? PILL_ON : 'border-[var(--border-primary)] bg-[var(--bg-primary)] text-[var(--text-muted)]'}`}>{label}</button>
                                    ))}
                                </div>
                                <label className="flex items-center gap-1.5 text-[11px] text-[var(--text-muted)]"><span>Sort</span>
                                    <select aria-label="Sort GCP presets" value={sortBy} onChange={(e) => setSortBy(e.target.value as 'recommended' | 'cheapest' | 'vram')} className={INPUT_CLS}>
                                        <option value="recommended">Recommended</option><option value="cheapest">Lowest $/hr</option><option value="vram">Most VRAM</option>
                                    </select>
                                </label>
                            </div>
                            <div aria-label="GCP machine presets" className="grid gap-2 md:grid-cols-2 lg:grid-cols-3">
                                {displayedPresets.map((preset) => {
                                    const isSelected = effectiveMachineType === preset.machine_type;
                                    const isRecommended = activeWorkload?.machineType === preset.machine_type;
                                    const presetMaxSsd = maxLocalSsdsForMachine(preset.machine_type, preset);
                                    return (
                                        <div key={preset.machine_type} className={`flex flex-col justify-between gap-1 rounded-2xl border p-2.5 text-xs ${isSelected ? 'border-emerald-500/50 bg-emerald-500/5' : 'border-[var(--border-primary)] bg-[var(--surface-control,var(--bg-secondary))]'}`}>
                                            <div className="flex flex-wrap items-center justify-between gap-1">
                                                <span className="font-semibold text-[var(--text-primary)]">{preset.label}</span>
                                                <div className="flex items-center gap-1">
                                                    {isRecommended && <span className="rounded-full border border-sky-500/40 bg-sky-500/15 px-1.5 py-0.5 text-[10px] font-semibold text-sky-200">Best match</span>}
                                                    {preset.machine_type === 'g4-standard-48' && <span className="rounded-full border border-emerald-500/40 bg-emerald-500/15 px-1.5 py-0.5 text-[10px] font-semibold text-emerald-200">Default</span>}
                                                </div>
                                            </div>
                                            <div className="font-mono text-[11px] text-[var(--text-muted)]">{preset.machine_type} · {preset.disk_type}{presetMaxSsd > 0 ? ` · up to ${presetMaxSsd} NVMe` : ''}</div>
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
                                    const nextMax = next === CUSTOM_MACHINE ? form.localSsdCount : maxLocalSsdsForMachine(next, np);
                                    const nextZones = np ? resolveCandidateZones(config, np.family, np) : candidateZones;
                                    patchForm({ machineOption: next, localSsdCount: Math.min(form.localSsdCount, nextMax), zone: form.zone !== 'auto' && nextZones.includes(form.zone) ? form.zone : 'auto' });
                                }}>
                                    {presets.length > 0 ? presets.map((p) => <option key={p.machine_type} value={p.machine_type}>{p.label} ({p.machine_type})</option>)
                                        : <option value="g4-standard-48">G4 · 1× RTX PRO 6000 (g4-standard-48)</option>}
                                    <option value={CUSTOM_MACHINE}>Custom machine type…</option>
                                </select>
                            </label>
                            {form.machineOption === CUSTOM_MACHINE && (
                                <label className={LBL_CLS}>Custom machine type
                                    <input type="text" aria-label="Custom GCP machine type" value={form.customMachine} maxLength={63} disabled={isPending} placeholder="e.g. g4-standard-96" className={INPUT_CLS} onChange={(e) => patchForm({ customMachine: e.target.value })} />
                                </label>
                            )}
                            <label className={LBL_CLS}>Provisioning model
                                <select aria-label="GCP provisioning model" value={form.model} disabled={isPending} className={INPUT_CLS} onChange={(e) => patchForm({ model: e.target.value as GcpProvisioningModel })}>
                                    {MODELS.map((m) => {
                                        const noQuota = isGcpModelAvailableForFamily(quotas, selectedFamily, m) === false;
                                        const r = selectedPreset ? numVal(selectedPreset.estimated_hourly_usd[m]) : null;
                                        return <option key={m} value={m} disabled={noQuota}>{formatGcpProvisioningModelLabel(m)}{r != null ? ` · est. $${r.toFixed(3)}/hr` : ''}{noQuota ? ' (0 quota)' : ''}</option>;
                                    })}
                                </select>
                            </label>
                            <label className={LBL_CLS}>Termination action
                                <select aria-label="GCP termination action" value={form.termination} disabled={isPending} className={INPUT_CLS} onChange={(e) => patchForm({ termination: e.target.value as GcpTerminationAction })}>
                                    <option value="DELETE">DELETE (destroy VM &amp; disk)</option><option value="STOP">STOP (keep boot disk)</option>
                                </select>
                            </label>
                            <label className={LBL_CLS}>Region scope
                                <select aria-label="GCP region scope" value={form.regionScope} disabled={isPending} className={INPUT_CLS} onChange={(e) => {
                                    const nextScope = e.target.value as GcpRegionScope;
                                    patchForm({ regionScope: nextScope, singleRegion: nextScope === 'single_region' ? (effectiveSingleRegion || regionGroups[0]?.region || '') : form.singleRegion, zone: 'auto', reqValid: '0' });
                                }}>
                                    <option value="all_us">All verified US regions (auto fail-fast)</option>
                                    <option value="primary_us">Primary US regions (Iowa · Dallas · Columbus)</option>
                                    <option value="single_region">Single region (auto zone fallback in region)</option>
                                    <option value="multi_region">Custom multi-region selection</option>
                                </select>
                            </label>
                            {form.regionScope === 'single_region' && (
                                <label className={LBL_CLS}>Region
                                    <select aria-label="GCP region" value={effectiveSingleRegion} disabled={isPending} className={INPUT_CLS} onChange={(e) => patchForm({ singleRegion: e.target.value, zone: 'auto', reqValid: '0' })}>
                                        {regionGroups.map((g) => <option key={g.region} value={g.region}>{formatGcpRegionOptionLabel(g.region, g.label, quotas, selectedFamily, form.model)}</option>)}
                                    </select>
                                </label>
                            )}
                            <label className={LBL_CLS}>Zone
                                <select aria-label="GCP zone" value={effectiveZone} disabled={isPending} className={INPUT_CLS} onChange={(e) => patchForm({ zone: e.target.value, ...(e.target.value === 'auto' ? { reqValid: '0' } : {}) })}>
                                    <option value="auto">Auto (fail-fast in selected region(s))</option>
                                    {visibleZones.map((z) => <option key={z} value={z}>{z}</option>)}
                                </select>
                            </label>
                            <label className={LBL_CLS}>Boot disk size (GB, 50–450)
                                <input type="number" aria-label="GCP boot disk size (GB)" min={50} max={450} step={1} value={form.diskGb} disabled={isPending} className={INPUT_CLS} onChange={(e) => patchForm({ diskGb: e.target.value })} />
                                <span className="text-[11px] text-[var(--text-muted)]">{selectedDiskType === 'hyperdisk-balanced' ? 'Hyperdisk Balanced (free 3,000 IOPS / 140 MiB/s)' : `${selectedDiskType} persistent boot disk`}</span>
                            </label>
                            <label className={LBL_CLS}>Local NVMe SSDs (Titanium scratch)
                                <select aria-label="GCP Local NVMe SSDs" value={String(effectiveLocalSsdCount)} disabled={isPending || maxLocalSsds === 0} className={INPUT_CLS} onChange={(e) => patchForm({ localSsdCount: Number(e.target.value) })}>
                                    {Array.from({ length: maxLocalSsds + 1 }, (_, n) => (
                                        <option key={n} value={String(n)}>{n === 0 ? '0 (none)' : `${n} × ${LOCAL_SSD_GIB_PER_DISK} GiB = ${(n * LOCAL_SSD_GIB_PER_DISK).toLocaleString()} GiB NVMe scratch`}</option>
                                    ))}
                                </select>
                                <span className="text-[11px] text-[var(--text-muted)]">{maxLocalSsds === 0 ? `Not supported on ${effectiveMachineType || 'this machine'}.` : 'Optional ephemeral NVMe scratch; STOP discards Local SSD contents.'}</span>
                            </label>
                            <label className={LBL_CLS}>VM name (optional)
                                <input type="text" aria-label="GCP VM name" value={form.name} maxLength={63} disabled={isPending} placeholder="Auto-generated if blank" className={INPUT_CLS} onChange={(e) => patchForm({ name: e.target.value })} />
                            </label>
                        </div>

                        {form.regionScope === 'multi_region' && (
                            <div className="space-y-1.5 rounded-xl border border-[var(--border-primary)] bg-[var(--bg-primary)]/50 p-2.5">
                                <div className="flex flex-wrap items-center justify-between gap-2 text-[11px]">
                                    <span className="font-medium text-[var(--text-primary)]">Select verified US regions to try (fail-fast order):</span>
                                    <span className="text-[var(--text-muted)]">{effectiveMultiRegions.length} selected</span>
                                </div>
                                <div role="group" aria-label="Custom GCP regions" className="flex flex-wrap gap-1.5">
                                    {regionGroups.map((g) => {
                                        const active = effectiveMultiRegions.includes(g.region);
                                        const rq = readGcpRegionQuota(quotas, selectedFamily, form.model, g.region);
                                        return (
                                            <button key={g.region} type="button" disabled={isPending} aria-pressed={active} onClick={() => toggleMultiRegion(g.region)}
                                                className={`rounded-lg border px-2 py-1 text-[11px] tabular-nums transition-colors ${active ? PILL_ON : PILL_OFF}`}>
                                                {g.label}{rq.gpuLimit != null ? ` · GPU ${rq.gpuLimit}` : ''}
                                            </button>
                                        );
                                    })}
                                </div>
                            </div>
                        )}

                        {form.model === 'FLEX_START' && (
                            <div className="grid gap-3 rounded-xl border border-[var(--border-primary)] bg-[var(--bg-primary)]/50 p-2.5 sm:grid-cols-2">
                                <div className="space-y-1.5">
                                    <label className={LBL_CLS}>Max run duration (seconds, 600–604800)
                                        <input type="number" aria-label="Flex-start max run duration (seconds)" min={600} max={604800} step={60} value={form.maxRun} disabled={isPending} className={INPUT_CLS} onChange={(e) => patchForm({ maxRun: e.target.value })} />
                                    </label>
                                    <div className="flex flex-wrap gap-1">
                                        {FLEX_PRESETS.map((p) => (
                                            <button key={p.label} type="button" disabled={isPending} onClick={() => patchForm({ maxRun: String(p.s) })}
                                                className={`rounded border px-2 py-0.5 text-[11px] ${form.maxRun === String(p.s) ? PILL_ON : 'border-[var(--border-primary)] bg-[var(--bg-primary)] text-[var(--text-muted)]'}`}>{p.label}</button>
                                        ))}
                                    </div>
                                </div>
                                <label className={LBL_CLS}>Request valid for (seconds, 0 or 90–7200)
                                    <input type="number" aria-label="Flex-start request valid for (seconds)" min={0} max={7200} step={1} value={effectiveZone === 'auto' ? '0' : form.reqValid} disabled={effectiveZone === 'auto' || isPending} className={INPUT_CLS} onChange={(e) => patchForm({ reqValid: e.target.value })} />
                                    <span className="text-[11px] text-[var(--text-muted)]">{effectiveZone === 'auto' ? '0s enforced for auto multi-zone fail-fast sweep.' : 'Use 0 for immediate fail-fast or 90–7200s to queue in this single zone.'}</span>
                                </label>
                            </div>
                        )}

                        <div aria-label="GCP cost and quota estimate" className="grid gap-2 rounded-xl border border-[var(--border-primary)] bg-[var(--bg-primary)]/60 p-2.5 text-[11px] sm:grid-cols-3">
                            <div>
                                <div className="font-semibold text-[var(--text-primary)]">Estimated cost</div>
                                <div className="tabular-nums text-[var(--text-secondary)]">{totalHourly != null ? `~$${totalHourly.toFixed(3)}/hr · ~$${(totalHourly * 4).toFixed(2)} / 4h` : 'Custom rate (see GCP pricing)'}</div>
                                <div className="text-[var(--text-muted)]">Disk: ~${diskCost.hourlyUsd.toFixed(3)}/hr (~${diskCost.monthlyUsd.toFixed(0)}/mo{form.termination === 'DELETE' ? ', $0 idle' : ' if stopped'}){effectiveLocalSsdCount > 0 ? ` · NVMe est. ~$${ssdHourly.toFixed(3)}/hr` : ''}</div>
                            </div>
                            <div>
                                <div className="font-semibold text-[var(--text-primary)]">Quota headroom ({inspectRegion})</div>
                                <div className={`tabular-nums ${selectedModelAvail === false ? 'text-amber-200' : 'text-[var(--text-secondary)]'}`}>GPU ({formatGcpProvisioningModelLabel(form.model)}): {regionQuota.gpuLimit != null ? `${regionQuota.gpuLimit} regional` : 'n/a'}{regionQuota.globalGpuLimit != null ? ` · ${regionQuota.globalGpuLimit} global` : ''}</div>
                                <div className={`tabular-nums ${diskOverQuota || ssdOverQuota ? 'text-amber-200' : 'text-[var(--text-muted)]'}`}>
                                    {selectedDiskType === 'hyperdisk-balanced' && regionQuota.hyperdiskGb != null ? `Hyperdisk: ${form.diskGb || '0'} / ${regionQuota.hyperdiskGb} GB` : `Boot disk: ${form.diskGb || '0'} GB ${selectedDiskType}`}
                                    {(effectiveLocalSsdCount > 0 || regionQuota.localSsdGb != null) ? ` · Local SSD: ${localSsdGib} GiB / ${regionQuota.localSsdLabel}` : ''}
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
                            {ssdOverQuota && <p className="text-amber-200">Requested {localSsdGib} GiB Local SSD exceeds {inspectRegion} quota ({regionQuota.localSsdLabel}).</p>}
                            <p>{form.termination === 'DELETE' ? 'On preemption or max-run termination, DELETE destroys the VM and boot disk so no idle disk charges accrue.' : 'STOP retains the boot disk after preemption or manual stop; persistent disk storage billing continues until the VM is deleted (Local NVMe scratch is discarded on STOP).'}</p>
                        </div>

                        {(form.error || errorMessage) && <div role="alert" className="rounded-xl border border-red-500/30 bg-red-500/10 p-2 text-xs text-red-200">{form.error ?? `Create GCP VM failed: ${errorMessage}`}</div>}

                        {!form.confirmOpen ? (
                            <div className="flex flex-wrap items-center gap-2">
                                <button type="button" disabled={isPending || selectedModelAvail === false} onClick={() => {
                                    const res = validateForm();
                                    setForm((prev) => res.ok ? { ...prev, error: null, confirmOpen: true } : { ...prev, error: res.error, confirmOpen: false });
                                }} className="rounded-lg border border-emerald-500/40 bg-emerald-500/10 px-3 py-1.5 text-xs font-semibold text-emerald-200 disabled:opacity-50">Review &amp; create VM</button>
                                <button type="button" disabled={isPending} onClick={handleClose} className="rounded-lg border border-[var(--border-primary)] bg-[var(--bg-primary)] px-2.5 py-1.5 text-xs text-[var(--text-secondary)]">Cancel</button>
                            </div>
                        ) : (
                            <div role="region" aria-label="Confirm GCP VM creation" className="flex flex-wrap items-center justify-between gap-2 rounded-xl border border-amber-500/30 bg-amber-500/10 p-2.5 text-xs text-amber-100">
                                <span>{confirmSummary}</span>
                                <div className="flex items-center gap-2">
                                    <button type="button" disabled={isPending} onClick={() => {
                                        const res = validateForm();
                                        if (res.ok) onSubmit(res.payload);
                                        else setForm((p) => ({ ...p, error: res.error, confirmOpen: false }));
                                    }} className="rounded-lg border border-amber-500/50 bg-amber-500/20 px-2.5 py-1 text-xs font-semibold text-amber-100 disabled:opacity-50">{isPending ? 'Creating…' : 'Confirm create'}</button>
                                    <button type="button" disabled={isPending} onClick={() => setForm((p) => ({ ...p, confirmOpen: false }))} className="rounded-lg border border-[var(--border-primary)] bg-[var(--bg-primary)] px-2.5 py-1 text-xs text-[var(--text-secondary)]">Cancel</button>
                                </div>
                            </div>
                        )}
                    </div>
                </div>
            </div>
        </div>
    );
}
