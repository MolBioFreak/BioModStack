import React, { act } from 'react';
import { createRoot, type Root } from 'react-dom/client';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { DiagnosticsMenu } from '../../src/components/layout/DiagnosticsMenu';
import {
    collectUiDiagnosticsPayload,
    startRuntimeTarget,
} from '../../src/components/layout/diagnosticsClient';
import {
    DESKTOP_APP_BUILD_HINT,
    DesktopAppApiError,
    getDesktopShellBridge,
    isTauriDesktopShell,
    launchDesktopAppViaApi,
    readDesktopAppStatusViaApi,
    type BioModStackDesktopBridge,
} from '../../src/runtime/desktopShell';
import {
    buildUiDiagnosticsPayload,
    resolveUiSurfaceLabel,
    type UiShellContext,
} from '../../src/runtime/uiDiagnostics';

let host: HTMLDivElement | null = null;
let root: Root | null = null;

function makeJsonResponse(body: unknown, status = 200): Response {
    return new Response(JSON.stringify(body), {
        status,
        headers: { 'Content-Type': 'application/json' },
    });
}

function createMockTauriBridge(overrides: Partial<BioModStackDesktopBridge> = {}): BioModStackDesktopBridge {
    const defaultContext: UiShellContext = {
        shell: 'tauri-v2',
        shellVersion: '0.1.0',
        runtimeMode: 'dev',
        frontendOrigin: 'http://127.0.0.1:18082',
        routerBasename: '/',
        windowUrl: 'http://127.0.0.1:18082/',
        browserUrl: 'http://127.0.0.1:18082/',
        hideToTray: false,
        zoomFactor: 1,
    };

    return {
        shell: 'tauri-v2',
        getShellContext: vi.fn(async () => defaultContext),
        switchRuntime: vi.fn(async (runtimeMode) => ({
            ...defaultContext,
            runtimeMode,
        })),
        startRuntimeTarget: vi.fn(async () => ({ ok: true, message: 'started' })),
        serviceStatus: vi.fn(async () => ({ overall_state: 'running' })),
        serviceAction: vi.fn(async () => ({ ok: true, message: 'ok' })),
        toolsStatus: vi.fn(async () => ({ tools: [] })),
        runBackup: vi.fn(async () => ({ ok: true, message: 'backup ok' })),
        openControlPanel: vi.fn(async () => undefined),
        openInBrowser: vi.fn(async (url?: string) => url ?? 'http://127.0.0.1:18082/'),
        openResultsDir: vi.fn(async () => '/tmp/bms-results'),
        openLogsDir: vi.fn(async () => '/tmp/bms-logs'),
        revealPath: vi.fn(async (path: string) => path),
        pickLocalPaths: vi.fn(async () => []),
        notify: vi.fn(async () => undefined),
        setZoom: vi.fn(async (factor: number) => factor),
        getZoom: vi.fn(async () => 1),
        ...overrides,
    };
}

function clearDesktopGlobals() {
    delete window.biomodstack;
    delete window.cordova;
    delete window.__BMS_TAURI_MOBILE__;
    delete window.__BMS_API_BASE_URL__;
    delete window.__BMS_ROUTER_BASENAME__;
}

async function mountDiagnosticsMenu() {
    host = document.createElement('div');
    document.body.appendChild(host);
    root = createRoot(host);

    await act(async () => {
        root?.render(<DiagnosticsMenu />);
    });
}

async function flushMicrotasks() {
    await act(async () => {
        await Promise.resolve();
        await Promise.resolve();
        await Promise.resolve();
    });
}

async function openDiagnosticsPopover() {
    const trigger = host?.querySelector<HTMLButtonElement>('button[title="Diagnostics"]');
    expect(trigger).toBeTruthy();
    await act(async () => {
        trigger?.click();
    });
    await flushMicrotasks();
}

function findButtonByText(label: string): HTMLButtonElement | undefined {
    return Array.from(host?.querySelectorAll('button') ?? []).find(
        (button) => button.textContent?.trim() === label,
    );
}

