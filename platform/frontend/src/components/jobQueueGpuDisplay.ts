import type { GpuCatalogLike } from './gpuCatalog.js';
import { formatGpuLabel } from './gpuCatalog.js';

export interface QueueGpuDisplayInput {
    displayGpuIds?: number[] | null;
    pinnedGpu?: number | null;
    assignedGpu?: number | null;
    assignedGpus?: number[] | null;
    requestedGpuCount?: number | null;
    isPinned?: boolean;
    gpuCatalog?: GpuCatalogLike;
}

export interface QueueGpuDisplayState {
    gpuIds: number[];
    isMultiGpu: boolean;
    pinned: boolean;
    badgeText: string;
    detailText: string | null;
    title: string | null;
}

const normalizeGpuIds = (gpuIds?: number[] | null): number[] => {
    if (!Array.isArray(gpuIds)) return [];
    const seen = new Set<number>();
    const resolved: number[] = [];
    for (const rawValue of gpuIds) {
        const gpuId = Number(rawValue);
        if (!Number.isInteger(gpuId) || gpuId < 0 || seen.has(gpuId)) {
            continue;
        }
        seen.add(gpuId);
        resolved.push(gpuId);
    }
    return resolved;
};

export const formatGpuName = (gpuId: number, gpuCatalog?: GpuCatalogLike): string => formatGpuLabel(gpuId, gpuCatalog);

export const formatGpuList = (gpuIds: number[] | null | undefined, gpuCatalog?: GpuCatalogLike): string | null => {
    const normalized = normalizeGpuIds(gpuIds);
    if (normalized.length === 0) return null;
    return normalized.map((gpuId) => formatGpuName(gpuId, gpuCatalog)).join(', ');
};

export const resolveQueueGpuDisplay = ({
    displayGpuIds,
    pinnedGpu,
    assignedGpu,
    assignedGpus,
    requestedGpuCount,
    isPinned,
    gpuCatalog,
}: QueueGpuDisplayInput): QueueGpuDisplayState => {
    const normalizedDisplayGpuIds = normalizeGpuIds(displayGpuIds);
    const normalizedAssignedGpus = normalizeGpuIds(assignedGpus);
    const hasPinnedScalar = Number.isInteger(pinnedGpu) && Number(pinnedGpu) >= 0;
    const hasAssignedScalar = Number.isInteger(assignedGpu) && Number(assignedGpu) >= 0;
    const gpuIds = normalizedDisplayGpuIds.length > 0
        ? normalizedDisplayGpuIds
        : normalizedAssignedGpus.length > 0
            ? normalizedAssignedGpus
            : hasPinnedScalar
                ? [Number(pinnedGpu)]
                : hasAssignedScalar
                    ? [Number(assignedGpu)]
                    : [];

    const autoAssignedMulti = normalizedAssignedGpus.length > 1 && !hasPinnedScalar && isPinned !== true;
    const pinned = isPinned !== undefined
        ? isPinned
        : (!autoAssignedMulti && (gpuIds.length > 1 || hasPinnedScalar));
    const reqCount = Number.isInteger(requestedGpuCount) && Number(requestedGpuCount) > 1 ? Number(requestedGpuCount) : 1;
    if (gpuIds.length === 0) {
        return {
            gpuIds,
            isMultiGpu: reqCount > 1,
            pinned,
            badgeText: reqCount > 1 ? `Auto · ${reqCount} GPUs` : 'Auto',
            detailText: null,
            title: reqCount > 1 ? `Auto-assign ${reqCount} GPUs` : null,
        };
    }

    if (gpuIds.length === 1) {
        const label = formatGpuName(gpuIds[0], gpuCatalog);
        return {
            gpuIds,
            isMultiGpu: false,
            pinned,
            badgeText: `${pinned ? '📌 ' : ''}${label}`,
            detailText: null,
            title: label,
        };
    }

    const detailText = formatGpuList(gpuIds, gpuCatalog);
    return {
        gpuIds,
        isMultiGpu: true,
        pinned,
        badgeText: `${pinned ? '📌 ' : ''}${gpuIds.length} GPUs`,
        detailText,
        title: detailText,
    };
};
