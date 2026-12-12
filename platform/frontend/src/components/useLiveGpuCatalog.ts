import { useEffect, useMemo, useState } from 'react';
import { useQuery, useQueryClient } from '@tanstack/react-query';
import type { AxiosResponse } from 'axios';
import { EXECUTION_TARGET_STORAGE_KEY, fetchActiveRemoteGpuTelemetry, isExecutionTargetPool, type RemoteGpuTelemetry } from '../lib/api';
import { useSystemStatus } from '../lib/useSystemStatus';
import { buildGpuCatalog, listGpuCatalogEntries } from './gpuCatalog';
import { mergeRemoteTelemetry } from './remoteTelemetryHistory';

const GPU_CATALOG_MAX_AGE_MS = 15_000;
// Allow headroom for Colab proxy WebSocket telemetry probes without transient staleness.
const REMOTE_GPU_CATALOG_MAX_AGE_MS = 30_000;

interface UseLiveGpuCatalogOptions {
    enabled?: boolean;
    requireFresh?: boolean;
    followExecutionTarget?: boolean;
}

export function useLiveGpuCatalog(options: UseLiveGpuCatalogOptions = {}) {
    const enabled = options.enabled !== false;
    const queryClient = useQueryClient();
    const readTarget = () => options.followExecutionTarget && typeof window !== 'undefined'
        && /(?:^|\/)submit\/?$/.test(window.location.pathname)
        ? window.sessionStorage.getItem(EXECUTION_TARGET_STORAGE_KEY) : null;
    const [executionTargetId, setExecutionTargetId] = useState(readTarget);
    useEffect(() => {
        const changed = () => setExecutionTargetId(readTarget());
        window.addEventListener('bms:execution-target-change', changed);
        return () => window.removeEventListener('bms:execution-target-change', changed);
    }, [options.followExecutionTarget]);
    const isPoolTarget = isExecutionTargetPool(executionTargetId);
    const concreteRemoteTargetId = executionTargetId && !isPoolTarget ? executionTargetId : null;
    const remoteQueryKey = ['active-remote-gpu-telemetry', concreteRemoteTargetId] as const;
    const remoteQuery = useQuery({
        queryKey: remoteQueryKey,
        queryFn: async () => {
            const previous = queryClient.getQueryData<AxiosResponse<RemoteGpuTelemetry>>(remoteQueryKey);
            const next = await fetchActiveRemoteGpuTelemetry(previous?.data?.cursor, concreteRemoteTargetId!);
            return { ...next, data: mergeRemoteTelemetry(previous?.data, next.data) };
        },
        enabled: enabled && Boolean(concreteRemoteTargetId),
        placeholderData: undefined,
        refetchInterval: 10_000,
        retry: false,
    });
    const requireFresh = options.requireFresh === true || Boolean(concreteRemoteTargetId);
    const systemQuery = useSystemStatus(5000, { enabled });
    const [clockMs, setClockMs] = useState(() => Date.now());
    // Demand can resume after its aging timer has been absent for a long time.
    // Apply the unchanged freshness windows on that first render, not one tick later.
    const resumedAtMs = useMemo(() => Date.now(), [enabled, requireFresh]);
    const nowMs = Math.max(clockMs, resumedAtMs);

    useEffect(() => {
        if (!enabled || !requireFresh) return undefined;
        const timer = setInterval(() => setClockMs(Date.now()), 1000);
        return () => clearInterval(timer);
    }, [enabled, requireFresh]);

    const isStale = requireFresh && systemQuery.data !== undefined && (
        systemQuery.dataUpdatedAt <= 0
        || nowMs - systemQuery.dataUpdatedAt > GPU_CATALOG_MAX_AGE_MS
    );
    const isError = systemQuery.isError || systemQuery.isRefetchError;
    const hasAuthoritativeCatalog = systemQuery.data !== undefined && (
        !requireFresh || (
            !isError
            && !isStale
            && !systemQuery.data.data.gpu_error
        )
    );
    const remote = remoteQuery.data?.data;
    const observedAt = Date.parse(remote?.observed_at ?? '');
    const remoteStale = !Number.isFinite(observedAt) || nowMs - observedAt > REMOTE_GPU_CATALOG_MAX_AGE_MS;
    const remoteReady = !remoteQuery.isError && !remoteQuery.isRefetchError && !remoteStale
        && remote?.available && remote.target?.id === concreteRemoteTargetId
        && remote.target.active && remote.target.state === 'ready';
    const gpuCatalog = useMemo(
        () => buildGpuCatalog(concreteRemoteTargetId
            ? remoteReady ? remote?.gpus.filter(gpu => gpu.execution_target_id === concreteRemoteTargetId) ?? [] : []
            : isPoolTarget
                ? []
                : hasAuthoritativeCatalog ? systemQuery.data?.data.gpus ?? [] : []),
        [concreteRemoteTargetId, isPoolTarget, remoteReady, remote?.gpus, hasAuthoritativeCatalog, systemQuery.data?.data.gpus],
    );
    const gpuOptions = useMemo(() => listGpuCatalogEntries(gpuCatalog), [gpuCatalog]);

    const telemetryRefusal = concreteRemoteTargetId
        ? remoteQuery.isError || remoteQuery.isRefetchError
            ? 'Worker GPU telemetry refresh failed. Refresh GPU telemetry before launching.'
            : remoteStale
                ? 'Worker GPU telemetry is stale or unavailable. Refresh GPU telemetry before launching.'
                : !remote?.available || remote.target?.id !== concreteRemoteTargetId || !remote.target.active || remote.target.state !== 'ready'
                    ? 'Selected worker is not ready for GPU placement. Refresh GPU telemetry before launching.'
                    : null
        : isPoolTarget
            ? null
            : requireFresh && (isError || isStale || !hasAuthoritativeCatalog)
                ? 'Local GPU telemetry is stale or unavailable. Refresh GPU telemetry before launching.'
                : null;

    return {
        gpuCatalog,
        gpuOptions,
        executionTargetId,
        telemetryRefusal,
        refreshGpuTelemetry: () => concreteRemoteTargetId ? remoteQuery.refetch() : systemQuery.refetch(),
        isLoading: concreteRemoteTargetId ? remoteQuery.isPending : isPoolTarget ? false : requireFresh ? systemQuery.isPending : systemQuery.isLoading,
        isError: concreteRemoteTargetId ? !remoteReady : isPoolTarget ? false : isError || (requireFresh && Boolean(systemQuery.data?.data.gpu_error)),
        isStale: concreteRemoteTargetId ? remoteStale : isPoolTarget ? false : isStale,
    };
}
