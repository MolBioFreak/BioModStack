import { act } from 'react';
import { createRoot, type Root } from 'react-dom/client';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import {
    MOBILE_SHELL_HOST_EVENT,
    MOBILE_SHELL_OPEN_PREFLIGHT_EVENT,
    MOBILE_SHELL_PROBE_EVENT,
    MOBILE_SHELL_SETTINGS_DOCKED_EVENT,
    useMobileShellHostControls,
} from '../mobileShellHost';

function HostProbeHarness() {
    const { hasHostPreflightSettings, openHostPreflightSettings } = useMobileShellHostControls();
    return hasHostPreflightSettings ? (
        <button type="button" onClick={openHostPreflightSettings}>App Settings</button>
    ) : (
        <span>No shell host</span>
    );
}

describe('useMobileShellHostControls', () => {
    const originalParentDescriptor = Object.getOwnPropertyDescriptor(window, 'parent');
    let container: HTMLDivElement | null = null;
    let root: Root | null = null;

    beforeEach(() => {
        (globalThis as unknown as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true;
        container = document.createElement('div');
        document.body.appendChild(container);
        root = createRoot(container);
    });

    afterEach(() => {
        if (root) {
            act(() => {
                root?.unmount();
            });
            root = null;
        }
        container?.remove();
        container = null;
        if (originalParentDescriptor) {
            Object.defineProperty(window, 'parent', originalParentDescriptor);
        }
        vi.restoreAllMocks();
    });

    it('docks mobile preflight settings only for allowed shell origins and forwards open requests', () => {
        const postMessage = vi.fn();
        const fakeParent = { postMessage } as unknown as Window;
        Object.defineProperty(window, 'parent', { value: fakeParent, configurable: true });

        act(() => {
            root?.render(<HostProbeHarness />);
        });
        expect(container?.textContent).toContain('No shell host');
        expect(postMessage).toHaveBeenCalledWith({ type: MOBILE_SHELL_PROBE_EVENT }, 'https://tauri.localhost');

        act(() => {
            window.dispatchEvent(new MessageEvent('message', {
                origin: 'https://evil.example',
                source: fakeParent,
                data: { type: MOBILE_SHELL_HOST_EVENT, capabilities: ['preflight-settings'] },
            }));
        });
        expect(container?.querySelector('button')).toBeNull();

        act(() => {
            window.dispatchEvent(new MessageEvent('message', {
                origin: 'https://tauri.localhost',
                source: fakeParent,
                data: { type: MOBILE_SHELL_HOST_EVENT, capabilities: ['preflight-settings'] },
            }));
        });
        expect(postMessage).toHaveBeenCalledWith({ type: MOBILE_SHELL_SETTINGS_DOCKED_EVENT }, 'https://tauri.localhost');
        const btn = container?.querySelector('button');
        expect(btn?.textContent).toBe('App Settings');
        act(() => {
            btn?.click();
        });
        expect(postMessage).toHaveBeenCalledWith({ type: MOBILE_SHELL_OPEN_PREFLIGHT_EVENT }, 'https://tauri.localhost');
    });
});
