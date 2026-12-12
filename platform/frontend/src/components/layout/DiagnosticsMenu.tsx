import { useCallback, useEffect, useState } from 'react';
import {
    buildUiDiagnosticsPayload,
    type UiDiagnosticsPayload,
} from '../../runtime/uiDiagnostics';
import {
    buildRuntimeSwitchTargets,
    buildTailnetRuntimeSwitchTargets,
    selectTailnetRuntimeEnvironment,
    type RuntimeMode,
    type RuntimePortSettings,
} from '../../runtime/runtimeSwitch';
import {
    getDesktopShellBridge,
    isTauriDesktopShell,
    launchDesktopAppViaApi,
} from '../../runtime/desktopShell';
import {
    isTailnetHostname,
    readTailnetEnvironmentStatus,
    resolveConfiguredTailnetOrigin,
    type TailnetEnvironmentStatus,
} from '../../runtime/tailnetEnvironment';
import { buildIdentity } from '../../lib/buildIdentity';
import { Button } from '../ui';
import {
    collectUiDiagnosticsPayload,
    readRuntimePortSettings,
    startRuntimeTarget,
} from './diagnosticsClient';

const LOOPBACK_HOSTNAMES = new Set(['localhost', '127.0.0.1', '::1', '[::1]']);

function isLoopbackHostname(hostname: string): boolean {
    return LOOPBACK_HOSTNAMES.has(hostname.toLowerCase());
}

function resolveCurrentRuntimeMode(diagnostics: UiDiagnosticsPayload | null): RuntimeMode {
    const shellRuntime = diagnostics?.fields['Shell runtime']?.trim().toLowerCase();
    if (shellRuntime === 'dev' || shellRuntime === 'development') {
        return 'dev';
    }
    if (shellRuntime === 'container' || shellRuntime === 'prod' || shellRuntime === 'production' || shellRuntime === 'stable') {
        return 'container';
    }
    const basename = (
        diagnostics?.fields['Shell router basename']
        ?? diagnostics?.fields['Router basename']
        ?? window.__BMS_ROUTER_BASENAME__
        ?? import.meta.env.BASE_URL
        ?? '/'
    ).trim();
    if (
        basename === '/bms'
        || basename.startsWith('/bms/')
        || window.location.pathname === '/bms'
        || window.location.pathname.startsWith('/bms/')
    ) {
        return 'container';
    }
    return import.meta.env.MODE === 'development' ? 'dev' : 'container';
}

