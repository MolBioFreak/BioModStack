import type {
    GcpMachinePreset,
    GcpProviderConfigStatus,
    GcpProvisioningModel,
    GcpQuotaSummary,
    GcpMsaServerProfile,
    GcpWorkerRole,
    GcpWorkflowPackId,
} from './typesRemoteTargets';
import { isGcpModelAvailableForFamily } from './remoteTargets';

export interface GcpWorkflowPackOption {
    id: GcpWorkflowPackId;
    label: string;
    summary: string;
    estDiskGb: number;
}

export const GCP_WORKFLOW_PACK_OPTIONS: ReadonlyArray<GcpWorkflowPackOption> = [
    { id: 'structure_prediction', label: 'Structure Prediction', summary: 'Boltz, AlphaFold, Protenix', estDiskGb: 120 },
    { id: 'de_novo_design', label: 'De Novo Design', summary: 'RFdiffusion, ProteinMPNN, BoltzGen', estDiskGb: 100 },
    { id: 'antibody_denovo', label: 'Antibody De Novo', summary: 'Antibody design & CDR loops', estDiskGb: 80 },
    { id: 'molecular_dynamics', label: 'Molecular Dynamics', summary: 'OpenMM, AMBER, force fields', estDiskGb: 60 },
    { id: 'conformational_mapping', label: 'Conformational Mapping', summary: 'BioEmu2, ConforNETs', estDiskGb: 80 },
    { id: 'nanopore', label: 'Nanopore', summary: 'Dorado / ONT analysis', estDiskGb: 70 },
];

export function formatGcpWorkflowPackLabel(packId: string): string {
    const found = GCP_WORKFLOW_PACK_OPTIONS.find((p) => p.id === packId);
    if (found) return found.label;
    return packId.split('_').filter(Boolean).map((w) => w[0].toUpperCase() + w.slice(1)).join(' ');
}

export interface GcpWorkloadRecommendation {
    id: 'structure' | 'design' | 'md' | 'budget';
    label: string;
    machineType: string;
    preferredModel: GcpProvisioningModel;
    diskGb: number;
    workflowPacks: ReadonlyArray<GcpWorkflowPackId>;
    maxRunSeconds?: number;
    why: string;
}

export const GCP_WORKLOAD_RECOMMENDATIONS: ReadonlyArray<GcpWorkloadRecommendation> = [
    {
        id: 'structure',
        label: 'Structure Prediction',
        machineType: 'g4-standard-48',
        preferredModel: 'SPOT',
        diskGb: 210,
        workflowPacks: ['structure_prediction'],
        why: '96 GB GDDR7 fits large Boltz / AlphaFold / Protenix multimers without OOM, with 50 Gbps ingress for fast HF runtime pulls.',
    },
    {
        id: 'design',
        label: 'De Novo / Antibody Design',
        machineType: 'g4-standard-48',
        preferredModel: 'SPOT',
        diskGb: 270,
        workflowPacks: ['de_novo_design', 'antibody_denovo'],
        why: '96 GB VRAM supports full diffusion + inverse folding + refolding pipelines or multiple GPU-partitioned jobs concurrently.',
    },
    {
        id: 'md',
        label: 'MD / Long Trajectories',
        machineType: 'g4-standard-48',
        preferredModel: 'FLEX_START',
        diskGb: 200,
        workflowPacks: ['molecular_dynamics'],
        maxRunSeconds: 28800,
        why: 'Flex-start on G4 gives 50% off On-Demand with an uninterrupted run window (no Spot preemption mid-trajectory).',
    },
    {
        id: 'budget',
        label: 'Budget / Light Inference',
        machineType: 'g2-standard-8',
        preferredModel: 'SPOT',
        diskGb: 120,
        workflowPacks: [],
        why: 'Lowest hourly cost on 24 GB NVIDIA L4 with both Spot and Standard quota available and zero fractional vGPU caveats.',
    },
];

export interface GcpMsaServerProfileSpec {
    id: GcpMsaServerProfile;
    label: string;
    shortLabel: string;
    summary: string;
    machineType: string;
    localSsdCount: number;
    useEnv: boolean;
    minVramMb: number;
    minLocalSsds: number;
}

