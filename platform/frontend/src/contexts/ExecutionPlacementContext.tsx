import { createContext, useCallback, useContext, useEffect, useMemo, useState, type ReactNode } from 'react';
import { useQuery, type UseQueryResult } from '@tanstack/react-query';
import {
    EXECUTION_TARGET_STORAGE_KEY,
    fetchExecutionTargets,
    type ExecutionTarget,
} from '../lib/api';

type ExecutionTargetsQueryResult = UseQueryResult<Awaited<ReturnType<typeof fetchExecutionTargets>>>;

export interface ExecutionPlacementContextValue {
    executionTargetId: string;
    setExecutionTargetId: (targetId: string) => void;
    targets: ExecutionTarget[];
    readyTargets: ExecutionTarget[];
    selectedTarget: ExecutionTarget | null;
    targetsQuery: ExecutionTargetsQueryResult;
}

const ExecutionPlacementContext = createContext<ExecutionPlacementContextValue | null>(null);

export function ExecutionPlacementProvider({ children }: { children: ReactNode }) {
    const [executionTargetId, setStoredTargetId] = useState<string>(() => (
        typeof window === 'undefined'
            ? ''
            : window.sessionStorage.getItem(EXECUTION_TARGET_STORAGE_KEY) || ''
    ));

    useEffect(() => {
        const sync = () => {
            setStoredTargetId(window.sessionStorage.getItem(EXECUTION_TARGET_STORAGE_KEY) || '');
        };
        window.addEventListener('bms:execution-target-change', sync);
        return () => window.removeEventListener('bms:execution-target-change', sync);
    }, []);

    const targetsQuery = useQuery({
        queryKey: ['execution-targets'],
        queryFn: fetchExecutionTargets,
        refetchInterval: 15_000,
    });

    const targets = useMemo(
        () => (targetsQuery.isError ? [] : (targetsQuery.data?.data ?? [])),
        [targetsQuery.isError, targetsQuery.data?.data],
    );
    const readyTargets = useMemo(
        () => targets.filter((target) => target.active && target.state === 'ready'),
        [targets],
    );
    const selectedTarget = useMemo(
        () => readyTargets.find((target) => target.id === executionTargetId) ?? null,
        [readyTargets, executionTargetId],
    );

    const setExecutionTargetId = useCallback((targetId: string) => {
        setStoredTargetId(targetId);
        if (typeof window !== 'undefined') {
            if (targetId) {
                window.sessionStorage.setItem(EXECUTION_TARGET_STORAGE_KEY, targetId);
            } else {
                window.sessionStorage.removeItem(EXECUTION_TARGET_STORAGE_KEY);
            }
            window.dispatchEvent(new Event('bms:execution-target-change'));
        }
    }, []);

    const value = useMemo<ExecutionPlacementContextValue>(() => ({
        executionTargetId,
        setExecutionTargetId,
        targets,
        readyTargets,
        selectedTarget,
        targetsQuery,
    }), [executionTargetId, setExecutionTargetId, targets, readyTargets, selectedTarget, targetsQuery]);

    return (
        <ExecutionPlacementContext.Provider value={value}>
            {children}
        </ExecutionPlacementContext.Provider>
    );
}

export function useExecutionPlacement(): ExecutionPlacementContextValue | null {
    return useContext(ExecutionPlacementContext);
}