export function DiagnosticsMenu() {
    const [isOpen, setIsOpen] = useState(false);
    const [diagnostics, setDiagnostics] = useState<UiDiagnosticsPayload | null>(null);
    const [loading, setLoading] = useState(false);
    const [copyStatus, setCopyStatus] = useState<string | null>(null);
    const [runtimeAction, setRuntimeAction] = useState<string | null>(null);
    const [runtimeMessage, setRuntimeMessage] = useState<string | null>(null);
    const [desktopAction, setDesktopAction] = useState<string | null>(null);
    const [desktopMessage, setDesktopMessage] = useState<{ tone: 'info' | 'error'; text: string } | null>(null);
    const [tailnetEnvironment, setTailnetEnvironment] = useState<TailnetEnvironmentStatus | null>(null);
    const [tailnetStatusLoading, setTailnetStatusLoading] = useState(false);

    const refreshDiagnostics = useCallback(async (): Promise<UiDiagnosticsPayload | null> => {
        setLoading(true);
        setCopyStatus(null);
        try {
            const payload = await collectUiDiagnosticsPayload();
            setDiagnostics(payload);
            return payload;
        } catch (error) {
            const fallback = buildUiDiagnosticsPayload({
                surfaceLabel: 'Diagnostics unavailable',
                origin: window.location.origin,
                href: window.location.href,
                routerBasename: window.__BMS_ROUTER_BASENAME__ ?? import.meta.env.BASE_URL ?? '/',
                viteMode: import.meta.env.MODE || 'unknown',
                viteBaseUrl: import.meta.env.BASE_URL || '/',
                apiHealth: `diagnostics error (${error instanceof Error ? error.message : String(error)})`,
                frontendBuildRevision: buildIdentity.revision,
            });
            setDiagnostics(fallback);
            return fallback;
        } finally {
            setLoading(false);
        }
    }, []);

    useEffect(() => {
        if (!isOpen || diagnostics || loading) {
            return;
        }
        void refreshDiagnostics();
    }, [diagnostics, isOpen, loading, refreshDiagnostics]);

    useEffect(() => {
        if (!isOpen) {
            return;
        }
        let cancelled = false;
        setTailnetStatusLoading(true);
        void readTailnetEnvironmentStatus()
            .then((status) => {
                if (!cancelled) {
                    setTailnetEnvironment(status);
                }
            })
            .catch((error) => {
                if (!cancelled) {
                    setTailnetEnvironment(null);
                    setRuntimeMessage(`Tailnet environment status failed: ${error instanceof Error ? error.message : String(error)}`);
                }
            })
            .finally(() => {
                if (!cancelled) {
                    setTailnetStatusLoading(false);
                }
            });
        return () => {
            cancelled = true;
        };
    }, [isOpen]);

    const handleCopyDiagnostics = async () => {
        const payload = diagnostics ?? await refreshDiagnostics();
        if (!payload) {
            return;
        }
        await navigator.clipboard.writeText(payload.text);
        setCopyStatus('Copied diagnostics');
    };

    const handleStartRuntimeTarget = async (target: 'dev' | 'prod' | 'both') => {
        setRuntimeAction(`start-${target}`);
        setRuntimeMessage(null);
        try {
            await startRuntimeTarget(target);
            setRuntimeMessage(`Started runtime target: ${target}`);
        } catch (error) {
            setRuntimeMessage(`Runtime start failed: ${error instanceof Error ? error.message : String(error)}`);
        } finally {
            setRuntimeAction(null);
        }
    };

    const handleSwitchRuntime = async (targetMode: RuntimeMode) => {
        setRuntimeAction(`switch-${targetMode}`);
        setRuntimeMessage(null);
        try {
            if (tailnetEnvironment || resolveConfiguredTailnetOrigin(window.__BMS_API_BASE_URL__)) {
                const environment = targetMode === 'dev' ? 'development' : 'production';
                await selectTailnetRuntimeEnvironment(targetMode);
                setTailnetEnvironment({ ...tailnetEnvironment, selected_environment: environment });
                setRuntimeMessage(`Selected Tailnet environment: ${environment}`);
                window.location.assign(new URL('/', window.location.origin).toString());
                return;
            }
            const desktopBridge = getDesktopShellBridge();
            if (
                !isTailnetHostname(window.location.hostname)
                && typeof desktopBridge?.switchRuntime === 'function'
            ) {
                await desktopBridge.switchRuntime(targetMode);
                setRuntimeMessage(`Switched desktop runtime to ${targetMode === 'dev' ? 'development' : 'production'}`);
                setRuntimeAction(null);
                return;
            }
            const payload = diagnostics ?? await collectUiDiagnosticsPayload();
            const routerBasename = payload?.fields['Shell router basename']
                ?? payload?.fields['Router basename']
                ?? window.__BMS_ROUTER_BASENAME__
                ?? import.meta.env.BASE_URL
                ?? '/';
            if (!isLoopbackHostname(window.location.hostname)) {
                const targets = buildTailnetRuntimeSwitchTargets({
                    origin: window.location.origin,
                    currentPathname: window.location.pathname,
                    currentSearch: window.location.search,
                    currentHash: window.location.hash,
                    currentRouterBasename: routerBasename,
                });
                await selectTailnetRuntimeEnvironment(targetMode);
                window.location.assign(targetMode === 'dev' ? targets.dev.url : targets.stable.url);
                return;
            }

            const ports = await readRuntimePortSettings().catch(() => ({} as RuntimePortSettings));
            const targets = buildRuntimeSwitchTargets({
                ports,
                currentPathname: window.location.pathname,
                currentSearch: window.location.search,
                currentHash: window.location.hash,
                currentRouterBasename: routerBasename,
            });
            window.location.assign(targetMode === 'dev' ? targets.dev.url : targets.stable.url);
        } catch (error) {
            setRuntimeMessage(`Runtime switch failed: ${error instanceof Error ? error.message : String(error)}`);
            setRuntimeAction(null);
        }
    };

    const desktopBridge = getDesktopShellBridge();
    const inTauriShell = isTauriDesktopShell();
    const isOnTailnet = Boolean(
        tailnetEnvironment
        || resolveConfiguredTailnetOrigin(window.__BMS_API_BASE_URL__)
        || isTailnetHostname(window.location.hostname),
    );
    const showDesktopLauncher = !inTauriShell
        && isLoopbackHostname(window.location.hostname)
        && !window.cordova
        && !isOnTailnet;
    const showDesktopSection = inTauriShell || showDesktopLauncher;
    const currentRuntimeMode = resolveCurrentRuntimeMode(diagnostics);

    const handleDesktopAction = async (actionId: string, run: () => Promise<string>) => {
        setDesktopAction(actionId);
        setDesktopMessage(null);
        try {
            const message = await run();
            setDesktopMessage({ tone: 'info', text: message });
        } catch (error) {
            setDesktopMessage({
                tone: 'error',
                text: error instanceof Error ? error.message : String(error),
            });
        } finally {
            setDesktopAction(null);
        }
    };

    return (
        <div className="relative shrink-0">
            <button
                type="button"
                onClick={() => {
                    setIsOpen(!isOpen);
                    setCopyStatus(null);
                    setDesktopMessage(null);
                }}
                className="flex items-center gap-2 px-3 py-1.5 rounded-lg text-xs font-semibold uppercase tracking-wider transition-all border bg-emerald-950/40 text-emerald-200 border-emerald-700/70 hover:border-emerald-400 hover:bg-emerald-900/50"
                title="Diagnostics"
            >
                <span aria-hidden="true">ⓘ</span>
                <span>Diagnostics</span>
            </button>

            {isOpen && (
                <>
                    <div
                        className="fixed inset-0 z-40"
                        data-bms-drag-scroll-ignore="true"
                        onClick={() => setIsOpen(false)}
                    />
                    <div
                        className="absolute left-0 top-full mt-2 w-[26rem] max-w-[calc(100vw-1rem)] max-h-[calc(100vh-5rem)] overflow-y-auto bg-slate-900 border border-emerald-700/60 rounded-lg shadow-xl z-50 p-3 space-y-3"
                        data-bms-drag-scroll-ignore="true"
                    >
                        <div className="flex items-center justify-between gap-3 border-b border-slate-700 pb-2">
                            <div>
                                <p className="text-xs font-semibold text-emerald-300 uppercase tracking-wider">Diagnostics</p>
                                <p className="text-[11px] text-slate-400">Surface + API</p>
                            </div>
                            <Button
                                variant="outline"
                                size="xs"
                                onClick={() => void refreshDiagnostics()}
                                disabled={loading}
                                className="h-auto px-2 py-1 border-slate-600 text-[11px] text-slate-200 hover:bg-slate-800"
                            >
                                {loading ? 'Refreshing…' : 'Refresh'}
                            </Button>
                        </div>

                        <pre className="max-h-80 overflow-auto whitespace-pre-wrap rounded bg-slate-950/70 p-3 text-[11px] leading-relaxed text-slate-200 border border-slate-800">
                            {diagnostics?.text ?? (loading ? 'Collecting diagnostics…' : 'Open diagnostics to collect surface details.')}
                        </pre>

                        <div className="rounded-lg border border-slate-700 bg-slate-950/40 p-3 space-y-2">
                            <div className="flex items-center justify-between gap-3">
                                <div>
                                    <p className="text-xs font-semibold text-slate-200">
                                        {tailnetEnvironment ? 'Tailnet environment' : 'Runtime channel'}
                                    </p>
                                    <p className="text-[11px] text-slate-400">
                                        {tailnetStatusLoading
                                            ? 'Checking global selector…'
                                            : tailnetEnvironment
                                                ? `Selected: ${tailnetEnvironment.selected_environment}`
                                                : 'Local runtime switch + start'}
                                    </p>
                                </div>
                                {!tailnetEnvironment && !tailnetStatusLoading && (
                                    <Button
                                        variant="outline"
                                        size="xs"
                                        onClick={() => void handleStartRuntimeTarget('both')}
                                        disabled={runtimeAction !== null}
                                        className="h-auto px-2 py-1 border-slate-600 text-[11px] text-slate-200 hover:bg-slate-800"
                                    >
                                        {runtimeAction === 'start-both' ? 'Starting…' : 'Start Dev + Stable'}
                                    </Button>
                                )}
                            </div>
                            <div className="flex flex-wrap gap-2">
                                <Button
                                    size="sm"
                                    onClick={() => void handleSwitchRuntime('dev')}
                                    disabled={runtimeAction !== null || tailnetStatusLoading || tailnetEnvironment?.selected_environment === 'development'}
                                    className="h-auto px-3 py-1.5 rounded-lg border-transparent bg-sky-700 text-white hover:bg-sky-600"
                                >
                                    {runtimeAction === 'switch-dev' ? 'Switching…' : 'Switch to Development'}
                                </Button>
                                <Button
                                    size="sm"
                                    onClick={() => void handleSwitchRuntime('container')}
                                    disabled={runtimeAction !== null || tailnetStatusLoading || tailnetEnvironment?.selected_environment === 'production'}
                                    className="h-auto px-3 py-1.5 rounded-lg border-transparent bg-indigo-700 text-white hover:bg-indigo-600"
                                >
                                    {runtimeAction === 'switch-container' ? 'Switching…' : 'Switch to Production'}
                                </Button>
                            </div>
                            {runtimeMessage && <p className="text-[11px] text-slate-300">{runtimeMessage}</p>}
                        </div>

                        {showDesktopSection && (
                            <div
                                className="rounded-lg border border-slate-700 bg-slate-950/40 p-3 space-y-2"
                                data-bms-desktop-shell-section="true"
                            >
                                <div className="flex items-center justify-between gap-3">
                                    <div>
                                        <p className="text-xs font-semibold text-slate-200">
                                            Desktop App (Tauri v2)
                                        </p>
                                        <p className="text-[11px] text-slate-400">
                                            {inTauriShell
                                                ? 'Native desktop shell actions'
                                                : 'Open this workspace in the native desktop shell'}
                                        </p>
                                    </div>
                                    {inTauriShell && (
                                        <span className="inline-flex items-center rounded-full border border-emerald-600/60 bg-emerald-950/70 px-2 py-0.5 text-[10px] font-semibold text-emerald-300 whitespace-nowrap">
                                            Active · Tauri v2
                                        </span>
                                    )}
                                </div>

                                {inTauriShell ? (
                                    <div className="grid grid-cols-2 gap-1.5">
                                        <Button
                                            variant="outline"
                                            size="xs"
                                            disabled={desktopAction !== null}
                                            onClick={() => void handleDesktopAction('control-panel', async () => {
                                                if (!desktopBridge) {
                                                    throw new Error('Desktop shell bridge unavailable');
                                                }
                                                await desktopBridge.openControlPanel(currentRuntimeMode);
                                                return 'Opened Control Panel';
                                            })}
                                            className="h-auto px-2 py-1 border-slate-600 text-[11px] text-slate-200 hover:bg-slate-800"
                                        >
                                            {desktopAction === 'control-panel' ? 'Opening…' : 'Control Panel'}
                                        </Button>
                                        <Button
                                            variant="outline"
                                            size="xs"
                                            disabled={desktopAction !== null}
                                            onClick={() => void handleDesktopAction('open-browser', async () => {
                                                if (!desktopBridge) {
                                                    throw new Error('Desktop shell bridge unavailable');
                                                }
                                                const href = window.location.protocol === 'http:' || window.location.protocol === 'https:'
                                                    ? window.location.href
                                                    : undefined;
                                                const opened = await desktopBridge.openInBrowser(href);
                                                return opened ? `Opened in browser: ${opened}` : 'Opened in browser';
                                            })}
                                            className="h-auto px-2 py-1 border-slate-600 text-[11px] text-slate-200 hover:bg-slate-800"
                                        >
                                            {desktopAction === 'open-browser' ? 'Opening…' : 'Open in Browser'}
                                        </Button>
                                        <Button
                                            variant="outline"
                                            size="xs"
                                            disabled={desktopAction !== null}
                                            onClick={() => void handleDesktopAction('results-dir', async () => {
                                                if (!desktopBridge) {
                                                    throw new Error('Desktop shell bridge unavailable');
                                                }
                                                const dir = await desktopBridge.openResultsDir();
                                                return dir ? `Opened results folder: ${dir}` : 'Opened results folder';
                                            })}
                                            className="h-auto px-2 py-1 border-slate-600 text-[11px] text-slate-200 hover:bg-slate-800"
                                        >
                                            {desktopAction === 'results-dir' ? 'Opening…' : 'Results Folder'}
                                        </Button>
                                        <Button
                                            variant="outline"
                                            size="xs"
                                            disabled={desktopAction !== null}
                                            onClick={() => void handleDesktopAction('logs-dir', async () => {
                                                if (!desktopBridge) {
                                                    throw new Error('Desktop shell bridge unavailable');
                                                }
                                                const dir = await desktopBridge.openLogsDir();
                                                return dir ? `Opened logs folder: ${dir}` : 'Opened logs folder';
                                            })}
                                            className="h-auto px-2 py-1 border-slate-600 text-[11px] text-slate-200 hover:bg-slate-800"
                                        >
                                            {desktopAction === 'logs-dir' ? 'Opening…' : 'Logs Folder'}
                                        </Button>
                                        {typeof desktopBridge?.openDownloadsDir === 'function' && (
                                            <Button
                                                variant="outline"
                                                size="xs"
                                                disabled={desktopAction !== null}
                                                onClick={() => void handleDesktopAction('downloads-dir', async () => {
                                                    if (typeof desktopBridge?.openDownloadsDir !== 'function') {
                                                        throw new Error('Desktop shell downloads action unavailable');
                                                    }
                                                    const dir = await desktopBridge.openDownloadsDir();
                                                    return dir ? `Opened downloads folder: ${dir}` : 'Opened downloads folder';
                                                })}
                                                className="h-auto px-2 py-1 border-slate-600 text-[11px] text-slate-200 hover:bg-slate-800"
                                            >
                                                {desktopAction === 'downloads-dir' ? 'Opening…' : 'Downloads'}
                                            </Button>
                                        )}
                                    </div>
                                ) : (
                                    <div className="flex flex-wrap gap-2">
                                        <Button
                                            size="sm"
                                            disabled={desktopAction !== null}
                                            onClick={() => void handleDesktopAction('launch-desktop', async () => {
                                                const result = await launchDesktopAppViaApi({
                                                    runtime: currentRuntimeMode,
                                                    url: window.location.href,
                                                });
                                                if (typeof result.message === 'string' && result.message.trim()) {
                                                    return result.message.trim();
                                                }
                                                return `Launched Desktop App (${currentRuntimeMode === 'dev' ? 'development' : 'production'})`;
                                            })}
                                            className="h-auto px-3 py-1.5 rounded-lg border-transparent bg-emerald-700 text-white hover:bg-emerald-600"
                                        >
                                            {desktopAction === 'launch-desktop' ? 'Launching…' : 'Launch Desktop App'}
                                        </Button>
                                    </div>
                                )}

                                {desktopMessage && (
                                    <p
                                        role="status"
                                        className={desktopMessage.tone === 'error'
                                            ? 'text-[11px] text-amber-300'
                                            : 'text-[11px] text-emerald-300'}
                                    >
                                        {desktopMessage.text}
                                    </p>
                                )}
                            </div>
                        )}

                        <div className="flex items-center justify-between gap-3">
                            <Button
                                size="sm"
                                onClick={() => void handleCopyDiagnostics()}
                                className="h-auto px-3 py-1.5 rounded-lg border-transparent bg-emerald-700 text-white hover:bg-emerald-600"
                            >
                                Copy diagnostics
                            </Button>
                            {copyStatus && <span className="text-[11px] text-emerald-300">{copyStatus}</span>}
                        </div>
                    </div>
                </>
            )}
        </div>
    );
}