export const GCP_MSA_SERVER_PROFILES: Record<GcpMsaServerProfile, GcpMsaServerProfileSpec> = {
    full: {
        id: 'full',
        label: 'Full MSA (default)',
        shortLabel: 'Full MSA (+EnvDB)',
        summary: 'Full card g4-standard-48 (96 GB VRAM), 4 × 375 GiB NVMe, UniRef30 + ColabFold EnvDB (~44.2 GB VRAM)',
        machineType: 'g4-standard-48',
        localSsdCount: 4,
        useEnv: true,
        minVramMb: 65536,
        minLocalSsds: 2,
    },
    fast: {
        id: 'fast',
        label: 'Fast MSA (no EnvDB)',
        shortLabel: 'Fast MSA (no EnvDB)',
        summary: 'Half card g4-standard-24 (48 GB VRAM), 2 × 375 GiB NVMe, UniRef30 only, no EnvDB (~8.2 GB VRAM)',
        machineType: 'g4-standard-24',
        localSsdCount: 2,
        useEnv: false,
        minVramMb: 16384,
        minLocalSsds: 1,
    },
};

export function formatGcpMsaProfileLabel(profile: GcpMsaServerProfile | null | undefined): string | null {
    if (profile === 'full') return GCP_MSA_SERVER_PROFILES.full.shortLabel;
    if (profile === 'fast') return GCP_MSA_SERVER_PROFILES.fast.shortLabel;
    return null;
}

export const GCP_PRIMARY_US_REGIONS: ReadonlyArray<string> = ['us-central1', 'us-south1', 'us-east5'];
export const LOCAL_SSD_GIB_PER_DISK = 375;
export type GcpRegionScope = 'all_us' | 'primary_us' | 'single_region' | 'multi_region';

const LOCAL_SSD_SPOT_USD_PER_DISK_HOUR = 0.041;
const LOCAL_SSD_STANDARD_USD_PER_DISK_HOUR = 0.11;

const MAX_LOCAL_SSDS_BY_MACHINE: Record<string, number> = {
    'g4-standard-6': 0,
    'g4-standard-12': 1,
    'g4-standard-24': 2,
    'g4-standard-48': 4,
    'g4-standard-96': 8,
    'g4-standard-192': 8,
    'g4-standard-384': 8,
    'g2-standard-4': 1,
    'g2-standard-8': 1,
    'g2-standard-12': 1,
    'g2-standard-16': 1,
    'g2-standard-24': 2,
    'g2-standard-32': 2,
    'g2-standard-48': 4,
    'g2-standard-96': 8,
};

const REGION_LOCATION_LABELS: Record<string, string> = {
    'us-central1': 'Iowa',
    'us-south1': 'Dallas',
    'us-east5': 'Columbus',
    'us-east1': 'South Carolina',
    'us-east4': 'Virginia',
    'us-west1': 'Oregon',
    'us-west2': 'Los Angeles',
    'us-west3': 'Salt Lake City',
    'us-west4': 'Las Vegas',
};

const HYPERDISK_BALANCED_USD_PER_GIB_MONTH = 0.08;
const PD_BALANCED_USD_PER_GIB_MONTH = 0.10;
const HOURS_PER_MONTH = 730;

export function recommendBootDiskGb(role: GcpWorkerRole, workflowPacks: ReadonlyArray<GcpWorkflowPackId>): number {
    if (role === 'msa_server') return 200;
    const packSum = workflowPacks.reduce((acc, id) => {
        const opt = GCP_WORKFLOW_PACK_OPTIONS.find((p) => p.id === id);
        return acc + (opt?.estDiskGb ?? 0);
    }, 0);
    return Math.min(450, Math.max(200, 90 + packSum));
}

export function estimateLocalSsdHourlyUsd(count: number, model: GcpProvisioningModel): number {
    if (!Number.isFinite(count) || count <= 0) return 0;
    const perDisk = model === 'SPOT' ? LOCAL_SSD_SPOT_USD_PER_DISK_HOUR : LOCAL_SSD_STANDARD_USD_PER_DISK_HOUR;
    return count * perDisk;
}