beforeEach(() => {
    clearDesktopGlobals();
    window.history.replaceState({}, '', '/');
});

afterEach(async () => {
    if (root) {
        await act(async () => {
            root?.unmount();
        });
        root = null;
    }
    host?.remove();
    host = null;
    clearDesktopGlobals();
    vi.unstubAllGlobals();
    vi.restoreAllMocks();
});

describe('desktopShell runtime helpers', () => {
    it('detects only a valid Tauri v2 bridge on window.biomodstack', () => {
        expect(getDesktopShellBridge()).toBeNull();
        expect(isTauriDesktopShell()).toBe(false);

        expect(getDesktopShellBridge({ biomodstack: { shell: 'electron' } })).toBeNull();
        expect(isTauriDesktopShell({ biomodstack: { shell: 'electron' } })).toBe(false);

        const bridge = createMockTauriBridge();
        window.biomodstack = bridge;
        expect(getDesktopShellBridge()).toBe(bridge);
        expect(isTauriDesktopShell()).toBe(true);
    });

    it('launches desktop app via API and formats 409 build hints cleanly', async () => {
        const okFetch = vi.fn(async () => makeJsonResponse({
            launched: true,
            runtime: 'dev',
            message: 'Desktop app launched',
        }));
        const result = await launchDesktopAppViaApi(
            { runtime: 'dev', url: 'http://127.0.0.1:5173/projects' },
            okFetch as unknown as typeof fetch,
        );
        expect(result.launched).toBe(true);
        expect(okFetch).toHaveBeenCalledWith(
            '/api/system/launch-desktop-app',
            expect.objectContaining({
                method: 'POST',
                headers: { 'Content-Type': 'application/json' },
                body: JSON.stringify({ runtime: 'dev', url: 'http://127.0.0.1:5173/projects' }),
            }),
        );

        const conflictFetch = vi.fn(async () => makeJsonResponse(
            { detail: 'Desktop binary not found' },
            409,
        ));
        await expect(
            launchDesktopAppViaApi({ runtime: 'container' }, conflictFetch as unknown as typeof fetch),
        ).rejects.toSatisfy((error: unknown) => (
            error instanceof DesktopAppApiError
            && error.status === 409
            && error.message.includes(DESKTOP_APP_BUILD_HINT)
        ));

        const containerConflictFetch = vi.fn(async () => makeJsonResponse(
            {
                detail: 'Cannot launch the native desktop app from inside the containerized BioModStack API. Launch it on the host using `./start_ui.sh desktop`.',
            },
            409,
        ));
        await expect(
            launchDesktopAppViaApi({ runtime: 'container' }, containerConflictFetch as unknown as typeof fetch),
        ).rejects.toSatisfy((error: unknown) => (
            error instanceof DesktopAppApiError
            && error.status === 409
            && error.message.includes('./start_ui.sh desktop')
            && !error.message.includes(DESKTOP_APP_BUILD_HINT)
        ));
    });

    it('reads desktop app status via API and handles 403/404 gracefully', async () => {
        const statusFetch = vi.fn(async () => makeJsonResponse({
            available: true,
            binary_path: '/opt/bms/biomodstack-desktop',
        }));
        const status = await readDesktopAppStatusViaApi(statusFetch as unknown as typeof fetch);
        expect(status).toEqual({
            available: true,
            binary_path: '/opt/bms/biomodstack-desktop',
        });

        const missingFetch = vi.fn(async () => makeJsonResponse({ detail: 'Not found' }, 404));
        expect(await readDesktopAppStatusViaApi(missingFetch as unknown as typeof fetch)).toBeNull();
    });
});

