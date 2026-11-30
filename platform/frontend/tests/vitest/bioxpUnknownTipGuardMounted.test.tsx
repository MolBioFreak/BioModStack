import React, { act } from 'react';
import { createRoot, type Root } from 'react-dom/client';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

const state = vi.hoisted(() => ({
    runs: 0,
    compiled: [] as unknown[],
    invalidated: [] as unknown[],
    postHandler: null as null | ((url: string, body: unknown) => Promise<{ data: unknown }>),
}));
vi.mock('../../src/lib/bioxpImmediateRun', () => ({
    compileImmediate: async (name: string, steps: unknown[]) => { state.compiled.push({ name, steps }); return {}; },
    useBioXpImmediateRun: () => ({ enabled: true, pending: false, error: null, job: null,
        run: async (build: () => Promise<unknown>) => { state.runs += 1; await build(); } }),
}));
const posts = vi.hoisted(() => [] as Array<[string, unknown]>);
vi.mock('../../src/lib/api', () => ({
    api: {
        post: async (url: string, body: unknown) => {
            posts.push([url, body]);
            if (state.postHandler) return state.postHandler(url, body);
            return { data: { ok: true } };
        },
    },
}));
vi.mock('@tanstack/react-query', () => ({
    useQueryClient: () => ({
        invalidateQueries: (arg: unknown) => { state.invalidated.push(arg); },
    }),
}));
vi.mock('../../src/lib/bioxpClient', async (importOriginal) => ({
    ...(await importOriginal<typeof import('../../src/lib/bioxpClient')>()),
    bioXpErrorText: (e: unknown) => (e instanceof Error ? e.message : String(e)),
}));
import { confirmBioXpTipRemoval, reinitializeBioXpPipettes } from '../../src/lib/bioxpClient';
import { BioXpUnknownTipGuard, loadedTipChannels, unknownTipsLoaded } from '../../src/components/BioXpUnknownTipGuard';

const pipettes = (tip_type: number, loaded: boolean | number[]) => ({
    tip_type,
    channels: [0, 1, 2, 3].map(channel => ({
        channel,
        software_tip_loaded: Array.isArray(loaded) ? loaded.includes(channel) : loaded,
    })),
}) as any;
let root: Root; let container: HTMLDivElement;
beforeEach(() => {
    state.runs = 0;
    state.compiled = [];
    state.invalidated = [];
    state.postHandler = null;
    posts.length = 0;
    localStorage.clear();
    container = document.createElement('div');
    document.body.appendChild(container);
    root = createRoot(container);
});
afterEach(() => { act(() => root.unmount()); container.remove(); });