export function maxLocalSsdsForMachine(
    machineType: string,
    preset?: Pick<GcpMachinePreset, 'max_local_ssds'> | null,
): number {
    if (typeof preset?.max_local_ssds === 'number' && Number.isInteger(preset.max_local_ssds) && preset.max_local_ssds >= 0) {
        return preset.max_local_ssds;
    }
    const normalized = machineType.trim().toLowerCase();
    return normalized in MAX_LOCAL_SSDS_BY_MACHINE ? MAX_LOCAL_SSDS_BY_MACHINE[normalized] : 0;
}

export function zoneToGcpRegion(zone: string): string {
    const idx = zone.lastIndexOf('-');
    return idx > 0 ? zone.slice(0, idx) : zone;
}

export function formatGcpRegionLabel(region: string): string {
    const place = REGION_LOCATION_LABELS[region];
    return place ? `${region} (${place})` : region;
}

export function groupGcpZonesByRegion(zones: ReadonlyArray<string>): Array<{ region: string; label: string; zones: string[] }> {
    const byRegion = new Map<string, string[]>();
    for (const z of zones) {
        const clean = z.trim();
        if (!clean) continue;
        const region = zoneToGcpRegion(clean);
        const list = byRegion.get(region) ?? [];
        if (!list.includes(clean)) list.push(clean);
        byRegion.set(region, list);
    }
    return [...byRegion.entries()].map(([region, regionZones]) => ({
        region,
        label: formatGcpRegionLabel(region),
        zones: regionZones,
    }));
}

export function resolveCandidateZones(
    config: GcpProviderConfigStatus | null,
    family: string,
    preset?: GcpMachinePreset | null,
): string[] {
    const addUnique = (acc: string[], src?: ReadonlyArray<unknown> | null) => {
        if (!Array.isArray(src)) return;
        for (const item of src) {
            if (typeof item !== 'string') continue;
            const clean = item.trim();
            if (clean && !acc.includes(clean)) acc.push(clean);
        }
    };
    const zones: string[] = [];
    if (preset?.fractional && preset.candidate_zones.length > 0) {
        addUnique(zones, preset.candidate_zones);
        return zones;
    }
    addUnique(zones, preset?.candidate_zones);
    addUnique(zones, family === 'g2' ? config?.all_us_g2_zones : config?.all_us_g4_zones);
    if (zones.length === 0) {
        addUnique(zones, family === 'g2' ? config?.default_g2_zones : config?.default_zones);
    }
    return zones;
}

export function resolveRegionScopeSelection(input: {
    scope: GcpRegionScope;
    singleRegion: string;
    multiRegions: ReadonlyArray<string>;
    zone: string;
    candidateZones: ReadonlyArray<string>;
    regionGroups: ReadonlyArray<{ region: string; label: string; zones: string[] }>;
}): {
    effectiveSingleRegion: string;
    effectiveMultiRegions: string[];
    visibleZones: string[];
    effectiveZone: string;
    payloadRegions: string[];
    inspectRegion: string;
} {
    const availableRegions = input.regionGroups.map((g) => g.region);
    const primaryRegions = GCP_PRIMARY_US_REGIONS.filter((r) => availableRegions.includes(r));
    const effectiveSingleRegion = availableRegions.includes(input.singleRegion) ? input.singleRegion : (availableRegions[0] ?? '');
    const effectiveMultiRegions = input.multiRegions.filter((r) => availableRegions.includes(r));

    let activeRegions: string[];
    let payloadRegions: string[];
    if (input.scope === 'primary_us') {
        activeRegions = primaryRegions.length > 0 ? primaryRegions : availableRegions;
        payloadRegions = activeRegions;
    } else if (input.scope === 'single_region') {
        activeRegions = effectiveSingleRegion ? [effectiveSingleRegion] : [];
        payloadRegions = activeRegions;
    } else if (input.scope === 'multi_region') {
        activeRegions = effectiveMultiRegions;
        payloadRegions = effectiveMultiRegions;
    } else {
        activeRegions = availableRegions;
        payloadRegions = [];
    }

    const visibleZones = input.scope === 'all_us'
        ? [...input.candidateZones]
        : input.candidateZones.filter((z) => activeRegions.includes(zoneToGcpRegion(z)));
    const effectiveZone = input.zone !== 'auto' && visibleZones.includes(input.zone) ? input.zone : 'auto';
    const inspectRegion = effectiveZone !== 'auto'
        ? zoneToGcpRegion(effectiveZone)
        : (activeRegions[0] ?? availableRegions[0] ?? 'us-central1');
    return { effectiveSingleRegion, effectiveMultiRegions, visibleZones, effectiveZone, payloadRegions, inspectRegion };
}