describe('uiDiagnostics Tauri shell support', () => {
    it('resolves Tauri desktop and mobile shell surface labels with proper precedence', () => {
        expect(resolveUiSurfaceLabel({ viteDev: false, cordovaShell: true, tauriMobileShell: true }))
            .toBe('APK/Tauri mobile shell');
        expect(resolveUiSurfaceLabel({ viteDev: true, cordovaShell: false, tauriShell: true, tauriMobileShell: true }))
            .toBe('APK/Tauri mobile shell');
        expect(resolveUiSurfaceLabel({ viteDev: true, cordovaShell: false, tauriShell: true }))
            .toBe('Tauri desktop shell');
        expect(resolveUiSurfaceLabel({ viteDev: false, cordovaShell: true, tauriShell: true }))
            .toBe('APK/Cordova stable shell');
        expect(resolveUiSurfaceLabel({ viteDev: true, cordovaShell: false, tauriShell: false }))
            .toBe('Vite dev web');
        expect(resolveUiSurfaceLabel({ viteDev: false, cordovaShell: false }))
            .toBe('Stable hosted web');
    });

    it('includes Shell and Shell version fields only when provided in shellContext', () => {
        const withShell = buildUiDiagnosticsPayload({
            surfaceLabel: 'Tauri desktop shell',
            origin: 'http://127.0.0.1:18082',
            href: 'http://127.0.0.1:18082/',
            routerBasename: '/',
            viteMode: 'development',
            viteBaseUrl: '/',
            apiHealth: 'healthy',
            shellContext: {
                shell: 'tauri-v2',
                shellVersion: '0.2.3',
                runtimeMode: 'dev',
                frontendOrigin: 'http://127.0.0.1:18082',
                routerBasename: '/',
                windowUrl: 'http://127.0.0.1:18082/',
                browserUrl: 'http://127.0.0.1:18082/',
            },
        });
        expect(withShell.fields['Shell']).toBe('tauri-v2');
        expect(withShell.fields['Shell version']).toBe('0.2.3');
        expect(withShell.text).toContain('Shell: tauri-v2');
        expect(withShell.text).toContain('Shell version: 0.2.3');

        const withoutShellMeta = buildUiDiagnosticsPayload({
            surfaceLabel: 'Stable hosted web',
            origin: 'http://127.0.0.1:18080',
            href: 'http://127.0.0.1:18080/bms/',
            routerBasename: '/bms/',
            viteMode: 'production',
            viteBaseUrl: '/bms/',
            apiHealth: 'healthy',
            shellContext: {
                runtimeMode: 'container',
            },
        });
        expect(withoutShellMeta.fields['Shell']).toBeUndefined();
        expect(withoutShellMeta.fields['Shell version']).toBeUndefined();
    });
});

describe('diagnosticsClient bridge delegation', () => {
    it('delegates startRuntimeTarget to window.biomodstack and surfaces bridge failures', async () => {
        const fetchMock = vi.fn();
        vi.stubGlobal('fetch', fetchMock);

        const bridge = createMockTauriBridge();
        window.biomodstack = bridge;

        await startRuntimeTarget('both');
        expect(bridge.startRuntimeTarget).toHaveBeenCalledWith('both');
        expect(fetchMock).not.toHaveBeenCalled();

        window.biomodstack = createMockTauriBridge({
            startRuntimeTarget: vi.fn(async () => ({ ok: false, message: 'docker unavailable' })),
        });
        await expect(startRuntimeTarget('prod')).rejects.toThrow('docker unavailable');
    });

    it('falls back to POST /api/system/runtime/start-target outside Tauri', async () => {
        const fetchMock = vi.fn(async () => makeJsonResponse({ target: 'dev' }));
        vi.stubGlobal('fetch', fetchMock);

        await startRuntimeTarget('dev');
        expect(fetchMock).toHaveBeenCalledWith(
            '/api/system/runtime/start-target',
            expect.objectContaining({
                method: 'POST',
                body: JSON.stringify({ target: 'dev' }),
            }),
        );
    });

    it('collects Tauri shell context in collectUiDiagnosticsPayload', async () => {
        vi.stubGlobal('fetch', vi.fn(async () => makeJsonResponse({
            status: 'healthy',
            build: { revision: 'rev-abc' },
        })));
        window.biomodstack = createMockTauriBridge();

        const payload = await collectUiDiagnosticsPayload();
        expect(payload.fields['Surface']).toBe('Tauri desktop shell');
        expect(payload.fields['Shell']).toBe('tauri-v2');
        expect(payload.fields['Shell version']).toBe('0.1.0');
        expect(payload.fields['Shell runtime']).toBe('dev');
    });

    it('detects APK/Tauri mobile shell in collectUiDiagnosticsPayload without enabling desktop bridge', async () => {
        vi.stubGlobal('fetch', vi.fn(async () => makeJsonResponse({
            status: 'healthy',
            build: { revision: 'rev-mobile' },
        })));
        window.__BMS_TAURI_MOBILE__ = true;
        window.cordova = { platformId: 'android', version: 'tauri-2' };

        expect(isTauriDesktopShell()).toBe(false);
        const payload = await collectUiDiagnosticsPayload();
        expect(payload.fields['Surface']).toBe('APK/Tauri mobile shell');
        expect(payload.fields['Shell']).toBeUndefined();
    });
});

