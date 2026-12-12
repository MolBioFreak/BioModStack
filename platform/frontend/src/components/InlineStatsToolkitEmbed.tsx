import { useCallback, useContext, useEffect, useLayoutEffect, useMemo, useRef, useState } from 'react';
import { useQuery } from '@tanstack/react-query';
import { resolveStatsToolkitEntryUrl } from '../runtime/tailnetEnvironment.js';
import { ThemeContext } from './themeContext.js';
import {
    buildStatsThemePayload,
    isStatsThemeReadyPayload,
    resolveExactTargetOrigin,
} from '../runtime/statsToolkitThemeBridge.js';

interface StatsToolkitStatus {
    available: boolean;
    entry_url: string;
    detail: string;
}

export interface InlineStatsToolkitEmbedProps {
    runId: string;
    title?: string;
    buttonLabel?: string;
    height?: number;
}

async function fetchStatsToolkitStatus(): Promise<StatsToolkitStatus> {
    const response = await fetch('/api/system/stats-toolkit', { cache: 'no-store' });
    if (!response.ok) {
        throw new Error(`status probe failed (${response.status})`);
    }
    return response.json() as Promise<StatsToolkitStatus>;
}

function InlineStatsToolkitEmbedPanel({
    expanded,
    runId,
    title,
    height,
}: {
    expanded: boolean;
    runId: string;
    title: string;
    height: number;
}) {
    const themeContext = useContext(ThemeContext);
    const theme = themeContext?.theme
        ?? (typeof document !== 'undefined' ? document.documentElement.getAttribute('data-theme') : null)
        ?? 'midnight';
    const frameRef = useRef<HTMLIFrameElement>(null);
    const query = useQuery({
        queryKey: ['stats-toolkit-status'],
        queryFn: fetchStatsToolkitStatus,
        enabled: expanded,
        retry: false,
        refetchOnWindowFocus: false,
        refetchOnReconnect: false,
    });
    const status = query.data;
    const apiBaseUrl = typeof window !== 'undefined' ? window.__BMS_API_BASE_URL__ : undefined;
    const entryUrl = useMemo(
        () => (
            status?.available && status.entry_url
                ? resolveStatsToolkitEntryUrl(status.entry_url, window.location.hostname, apiBaseUrl, runId, { view: 'run' })
                : null
        ),
        [status?.available, status?.entry_url, apiBaseUrl, runId],
    );

    const sendTheme = useCallback(() => {
        const frameWindow = frameRef.current?.contentWindow;
        if (!frameWindow || !entryUrl) return;
        const computed = window.getComputedStyle(document.documentElement);
        try {
            const payload = buildStatsThemePayload(theme, (name) => computed.getPropertyValue(name));
            frameWindow.postMessage(payload, resolveExactTargetOrigin(entryUrl, window.location.href));
        } catch {
            // Global CSS theme tokens may be absent in minimal DOM test fixtures.
        }
    }, [entryUrl, theme]);

    const themeFrameRequestRef = useRef<number | null>(null);
    const scheduleTheme = useCallback(() => {
        if (themeFrameRequestRef.current !== null) window.cancelAnimationFrame(themeFrameRequestRef.current);
        themeFrameRequestRef.current = window.requestAnimationFrame(() => {
            themeFrameRequestRef.current = null;
            sendTheme();
        });
    }, [sendTheme]);

    useEffect(() => {
        scheduleTheme();
        return () => {
            if (themeFrameRequestRef.current !== null) window.cancelAnimationFrame(themeFrameRequestRef.current);
            themeFrameRequestRef.current = null;
        };
    }, [scheduleTheme]);

    useLayoutEffect(() => {
        if (!entryUrl) return undefined;
        const frameOrigin = resolveExactTargetOrigin(entryUrl, window.location.href);
        const listener = (event: MessageEvent<unknown>) => {
            if (event.source !== frameRef.current?.contentWindow || event.origin !== frameOrigin) return;
            if (isStatsThemeReadyPayload(event.data)) scheduleTheme();
        };
        window.addEventListener('message', listener);
        return () => window.removeEventListener('message', listener);
    }, [entryUrl, scheduleTheme]);

    return (
        <div
            data-inline-stats-panel="true"
            className="mt-2 w-full basis-full overflow-hidden rounded-lg border border-[var(--border-primary,var(--border-color,#334155))] bg-[var(--bg-primary,#0f172a)]"
        >
            {query.isLoading ? (
                <div
                    role="status"
                    className="flex items-center justify-center px-4 py-6 text-xs text-[var(--text-secondary,#94a3b8)]"
                >
                    Connecting to BioModStack Stats Toolkit…
                </div>
            ) : query.isError || !status || !status.available || !entryUrl ? (
                <div
                    role="status"
                    data-inline-stats-unavailable="true"
                    className="flex flex-wrap items-center justify-between gap-2 bg-amber-500/10 p-3 text-xs text-[var(--text-primary,#e2e8f0)]"
                >
                    <div>
                        <div className="font-semibold">BioModStack Stats Toolkit unavailable</div>
                        <p className="mt-0.5 text-[var(--text-secondary,#94a3b8)]">
                            {query.error instanceof Error ? query.error.message : status?.detail ?? 'Standalone add-on discovery failed.'}
                        </p>
                    </div>
                    <button
                        type="button"
                        onClick={() => void query.refetch()}
                        className="rounded border border-[var(--border-primary,var(--border-color,#475569))] px-2.5 py-1 text-xs hover:opacity-90"
                    >
                        Retry connection
                    </button>
                </div>
            ) : (
                <iframe
                    ref={frameRef}
                    className="block w-full border-0"
                    style={{ height }}
                    src={entryUrl}
                    onLoad={scheduleTheme}
                    title={title}
                />
            )}
        </div>
    );
}

export function InlineStatsToolkitEmbed({
    runId,
    title = 'BioModStack Stats Toolkit preview',
    buttonLabel = 'Preview in Stats',
    height = 720,
}: InlineStatsToolkitEmbedProps) {
    const [expanded, setExpanded] = useState(false);

    return (
        <>
            <button
                type="button"
                aria-expanded={expanded}
                data-inline-stats-toggle="true"
                onClick={() => setExpanded((prev) => !prev)}
                className="rounded border border-[var(--border-color,var(--border-primary,#334155))] bg-[var(--bg-primary,#0f172a)] px-2 py-1 text-xs text-[var(--text-primary,#e2e8f0)] hover:border-cyan-400/60"
            >
                {expanded ? 'Hide Stats preview' : buttonLabel}
            </button>
            {expanded && (
                <InlineStatsToolkitEmbedPanel
                    expanded={expanded}
                    runId={runId}
                    title={title}
                    height={height}
                />
            )}
        </>
    );
}