describe('unknown tip guard', () => {
    it('detects only loaded tips with an unknown type', () => {
        expect(unknownTipsLoaded(pipettes(201, true))).toBe(true);
        expect(unknownTipsLoaded(pipettes(201, false))).toBe(false);
        expect(unknownTipsLoaded(pipettes(10, true))).toBe(false);
        expect(loadedTipChannels(pipettes(50, [0, 2]))).toEqual([0, 2]);
        expect(loadedTipChannels(pipettes(50, false))).toEqual([]);
    });
    it('offers Eject to waste, which moves to the bin then ejects all channels', async () => {
        await act(async () => root.render(<BioXpUnknownTipGuard generation={3} connected pipettes={pipettes(201, true)} />));
        expect(container.textContent).toContain('type is unknown');
        const button = [...container.querySelectorAll('button')].find(b => b.textContent === 'Eject to waste')!;
        await act(async () => button.click());
        expect(state.runs).toBe(1);
        expect(JSON.stringify(state.compiled[0])).toContain('"action":"tip_eject"');
    });
    it('auto mode ejects once only when the option is on', async () => {
        await act(async () => root.render(<BioXpUnknownTipGuard mode="auto" generation={3} connected pipettes={pipettes(201, true)} />));
        expect(state.runs).toBe(0);
        localStorage.setItem('bioxp.unknownTips.autoEject', 'on');
        await act(async () => { window.dispatchEvent(new Event('bioxp-auto-eject')); });
        await act(async () => root.render(<BioXpUnknownTipGuard mode="auto" generation={3} connected pipettes={pipettes(201, true)} />));
        expect(state.runs).toBe(1);
    });
    it('Set tips records the tips on the guns without moving', async () => {
        await act(async () => root.render(<BioXpUnknownTipGuard generation={3} connected pipettes={pipettes(201, true)} />));
        const select = container.querySelector('select[aria-label="Tips on the guns"]') as HTMLSelectElement;
        await act(async () => { select.value = '50'; select.dispatchEvent(new Event('change', { bubbles: true })); });
        const button = [...container.querySelectorAll('button')].find(b => b.textContent === 'Set tips')!;
        await act(async () => button.click());
        expect(posts.at(-1)).toEqual(['/api/bioxp/loaded-tip-type', { expected_connection_generation: 3, tip_type: 50, used: true }]);
        expect(state.runs).toBe(0);
        expect(container.textContent).toContain('Recorded 50 µL used tips');
    });
    it('Confirm manual removal sends loaded channels for unknown tips, shows status, and invalidates bioxp queries', async () => {
        state.postHandler = async () => ({
            data: { ok: true, channels_requested: [0, 2], reconciled_empty_channels: [0], still_loaded_channels: [2] },
        });
        await act(async () => root.render(<BioXpUnknownTipGuard generation={7} connected pipettes={pipettes(201, [0, 2])} />));
        const button = [...container.querySelectorAll('button')].find(b => b.textContent === 'Confirm manual removal')!;
        expect(button).toBeDefined();
        expect(button.disabled).toBe(false);
        await act(async () => button.click());
        expect(posts).toEqual([['/api/bioxp/confirm-tip-removal', { expected_connection_generation: 7, channels: [0, 2] }]]);
        expect(state.runs).toBe(0);
        expect(state.invalidated).toContainEqual({ queryKey: ['bioxp'] });
        expect(container.querySelector('[role="status"]')?.textContent).toContain('Confirmed removal on P1; tip still detected on P3.');
    });
    it('surfaces Confirm manual removal for known loaded tips and stays hidden when no tips are loaded', async () => {
        await act(async () => root.render(<BioXpUnknownTipGuard generation={4} connected pipettes={pipettes(50, false)} />));
        expect([...container.querySelectorAll('button')].find(b => b.textContent === 'Confirm manual removal')).toBeUndefined();

        state.postHandler = async () => ({
            data: { ok: true, channels_requested: [1, 3], reconciled_empty_channels: [1, 3], still_loaded_channels: [] },
        });
        await act(async () => root.render(<BioXpUnknownTipGuard generation={4} connected pipettes={pipettes(50, [1, 3])} />));
        expect(container.textContent).not.toContain('type is unknown');
        const button = [...container.querySelectorAll('button')].find(b => b.textContent === 'Confirm manual removal')!;
        expect(button).toBeDefined();
        await act(async () => button.click());
        expect(posts).toEqual([['/api/bioxp/confirm-tip-removal', { expected_connection_generation: 4, channels: [1, 3] }]]);
        expect(state.invalidated).toContainEqual({ queryKey: ['bioxp'] });
        expect(container.querySelector('[role="status"]')?.textContent).toContain('Confirmed manual tip removal on P2, P4.');
    });
    it('disables Confirm manual removal while pending or disconnected and surfaces errors', async () => {
        await act(async () => root.render(<BioXpUnknownTipGuard generation={5} connected={false} pipettes={pipettes(10, true)} />));
        const disconnectedBtn = [...container.querySelectorAll('button')].find(b => b.textContent === 'Confirm manual removal')!;
        expect(disconnectedBtn.disabled).toBe(true);

        let resolvePost!: (value: { data: unknown }) => void;
        state.postHandler = () => new Promise(resolve => { resolvePost = resolve; });
        await act(async () => root.render(<BioXpUnknownTipGuard generation={5} connected pipettes={pipettes(10, true)} />));
        const button = [...container.querySelectorAll('button')].find(b => b.textContent === 'Confirm manual removal')!;
        await act(async () => { button.click(); });
        expect(button.disabled).toBe(true);
        expect(button.textContent).toBe('Confirming…');
        await act(async () => { button.click(); });
        expect(posts).toHaveLength(1);
        await act(async () => { resolvePost({ data: { ok: true } }); await Promise.resolve(); });
        expect(button.disabled).toBe(false);
        expect(button.textContent).toBe('Confirm manual removal');
        expect(container.querySelector('[role="status"]')?.textContent).toContain('Confirmed manual tip removal.');

        state.invalidated = [];
        state.postHandler = async () => { throw new Error('tip_query_invalid'); };
        await act(async () => button.click());
        expect(container.querySelector('[role="alert"]')?.textContent).toContain('tip_query_invalid');
        expect(state.invalidated).toEqual([]);
    });
    it('confirmBioXpTipRemoval falls back to [0, 1, 2, 3] when no valid channels are supplied', async () => {
        await confirmBioXpTipRemoval({ expected_connection_generation: 9, channels: [] });
        expect(posts.at(-1)).toEqual(['/api/bioxp/confirm-tip-removal', { expected_connection_generation: 9, channels: [0, 1, 2, 3] }]);
    });
    it('reinitializeBioXpPipettes posts expected_connection_generation to /api/bioxp/pipette/reinitialize', async () => {
        const result = await reinitializeBioXpPipettes({ expected_connection_generation: 12 });
        expect(result).toEqual({ ok: true });
        expect(posts.at(-1)).toEqual(['/api/bioxp/pipette/reinitialize', { expected_connection_generation: 12 }]);
    });
});
