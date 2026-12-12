import type { RuntimeMode } from './runtimeSwitch';
import type { UiShellContext } from './uiDiagnostics';

export const LAUNCH_DESKTOP_APP_ENDPOINT = '/api/system/launch-desktop-app';
export const DESKTOP_APP_STATUS_ENDPOINT = '/api/system/desktop-app/status';
export const DESKTOP_APP_BUILD_HINT = './start_ui.sh desktop-build';

export interface DesktopPathFilter {
  name: string;
  extensions: string[];
}

export interface PickLocalPathsOptions {
  directory?: boolean;
  multiple?: boolean;
  title?: string;
  defaultPath?: string;
  filters?: DesktopPathFilter[];
}

export type DesktopRuntimeTarget = 'dev' | 'prod' | 'both';

export interface BioModStackDesktopBridge {
  readonly shell: 'tauri-v2';
  getShellContext(): Promise<UiShellContext>;
  switchRuntime(runtimeMode: RuntimeMode): Promise<UiShellContext>;
  startRuntimeTarget(target: DesktopRuntimeTarget): Promise<{ ok: boolean; message?: string }>;
  serviceStatus(runtimeMode?: RuntimeMode): Promise<Record<string, unknown>>;
  serviceAction(action: string, runtimeMode?: RuntimeMode): Promise<{ ok: boolean; message: string }>;
  toolsStatus(): Promise<unknown>;
  runBackup(action: 'backup' | 'verify'): Promise<{ ok: boolean; message: string }>;
  openControlPanel(runtimeMode?: RuntimeMode): Promise<void>;
  openInBrowser(url?: string): Promise<string>;
  openResultsDir(): Promise<string>;
  openLogsDir(): Promise<string>;
  openDownloadsDir?: () => Promise<string>;
  revealPath(path: string): Promise<string>;
  pickLocalPaths(options?: PickLocalPathsOptions): Promise<string[]>;
  notify(title: string, body: string): Promise<void>;
  setZoom(factor: number): Promise<number>;
  getZoom(): Promise<number>;
  recordRoute?: (route: string) => Promise<void>;
  toggleFindBar?: () => void;
}

export interface DesktopAppLaunchOptions {
  runtime?: RuntimeMode;
  url?: string;
}

export interface DesktopAppLaunchResponse {
  launched?: boolean;
  ok?: boolean;
  pid?: number;
  binary_path?: string;
  runtime?: string;
  runtime_mode?: string | null;
  shell?: string;
  url?: string;
  message?: string;
  [key: string]: unknown;
}

export interface DesktopAppStatus {
  available: boolean;
  installed?: boolean;
  binary_path?: string | null;
  build_command?: string;
  shell?: string;
  detail?: string;
  [key: string]: unknown;
}

export class DesktopAppApiError extends Error {
  readonly status: number;
  readonly detail?: string;

  constructor(message: string, status: number, detail?: string) {
    super(message);
    this.name = 'DesktopAppApiError';
    this.status = status;
    this.detail = detail;
  }
}

declare global {
  interface Window {
    biomodstack?: BioModStackDesktopBridge;
  }
}

type DesktopWindowLike = {
  biomodstack?: unknown;
};

type FetchLike = typeof fetch;

function extractErrorDetail(body: unknown): string | undefined {
  if (!body || typeof body !== 'object') {
    return undefined;
  }
  const record = body as Record<string, unknown>;
  const rawDetail = record.detail ?? record.message;
  if (typeof rawDetail === 'string' && rawDetail.trim()) {
    return rawDetail.trim();
  }
  if (rawDetail && typeof rawDetail === 'object') {
    const nested = rawDetail as Record<string, unknown>;
    const message = typeof nested.message === 'string' ? nested.message.trim() : '';
    const hint = typeof nested.hint === 'string' ? nested.hint.trim() : '';
    if (message && hint) {
      return `${message} (${hint})`;
    }
    if (message) {
      return message;
    }
    if (hint) {
      return hint;
    }
  }
  return undefined;
}

export function getDesktopShellBridge(
  targetWindow: DesktopWindowLike | undefined = typeof window === 'undefined' ? undefined : window,
): BioModStackDesktopBridge | null {
  const candidate = targetWindow?.biomodstack;
  if (!candidate || typeof candidate !== 'object') {
    return null;
  }
  const bridge = candidate as Partial<BioModStackDesktopBridge>;
  if (bridge.shell !== 'tauri-v2') {
    return null;
  }
  return bridge as BioModStackDesktopBridge;
}

export function isTauriDesktopShell(
  targetWindow: DesktopWindowLike | undefined = typeof window === 'undefined' ? undefined : window,
): boolean {
  return getDesktopShellBridge(targetWindow) !== null;
}

export async function notifyDesktopIfAvailable(
  title: string,
  body: string,
  targetWindow: DesktopWindowLike | undefined = typeof window === 'undefined' ? undefined : window,
): Promise<boolean> {
  const bridge = getDesktopShellBridge(targetWindow);
  if (!bridge || typeof bridge.notify !== 'function') {
    return false;
  }
  try {
    await bridge.notify(title, body);
    return true;
  } catch {
    return false;
  }
}

export async function launchDesktopAppViaApi(
  options: DesktopAppLaunchOptions = {},
  fetchImpl: FetchLike = fetch,
): Promise<DesktopAppLaunchResponse> {
  const payload: DesktopAppLaunchOptions = {};
  if (options.runtime) {
    payload.runtime = options.runtime;
  }
  if (options.url) {
    payload.url = options.url;
  }

  const response = await fetchImpl(LAUNCH_DESKTOP_APP_ENDPOINT, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(payload),
  });
  const body = await response.json().catch(() => null) as Record<string, unknown> | null;

  if (!response.ok) {
    const detail = extractErrorDetail(body);
    if (response.status === 409) {
      const hasCliHint = Boolean(detail && detail.includes('./start_ui.sh'));
      const message = detail
        ? (hasCliHint ? detail : `${detail} Build it with: ${DESKTOP_APP_BUILD_HINT}`)
        : `Desktop app binary is not built yet. Build it with: ${DESKTOP_APP_BUILD_HINT}`;
      throw new DesktopAppApiError(message, response.status, detail);
    }
    throw new DesktopAppApiError(
      detail || `Desktop app launch failed (${response.status})`,
      response.status,
      detail,
    );
  }

  return (body ?? { launched: true }) as DesktopAppLaunchResponse;
}

export async function readDesktopAppStatusViaApi(
  fetchImpl: FetchLike = fetch,
): Promise<DesktopAppStatus | null> {
  const response = await fetchImpl(DESKTOP_APP_STATUS_ENDPOINT, { cache: 'no-store' });
  if (response.status === 403 || response.status === 404) {
    return null;
  }
  const body = await response.json().catch(() => null) as Record<string, unknown> | null;
  if (!response.ok) {
    const detail = extractErrorDetail(body);
    throw new DesktopAppApiError(
      detail || `Desktop app status failed (${response.status})`,
      response.status,
      detail,
    );
  }
  const available = typeof body?.available === 'boolean'
    ? body.available
    : Boolean(body?.installed ?? body?.built ?? body?.binary_path);
  return {
    ...(body ?? {}),
    available,
  } as DesktopAppStatus;
}