export function formatLocalSsdQuotaGb(gb: number | null): string {
    if (gb == null) return 'n/a';
    return gb === -1 ? 'Unlimited' : `${gb.toLocaleString()} GB`;
}

export function readGcpRegionQuota(
    quotas: GcpQuotaSummary | null,
    family: string,
    model: GcpProvisioningModel,
    region: string,
): { gpuLimit: number | null; hyperdiskGb: number | null; globalGpuLimit: number | null; localSsdGb: number | null; localSsdLabel: string } {
    if (!quotas || !quotas.quotas_available) {
        return { gpuLimit: null, hyperdiskGb: null, globalGpuLimit: null, localSsdGb: null, localSsdLabel: 'n/a' };
    }
    const isPreempt = model === 'SPOT' || model === 'FLEX_START';
    const map = family === 'g2'
        ? (isPreempt ? quotas.l4_preemptible : quotas.l4_standard)
        : (isPreempt ? quotas.rtx_pro_6000_preemptible : quotas.rtx_pro_6000_standard);
    const ssdMap = family === 'g2' ? quotas.local_ssd_g2_gb : quotas.local_ssd_g4_gb;
    const gpuLimit = typeof map?.[region] === 'number' ? map[region] : null;
    const hyperdiskGb = typeof quotas.hyperdisk_balanced_gb?.[region] === 'number' ? quotas.hyperdisk_balanced_gb[region] : null;
    const globalGpuLimit = typeof quotas.gpus_all_regions === 'number' ? quotas.gpus_all_regions : null;
    const localSsdGb = typeof ssdMap?.[region] === 'number' ? ssdMap[region] : null;
    return { gpuLimit, hyperdiskGb, globalGpuLimit, localSsdGb, localSsdLabel: formatLocalSsdQuotaGb(localSsdGb) };
}

export function estimateGcpDiskCost(diskType: string, diskGb: number): { hourlyUsd: number; monthlyUsd: number } {
    const safeGb = Number.isFinite(diskGb) && diskGb > 0 ? diskGb : 0;
    const perGibMonth = diskType === 'hyperdisk-balanced' ? HYPERDISK_BALANCED_USD_PER_GIB_MONTH : PD_BALANCED_USD_PER_GIB_MONTH;
    const monthlyUsd = safeGb * perGibMonth;
    return { hourlyUsd: monthlyUsd / HOURS_PER_MONTH, monthlyUsd };
}

export function resolveRecommendedModel(
    quotas: GcpQuotaSummary | null,
    family: string,
    preferred: GcpProvisioningModel,
): GcpProvisioningModel {
    if (isGcpModelAvailableForFamily(quotas, family, preferred) !== false) return preferred;
    const fallbacks: GcpProvisioningModel[] = ['SPOT', 'FLEX_START', 'STANDARD'];
    return fallbacks.find((m) => isGcpModelAvailableForFamily(quotas, family, m) !== false) ?? preferred;
}

export function formatProvisioningTradeoff(model: GcpProvisioningModel, family: string): string {
    if (model === 'SPOT') return 'Spot: lowest price (~60% off), preemptible anytime — ideal for short/batch jobs.';
    if (model === 'FLEX_START') {
        return family === 'g2'
            ? 'Flex-start on G2: uninterrupted run window up to max duration, but billed at On-Demand (no DWS discount).'
            : 'Flex-start on G4: 50% off On-Demand with guaranteed uninterrupted run window up to max duration.';
    }
    return 'Standard: On-Demand pricing, no preemption (subject to Standard regional GPU quota).';
}