describe('DiagnosticsMenu Desktop App (Tauri v2) integration', () => {
    it('shows active Tauri v2 pill, shell action buttons, and bridge runtime switching inside Tauri', async () => {
        vi.stubGlobal('fetch', vi.fn(async (input: RequestInfo | URL) => {
            const url = typeof input === 'string' ? input : input.toString();
            if (url.includes('/api/health')) {
                return makeJsonResponse({ status: 'healthy', build: { revision: 'rev-1' } });
            }
            if (url.includes('/api/tailnet-environment/status')) {
                return makeJsonResponse({ detail: 'not configured' }, 404);
            }
            return makeJsonResponse({});
        }));

        const bridge = createMockTauriBridge();
        window.biomodstack = bridge;

        await mountDiagnosticsMenu();
        await openDiagnosticsPopover();

        expect(host?.textContent).toContain('Desktop App (Tauri v2)');
        expect(host?.textContent).toContain('Active · Tauri v2');
        expect(host?.textContent).toContain('Tauri desktop shell');
        expect(host?.textContent).toContain('Shell: tauri-v2');
        expect(host?.textContent).not.toContain('Launch Desktop App');

        await act(async () => {
            findButtonByText('Control Panel')?.click();
        });
        await flushMicrotasks();
        expect(bridge.openControlPanel).toHaveBeenCalledWith('dev');
        expect(host?.textContent).toContain('Opened Control Panel');

        await act(async () => {
            findButtonByText('Open in Browser')?.click();
        });
        await flushMicrotasks();
        expect(bridge.openInBrowser).toHaveBeenCalledWith(window.location.href);

        await act(async () => {
            findButtonByText('Results Folder')?.click();
        });
        await flushMicrotasks();
        expect(bridge.openResultsDir).toHaveBeenCalledTimes(1);
        expect(host?.textContent).toContain('/tmp/bms-results');

        await act(async () => {
            findButtonByText('Logs Folder')?.click();
        });
        await flushMicrotasks();
        expect(bridge.openLogsDir).toHaveBeenCalledTimes(1);
        expect(host?.textContent).toContain('/tmp/bms-logs');

        await act(async () => {
            findButtonByText('Switch to Production')?.click();
        });
        await flushMicrotasks();
        expect(bridge.switchRuntime).toHaveBeenCalledWith('container');
    });

    it('surfaces inline error feedback when a Tauri desktop shell action rejects', async () => {
        vi.stubGlobal('fetch', vi.fn(async (input: RequestInfo | URL) => {
            const url = typeof input === 'string' ? input : input.toString();
            if (url.includes('/api/health')) {
                return makeJsonResponse({ status: 'healthy' });
            }
            if (url.includes('/api/tailnet-environment/status')) {
                return makeJsonResponse({ detail: 'not configured' }, 404);
            }
            return makeJsonResponse({});
        }));

        window.biomodstack = createMockTauriBridge({
            openResultsDir: vi.fn(async () => {
                throw new Error('Results directory does not exist yet');
            }),
        });

        await mountDiagnosticsMenu();
        await openDiagnosticsPopover();

        await act(async () => {
            findButtonByText('Results Folder')?.click();
        });
        await flushMicrotasks();
        expect(host?.textContent).toContain('Results directory does not exist yet');
    });

    it('shows Launch Desktop App in a local browser and reports success and 409 build hint', async () => {
        let launchStatus = 200;
        let launchBody: Record<string, unknown> = {
            launched: true,
            message: 'Desktop app window opened',
        };

        const fetchMock = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
            const url = typeof input === 'string' ? input : input.toString();
            if (url.includes('/api/health')) {
                return makeJsonResponse({ status: 'healthy', build: { revision: 'rev-2' } });
            }
            if (url.includes('/api/tailnet-environment/status')) {
                return makeJsonResponse({ detail: 'not configured' }, 404);
            }
            if (url.includes('/api/system/launch-desktop-app')) {
                expect(init?.method).toBe('POST');
                return makeJsonResponse(launchBody, launchStatus);
            }
            return makeJsonResponse({});
        });
        vi.stubGlobal('fetch', fetchMock);

        await mountDiagnosticsMenu();
        await openDiagnosticsPopover();

        expect(host?.textContent).toContain('Desktop App (Tauri v2)');
        expect(host?.textContent).toContain('Launch Desktop App');
        expect(host?.textContent).not.toContain('Active · Tauri v2');

        await act(async () => {
            findButtonByText('Launch Desktop App')?.click();
        });
        await flushMicrotasks();

        const launchCall = fetchMock.mock.calls.find(
            ([url]) => String(url).includes('/api/system/launch-desktop-app'),
        );
        expect(launchCall).toBeTruthy();
        const sentPayload = JSON.parse(String(launchCall?.[1]?.body ?? '{}')) as {
            runtime?: string;
            url?: string;
        };
        expect(['dev', 'container']).toContain(sentPayload.runtime);
        expect(sentPayload.url).toBe(window.location.href);
        expect(host?.textContent).toContain('Desktop app window opened');

        launchStatus = 409;
        launchBody = { detail: 'Tauri desktop binary has not been built yet' };

        await act(async () => {
            findButtonByText('Launch Desktop App')?.click();
        });
        await flushMicrotasks();
        expect(host?.textContent).toContain('./start_ui.sh desktop-build');
    });

    it('hides the browser desktop launcher on Cordova and Tailnet', async () => {
        vi.stubGlobal('fetch', vi.fn(async (input: RequestInfo | URL) => {
            const url = typeof input === 'string' ? input : input.toString();
            if (url.includes('/api/health')) {
                return makeJsonResponse({ status: 'healthy' });
            }
            if (url.includes('/api/tailnet-environment/status')) {
                return makeJsonResponse({ selected_environment: 'development' });
            }
            return makeJsonResponse({});
        }));

        await mountDiagnosticsMenu();
        await openDiagnosticsPopover();
        expect(host?.querySelector('[data-bms-desktop-shell-section="true"]')).toBeNull();
        expect(host?.textContent).not.toContain('Launch Desktop App');

        await act(async () => {
            root?.unmount();
        });
        root = null;
        host?.remove();
        host = null;

        vi.stubGlobal('fetch', vi.fn(async (input: RequestInfo | URL) => {
            const url = typeof input === 'string' ? input : input.toString();
            if (url.includes('/api/health')) {
                return makeJsonResponse({ status: 'healthy' });
            }
            if (url.includes('/api/tailnet-environment/status')) {
                return makeJsonResponse({ detail: 'not configured' }, 404);
            }
            return makeJsonResponse({});
        }));
        window.cordova = {};

        await mountDiagnosticsMenu();
        await openDiagnosticsPopover();
        expect(host?.querySelector('[data-bms-desktop-shell-section="true"]')).toBeNull();
    });
});
