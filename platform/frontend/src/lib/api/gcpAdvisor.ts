import type { GcpMachinePreset, GcpProvisioningModel, GcpQuotaSummary } from './typesRemoteTargets';
import { isGcpModelAvailableForFamily } from './remoteTargets';

export interface GcpWorkloadRecommendation {
    id: 'structure' | 'design' | 'md' | 'budget';
    label: string;
    machineType: string;
    preferredModel: GcpProvisioningModel;
    diskGb: number;
    maxRunSeconds?: number;
    why: string;
}

export const GCP_WORKLOAD_RECOMMENDATIONS: ReadonlyArray<GcpWorkloadRecommendation> = [
    {
        id: 'structure',
        label: 'Structure Prediction',
        machineType: 'g4-standard-48',
        preferredModel: 'SPOT',
        diskGb: 200,
        why: '96 GB GDDR7 fits large Boltz / AlphaFold / Protenix multimers without OOM, with 50 Gbps ingress for fast HF runtime pulls.',
    },
    {
        id: 'design',
        label: 'De Novo / Antibody Design',
        machineType: 'g4-standard-48',
        preferredModel: 'SPOT',
        diskGb: 250,
        why: '96 GB VRAM supports full diffusion + inverse folding + refolding pipelines or multiple GPU-partitioned jobs concurrently.',
    },
    {
        id: 'md',
        label: 'MD / Long Trajectories',
        machineType: 'g4-standard-48',
        preferredModel: 'FLEX_START',
        diskGb: 200,
        maxRunSeconds: 28800,
        why: 'Flex-start on G4 gives 50% off On-Demand with an uninterrupted run window (no Spot preemption mid-trajectory).',
    },
    {
        id: 'budget',
        label: 'Budget / Light Inference',
        machineType: 'g2-standard-8',
        preferredModel: 'SPOT',
        diskGb: 120,
        why: 'Lowest hourly cost on 24 GB NVIDIA L4 with both Spot and Standard quota available and zero fractional vGPU caveats.',
    },
];

const REGION_LOCATION_LABELS: Record<string, string> = {
    'us-central1': 'Iowa',
    'us-south1': 'Dallas',
    'us-east5': 'Columbus',
    'us-east1': 'South Carolina',
    'us-east4': 'Virginia',
    'us-west1': 'Oregon',
    'us-west3': 'Salt Lake City',
    'us-west4': 'Las Vegas',
};

const HYPERDISK_BALANCED_USD_PER_GIB_MONTH = 0.08;
const PD_BALANCED_USD_PER_GIB_MONTH = 0.10;
const HOURS_PER_MONTH = 730;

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

export function readGcpRegionQuota(
    quotas: GcpQuotaSummary | null,
    family: string,
    model: GcpProvisioningModel,
    region: string,
): { gpuLimit: number | null; hyperdiskGb: number | null; globalGpuLimit: number | null } {
    if (!quotas || !quotas.quotas_available) {
        return { gpuLimit: null, hyperdiskGb: null, globalGpuLimit: null };
    }
    const isPreempt = model === 'SPOT' || model === 'FLEX_START';
    const map = family === 'g2'
        ? (isPreempt ? quotas.l4_preemptible : quotas.l4_standard)
        : (isPreempt ? quotas.rtx_pro_6000_preemptible : quotas.rtx_pro_6000_standard);
    const gpuLimit = typeof map?.[region] === 'number' ? map[region] : null;
    const hyperdiskGb = typeof quotas.hyperdisk_balanced_gb?.[region] === 'number' ? quotas.hyperdisk_balanced_gb[region] : null;
    const globalGpuLimit = typeof quotas.gpus_all_regions === 'number' ? quotas.gpus_all_regions : null;
    return { gpuLimit, hyperdiskGb, globalGpuLimit };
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