export function sortAndFilterGcpPresets(
    presets: ReadonlyArray<GcpMachinePreset>,
    quotas: GcpQuotaSummary | null,
    familyFilter: 'all' | 'g4' | 'g2' | 'quota_ready',
    sortBy: 'recommended' | 'cheapest' | 'vram',
    model: GcpProvisioningModel,
): GcpMachinePreset[] {
    const filtered = presets.filter((p) => {
        if (familyFilter === 'g4') return p.family === 'g4';
        if (familyFilter === 'g2') return p.family === 'g2';
        if (familyFilter === 'quota_ready') {
            return (['SPOT', 'FLEX_START', 'STANDARD'] as const).some(
                (m) => isGcpModelAvailableForFamily(quotas, p.family, m) !== false,
            );
        }
        return true;
    });
    if (sortBy === 'recommended') return filtered;
    const copy = [...filtered];
    if (sortBy === 'cheapest') {
        copy.sort((a, b) => {
            const ra = a.estimated_hourly_usd[model] ?? a.estimated_hourly_usd.SPOT ?? Number.POSITIVE_INFINITY;
            const rb = b.estimated_hourly_usd[model] ?? b.estimated_hourly_usd.SPOT ?? Number.POSITIVE_INFINITY;
            return ra - rb;
        });
    } else if (sortBy === 'vram') {
        copy.sort((a, b) => (b.gpu_vram_mb * Math.max(1, b.gpu_count)) - (a.gpu_vram_mb * Math.max(1, a.gpu_count)));
    }
    return copy;
}

export function formatGcpRegionOptionLabel(
    region: string,
    label: string,
    quotas: GcpQuotaSummary | null,
    family: string,
    model: GcpProvisioningModel,
): string {
    const rq = readGcpRegionQuota(quotas, family, model, region);
    const parts = [
        rq.gpuLimit != null ? `GPU: ${rq.gpuLimit}` : null,
        rq.hyperdiskGb != null ? `Disk: ${rq.hyperdiskGb} GB` : null,
    ].filter(Boolean);
    return parts.length ? `${label} · ${parts.join(' · ')}` : label;
}

export interface GcpQuotaSummaryData {
    globalGpu: string;
    g4Preempt: string;
    g4Standard: string;
    g4RegionCount: number;
    g4Title: string;
    g2Preempt: string;
    g2Standard: string;
    g2RegionCount: number;
    g2Title: string;
    hyperdisk: string;
    localSsdG4: string | null;
    localSsdG2: string | null;
    storageTitle: string;
    compactBadge: string;
}

function summarizeRegionalNumberMap(map: Record<string, number> | undefined, unit = ''): { short: string; count: number; detail: string } {
    if (!map) return { short: 'n/a', count: 0, detail: '' };
    const entries = Object.entries(map).filter(([, v]) => typeof v === 'number' && Number.isFinite(v));
    if (entries.length === 0) return { short: 'n/a', count: 0, detail: '' };
    const fmt = (v: number) => (v < 0 ? 'Unlimited' : `${v.toLocaleString()}${unit}`);
    const detail = entries.map(([r, v]) => `${r}: ${fmt(v)}`).join(', ');
    const unique = new Set(entries.map(([, v]) => v));
    if (unique.size === 1) {
        const only = entries[0][1];
        return { short: only < 0 ? 'Unlimited' : `${only.toLocaleString()}${unit}`, count: entries.length, detail };
    }
    const nums = entries.map(([, v]) => v);
    const hasUnlim = nums.some((v) => v < 0);
    const pos = nums.filter((v) => v >= 0);
    const min = pos.length > 0 ? Math.min(...pos) : 0;
    const max = pos.length > 0 ? Math.max(...pos) : 0;
    const short = hasUnlim ? `${min.toLocaleString()}–Unlimited` : `${min.toLocaleString()}–${max.toLocaleString()}${unit}`;
    return { short, count: entries.length, detail };
}

