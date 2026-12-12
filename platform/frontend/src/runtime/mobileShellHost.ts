import { useEffect, useState } from 'react';

const ALLOWED_MOBILE_SHELL_ORIGINS = new Set([
    'https://tauri.localhost',
    'http://tauri.localhost',
    'https://localhost',
    'http://localhost',
    'capacitor://localhost',
]);

export const MOBILE_SHELL_HOST_EVENT = 'bms:mobile-shell-host';
export const MOBILE_SHELL_PROBE_EVENT = 'bms:mobile-shell-probe';
export const MOBILE_SHELL_SETTINGS_DOCKED_EVENT = 'bms:mobile-shell-settings-docked';
export const MOBILE_SHELL_OPEN_PREFLIGHT_EVENT = 'bms:open-mobile-preflight';

export function isAllowedMobileShellOrigin(origin: string): boolean {
    return ALLOWED_MOBILE_SHELL_ORIGINS.has(origin);
}

function candidateShellOrigins(): string[] {
    if (typeof document !== 'undefined' && document.referrer) {
        try {
            const refOrigin = new URL(document.referrer).origin;
            if (isAllowedMobileShellOrigin(refOrigin)) {
                return [refOrigin];
            }
        } catch {
            // Fall back to known shell origins.
        }
    }
    return ['https://tauri.localhost', 'https://localhost', 'http://tauri.localhost', 'http://localhost'];
}

export function useMobileShellHostControls(): {
    hasHostPreflightSettings: boolean;
    openHostPreflightSettings: () => void;
} {
    const [hostOrigin, setHostOrigin] = useState<string | null>(null);

    useEffect(() => {
        if (typeof window === 'undefined' || !window.parent || window.parent === window) {
            return;
        }
        const onMessage = (event: MessageEvent) => {
            if (event.source !== window.parent || !isAllowedMobileShellOrigin(event.origin)) {
                return;
            }
            const payload = event.data as { type?: unknown; capabilities?: unknown } | null;
            if (!payload || payload.type !== MOBILE_SHELL_HOST_EVENT) {
                return;
            }
            const caps = Array.isArray(payload.capabilities) ? payload.capabilities : [];
            if (!caps.includes('preflight-settings')) {
                return;
            }
            setHostOrigin(event.origin);
            try {
                window.parent.postMessage({ type: MOBILE_SHELL_SETTINGS_DOCKED_EVENT }, event.origin);
            } catch {
                // Ignore postMessage failure if parent navigated away.
            }
        };
        window.addEventListener('message', onMessage);
        for (const origin of candidateShellOrigins()) {
            try {
                window.parent.postMessage({ type: MOBILE_SHELL_PROBE_EVENT }, origin);
            } catch {
                // Ignore non-matching origins.
            }
        }
        return () => window.removeEventListener('message', onMessage);
    }, []);

    const openHostPreflightSettings = () => {
        if (!hostOrigin || typeof window === 'undefined' || !window.parent || window.parent === window) {
            return;
        }
        try {
            window.parent.postMessage({ type: MOBILE_SHELL_OPEN_PREFLIGHT_EVENT }, hostOrigin);
        } catch {
            // Ignore postMessage failure.
        }
    };

    return {
        hasHostPreflightSettings: hostOrigin !== null,
        openHostPreflightSettings,
    };
}
