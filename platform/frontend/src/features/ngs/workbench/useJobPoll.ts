import { useEffect, useRef, type MutableRefObject } from 'react';

export interface UseJobPollOptions<T> {
    /** Poll only while enabled is true and pollKey is non-null. */
    enabled: boolean;
    /** Identity key for the current polling subscription; changes abort in-flight work and restart the interval. */
    pollKey: string | null;
    intervalMs?: number;
    /** External generation counter; responses whose captured generation no longer matches are ignored. */
    identityRef: MutableRefObject<number>;
    /** Optional snapshot captured at effect start returning a staleness predicate. */
    captureGuard?: () => () => boolean;
    fetcher: (signal: AbortSignal) => Promise<T>;
    /** Apply polled data. Return true to stop further polling (terminal state reached). */
    onData: (data: T, isStillActive: () => boolean) => boolean;
    onError?: (reason: unknown) => void;
}

/**
 * Reusable abort-safe job polling hook with in-flight exclusion, monotonic
 * sequence gating, and generation fencing so stale responses never overwrite
 * newer workbench state.
 */
export function useJobPoll<T>({
    enabled,
    pollKey,
    intervalMs = 1500,
    identityRef,
    captureGuard,
    fetcher,
    onData,
    onError,
}: UseJobPollOptions<T>): void {
    const callbacksRef = useRef({ captureGuard, fetcher, onData, onError });
    callbacksRef.current = { captureGuard, fetcher, onData, onError };

    useEffect(() => {
        if (!enabled || !pollKey) return undefined;
        const generation = identityRef.current;
        const guard = callbacksRef.current.captureGuard?.();
        const controller = new AbortController();
        let inFlight = false;
        let requestSequence = 0;
        let stopped = false;

        const isStillActive = () => (
            !stopped
            && !controller.signal.aborted
            && generation === identityRef.current
            && (!guard || guard())
        );

        const poll = async () => {
            if (inFlight || stopped || controller.signal.aborted) return;
            inFlight = true;
            const sequence = ++requestSequence;
            try {
                const data = await callbacksRef.current.fetcher(controller.signal);
                if (!isStillActive() || sequence !== requestSequence) return;
                const done = callbacksRef.current.onData(data, isStillActive);
                if (done) {
                    stopped = true;
                    window.clearInterval(handle);
                }
            } catch (reason) {
                if (isStillActive() && sequence === requestSequence) {
                    callbacksRef.current.onError?.(reason);
                }
            } finally {
                if (sequence === requestSequence) inFlight = false;
            }
        };

        const handle = window.setInterval(() => {
            void poll();
        }, intervalMs);

        return () => {
            stopped = true;
            controller.abort();
            window.clearInterval(handle);
        };
    }, [enabled, pollKey, intervalMs, identityRef]);
}