export function summarizeGcpQuotaTiles(quotas: GcpQuotaSummary | null): GcpQuotaSummaryData | null {
    if (!quotas || quotas.quotas_available !== true) return null;
    const globalGpu = typeof quotas.gpus_all_regions === 'number'
        ? (quotas.gpus_all_regions < 0 ? 'Unlimited' : `${quotas.gpus_all_regions}`)
        : 'n/a';
    const g4P = summarizeRegionalNumberMap(quotas.rtx_pro_6000_preemptible);
    const g4S = summarizeRegionalNumberMap(quotas.rtx_pro_6000_standard);
    const g2P = summarizeRegionalNumberMap(quotas.l4_preemptible);
    const g2S = summarizeRegionalNumberMap(quotas.l4_standard);
    const hdb = summarizeRegionalNumberMap(quotas.hyperdisk_balanced_gb, ' GB');
    const lssdG4 = summarizeRegionalNumberMap(quotas.local_ssd_g4_gb, ' GB');
    const lssdG2 = summarizeRegionalNumberMap(quotas.local_ssd_g2_gb, ' GB');
    const g4RegionCount = Math.max(g4P.count, g4S.count);
    const g2RegionCount = Math.max(g2P.count, g2S.count);
    const g4Ready = quotas.provisioning_availability?.g4?.SPOT || quotas.provisioning_availability?.g4?.FLEX_START;
    const compactParts = [
        globalGpu !== 'n/a' ? `${globalGpu} GPU cap` : null,
        g4Ready ? 'G4 Spot/Flex ready' : null,
        g4RegionCount > 0 ? `${g4RegionCount} US regions` : null,
    ].filter(Boolean);
    return {
        globalGpu,
        g4Preempt: g4P.short,
        g4Standard: g4S.short,
        g4RegionCount,
        g4Title: [g4P.detail ? `Spot/Flex: ${g4P.detail}` : '', g4S.detail ? `Standard: ${g4S.detail}` : ''].filter(Boolean).join('\n'),
        g2Preempt: g2P.short,
        g2Standard: g2S.short,
        g2RegionCount,
        g2Title: [g2P.detail ? `Spot/Flex: ${g2P.detail}` : '', g2S.detail ? `Standard: ${g2S.detail}` : ''].filter(Boolean).join('\n'),
        hyperdisk: hdb.short,
        localSsdG4: lssdG4.count > 0 ? lssdG4.short : null,
        localSsdG2: lssdG2.count > 0 ? lssdG2.short : null,
        storageTitle: [
            hdb.detail ? `Hyperdisk Balanced: ${hdb.detail}` : '',
            lssdG4.detail ? `G4 Local SSD: ${lssdG4.detail}` : '',
            lssdG2.detail ? `G2 Local SSD: ${lssdG2.detail}` : '',
        ].filter(Boolean).join('\n'),
        compactBadge: compactParts.join(' · '),
    };
}

export function formatGcpCreateConfirmSummary(input: {
    role: GcpWorkerRole;
    msaServerProfile?: GcpMsaServerProfile;
    machineType: string;
    model: GcpProvisioningModel;
    modelLabel: string;
    estRate: number | null;
    termination: string;
    zone: string;
    regions: ReadonlyArray<string>;
    diskGb: string;
    diskType: string;
    localSsdCount: number;
    workflowPacks: ReadonlyArray<GcpWorkflowPackId>;
    maxRun: string;
    name: string;
}): string {
    const roleLabel = input.role === 'msa_server' ? 'MSA Server' : 'Compute Worker';
    const placement = input.zone !== 'auto'
        ? `zone ${input.zone}`
        : input.regions.length > 0 ? `regions ${input.regions.join(', ')} (auto zone)` : 'zone auto (all verified US)';
    const msaProfileLabel = input.role === 'msa_server'
        ? formatGcpMsaProfileLabel(input.msaServerProfile ?? 'full')
        : null;
    const parts = [
        msaProfileLabel,
        `${input.modelLabel}${input.estRate != null ? `, est. $${input.estRate.toFixed(3)}/hr` : ''}`,
        input.termination,
        placement,
        `${input.diskGb.trim()} GB ${input.diskType}`,
        input.localSsdCount > 0 ? `${input.localSsdCount} × ${LOCAL_SSD_GIB_PER_DISK} GiB NVMe` : null,
        input.role === 'compute_worker' && input.workflowPacks.length > 0
            ? `packs: ${input.workflowPacks.map(formatGcpWorkflowPackLabel).join(', ')}`
            : null,
        input.model === 'FLEX_START' ? `max ${input.maxRun.trim()}s` : null,
        input.name ? `name ${input.name}` : null,
    ].filter(Boolean);
    return `Confirm creating GCP ${roleLabel} ${input.machineType} (${parts.join(', ')})? This allocates a paid GCP Compute Engine VM.`;
}
