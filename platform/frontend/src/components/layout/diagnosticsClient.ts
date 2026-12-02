import {
    buildUiDiagnosticsPayload,
    resolveUiSurfaceLabel,
    type UiDiagnosticsPayload,
    type UiShellContext,
} from '../../runtime/uiDiagnostics';
import type { RuntimeMode, RuntimePortSettings } from '../../runtime/runtimeSwitch';
import { buildIdentity } from '../../lib/buildIdentity';

declare global {
    interface Window {
        biomodstack?: {
            getShellContext?: () => Promise<UiShellContext>;
            switchRuntime?: (runtimeMode: RuntimeMode) => Promise<UiShellContext>;
            startRuntimeTarget?: (target: 'dev' | 'prod' | 'both') => Promise<void>;
        };
        cordova?: unknown;
        __BMS_ROUTER_BASENAME__?: string;
    }
}

const API_HEALTH_ENDPOINT = '/api/health';
const RUNTIME_PORTS_ENDPOINT = '/api/system/runtime-ports';
const RUNTIME_START_TARGET_ENDPOINT = '/api/system/runtime/start-target';

export type ApiHealthDiagnostics = {
    status: string;
    buildRevision?: string;
};

export async function readApiHealth(): Promise<ApiHealthDiagnostics> {
    try {
        const response = await fetch(API_HEALTH_ENDPOINT, { cache: 'no-store' });
        if (!response.ok) {
            return { status: `unhealthy (${response.status})` };
        }
        const body = await response.json().catch(() => null) as {
            status?: unknown;
            build?: { revision?: unknown };
        } | null;
        return {
            status: String(body?.status || 'healthy'),
            buildRevision: typeof body?.build?.revision === 'string'
                ? body.build.revision
                : undefined,
        };
    } catch (error) {
        return { status: `unreachable (${error instanceof Error ? error.message : String(error)})` };
    }
}

export async function readRuntimePortSettings(): Promise<RuntimePortSettings> {
    const response = await fetch(RUNTIME_PORTS_ENDPOINT, { cache: 'no-store' });
    if (!response.ok) {
        throw new Error(`runtime ports unavailable (${response.status})`);
    }
    const body = await response.json().catch(() => ({})) as RuntimePortSettings;
    return body;
}

export async function startRuntimeTarget(target: 'dev' | 'prod' | 'both'): Promise<void> {
    if (window.biomodstack?.startRuntimeTarget) {
        await window.biomodstack.startRuntimeTarget(target);
        return;
    }
    const response = await fetch(RUNTIME_START_TARGET_ENDPOINT, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ target }),
    });
    if (!response.ok) {
        const body = await response.json().catch(() => null) as { detail?: unknown } | null;
        throw new Error(String(body?.detail || `runtime target start failed (${response.status})`));
    }
}

export async function collectUiDiagnosticsPayload(): Promise<UiDiagnosticsPayload> {
    const shellContext = window.biomodstack?.getShellContext
        ? await window.biomodstack.getShellContext().catch(() => null)
        : null;
    const apiHealth = await readApiHealth();
    const routerBasename = shellContext?.routerBasename
        ?? window.__BMS_ROUTER_BASENAME__
        ?? import.meta.env.BASE_URL
        ?? '/';
    const surfaceLabel = resolveUiSurfaceLabel({
        viteDev: import.meta.env.MODE === 'development',
        electronShell: Boolean(window.biomodstack?.getShellContext),
        cordovaShell: Boolean(window.cordova),
    });

    return buildUiDiagnosticsPayload({
        surfaceLabel,
        origin: window.location.origin,
        href: window.location.href,
        routerBasename,
        viteMode: import.meta.env.MODE || 'unknown',
        viteBaseUrl: import.meta.env.BASE_URL || '/',
        apiHealth: apiHealth.status,
        frontendBuildRevision: buildIdentity.revision,
        apiBuildRevision: apiHealth.buildRevision,
        shellContext,
        userAgent: navigator.userAgent,
    });
}
