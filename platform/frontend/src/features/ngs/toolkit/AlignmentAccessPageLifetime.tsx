import { useEffect, useRef } from 'react';
import type { QueryClient } from '@tanstack/react-query';
import { disposeAlignmentAccess } from '../../../lib/ngsAlignmentSession';

export function AlignmentAccessPageLifetime({
    jobId,
    queryClient,
    recoveryGenerationRef,
    dispose = disposeAlignmentAccess,
}: {
    jobId: string | null;
    queryClient: QueryClient;
    recoveryGenerationRef: { current: number };
    dispose?: (jobId: string) => void | Promise<void>;
}) {
    const setupGenerationRef = useRef(0);
    const activeJobIdRef = useRef<string | null>(jobId);
    useEffect(() => {
        activeJobIdRef.current = jobId;
        if (!jobId) return undefined;
        const ownedJobId = jobId;
        const setupGeneration = setupGenerationRef.current + 1;
        setupGenerationRef.current = setupGeneration;
        return () => {
            queueMicrotask(() => {
                const sameJobWasRehearsed =
                    setupGenerationRef.current !== setupGeneration
                    && activeJobIdRef.current === ownedJobId;
                if (sameJobWasRehearsed) return;
                recoveryGenerationRef.current += 1;
                void dispose(ownedJobId);
                void queryClient.cancelQueries({
                    predicate: (query) => query.queryKey.some((value) => value === ownedJobId),
                });
                queryClient.removeQueries({
                    predicate: (query) => query.queryKey.some((value) => value === ownedJobId),
                });
            });
        };
    }, [dispose, jobId, queryClient, recoveryGenerationRef]);
    return null;
}
