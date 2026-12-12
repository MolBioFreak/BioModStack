import type { QueryClient } from '@tanstack/react-query';

/**
 * Compatibility no-op component: per-job capability cookie CAS rotation and
 * page-unmount revocation are retired (Decision D2).
 */
export function AlignmentAccessPageLifetime(_props: {
    jobId: string | null;
    queryClient: QueryClient;
    recoveryGenerationRef: { current: number };
    dispose?: (jobId: string) => void | Promise<void>;
}) {
    return null;
}
