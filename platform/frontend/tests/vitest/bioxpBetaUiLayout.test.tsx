// @vitest-environment jsdom
import './setup';
import React, { act, useEffect } from 'react';
import { createRoot, type Root } from 'react-dom/client';
import { MemoryRouter, useLocation } from 'react-router-dom';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { AxiosError } from 'axios';
import { webcrypto } from 'node:crypto';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { api } from '../../src/lib/api';
import { BioXpCockpit } from '../../src/components/BioXpCockpit';
import { BioXpStatusStrip } from '../../src/components/BioXpStatusStrip';
import { BioXpMethodsWorkspace } from '../../src/components/BioXpMethodsWorkspace';
import { BioXpWorkflowMutationProvider } from '../../src/components/BioXpWorkflowMutationOwner';
import { BIOXP_UI_LAYOUT_KEY, readBioXpUiLayout } from '../../src/lib/bioxpUiLayout';
import { catalogWireFixture } from '../fixtures/bioxpCatalogWire';
import metadata from '../fixtures/bioxp_xy_bms_metadata.json';
import manualProducer from '../fixtures/bioxpManualCatalogProducer.json';

vi.mock('../../src/components/BioXpCameraPanel', () => ({ BioXpCameraPanel: () => null }));

let host: HTMLDivElement;
let root: Root;
let client: QueryClient;
let originalAdapter: typeof api.defaults.adapter;

const advance = async (ms = 20) => {
    await act(async () => {
        await vi.advanceTimersByTimeAsync(ms);
    });
};

const settle = async (ms = 20) => {
    await act(async () => {
        await new Promise(resolve => setTimeout(resolve, ms));
    });
};

const setInputValue = async (el: HTMLInputElement | HTMLSelectElement, value: string) => {
    await act(async () => {
        const proto = el.tagName === 'SELECT' ? HTMLSelectElement.prototype : HTMLInputElement.prototype;
        Object.getOwnPropertyDescriptor(proto, 'value')!.set!.call(el, value);
        el.dispatchEvent(new Event(el.tagName === 'SELECT' ? 'change' : 'input', { bubbles: true }));
    });
};

const findButton = (text: string, scope: ParentNode = host) =>
    [...scope.querySelectorAll<HTMLButtonElement>('button')].find(
        b => b.textContent?.trim() === text || b.getAttribute('aria-label') === text,
    );

beforeEach(() => {
    originalAdapter = api.defaults.adapter;
    localStorage.clear();
    window.history.replaceState({}, '', '/bioxp');
    vi.stubGlobal('crypto', webcrypto);
    Object.defineProperty(HTMLElement.prototype, 'scrollIntoView', { configurable: true, value: vi.fn() });
    host = document.createElement('div');
    document.body.append(host);
    root = createRoot(host);
    client = new QueryClient({ defaultOptions: { queries: { retry: false, gcTime: Infinity }, mutations: { retry: false } } });
});

afterEach(async () => {
    await act(async () => root.unmount());
    client.clear();
    host.remove();
    api.defaults.adapter = originalAdapter;
    vi.useRealTimers();
    vi.restoreAllMocks();
    vi.unstubAllGlobals();
    Reflect.deleteProperty(HTMLElement.prototype, 'scrollIntoView');
    localStorage.clear();
    window.history.replaceState({}, '', '/bioxp');
});

describe('BioXP Beta UI layout toggle, persistence, and shared fixes', () => {
    it('resolves layout from URL query, localStorage, and defaults to classic', () => {
        expect(readBioXpUiLayout()).toBe('classic');
        localStorage.setItem(BIOXP_UI_LAYOUT_KEY, 'beta');
        expect(readBioXpUiLayout()).toBe('beta');
        window.history.replaceState({}, '', '/bioxp?ui=classic');
        expect(readBioXpUiLayout()).toBe('classic');
        expect(localStorage.getItem(BIOXP_UI_LAYOUT_KEY)).toBe('classic');
        window.history.replaceState({}, '', '/bioxp?ui=beta');
        expect(readBioXpUiLayout()).toBe('beta');
        expect(localStorage.getItem(BIOXP_UI_LAYOUT_KEY)).toBe('beta');
    });

    it('renders compact axis homing badges with tooltips in Beta UI and verbose text in Classic', async () => {
        const dashboard = {
            axes: [
                { axis: 'x', reference: 'referenced', position_steps: 100 },
                { axis: 'y', reference: 'unreferenced', position_steps: 0 },
                { axis: 'z', reference: 'homed', position_steps: 65000 },
                { axis: 'g', reference: 'unknown', position_steps: null },
                { axis: 'door', reference: 'referenced', position_steps: 0 },
            ],
            enclosure: { door_closed: true, latch_closed: true },
            motion: { enabled: true, reason: null },
            snapshot: { freshness: { state: 'fresh', age_s: 1 } },
            temperatures: [],
        } as unknown as Parameters<typeof BioXpStatusStrip>[0]['data'];

        await act(async () => root.render(<BioXpStatusStrip connected data={dashboard} uiLayout="classic" />));
        expect(host.querySelector('.bx-homing-badges')).toBeNull();
        expect(host.textContent).toContain('Y unreferenced');

        await act(async () => root.render(<BioXpStatusStrip connected data={dashboard} uiLayout="beta" />));
        const badges = [...host.querySelectorAll<HTMLElement>('.bx-homing-badge')];
        expect(badges.map(b => [b.textContent, b.dataset.state, b.title])).toEqual([
            ['X', 'ok', 'X: referenced'],
            ['Y', 'warn', 'Y: unreferenced'],
            ['Z', 'ok', 'Z: homed'],
            ['G', 'off', 'G: unknown'],
            ['D', 'ok', 'DOOR: referenced'],
        ]);
    });

    it('toggles Classic <-> Beta UI live with persistence, syncs router URLs, fixes Y oem_cached, debounces Z target, and shows cross-tab active-run pill', async () => {
        vi.useFakeTimers();
        const catalog = structuredClone(metadata.catalog) as unknown as {
            dashboard: Record<string, unknown> & { telemetry: Record<string, unknown>; y_axis: Record<string, unknown>; ownership_generation: number };
            actions: unknown[];
        };
        catalog.dashboard.generated_at = Date.now() / 1000;
        catalog.dashboard.active_commands = [];
        catalog.dashboard.latest_receipts = [];
        catalog.dashboard.telemetry.axes = [
            { axis: 'x', reference: 'referenced', min_steps: 0, max_steps: 90263, position_steps: 100 },
            { axis: 'y', reference: 'referenced', min_steps: 0, max_steps: 102956, position_steps: 42000 },
            { axis: 'z', reference: 'referenced', min_steps: 0, max_steps: 160000, position_steps: 65000 },
            { axis: 'g', reference: 'referenced', min_steps: 0, max_steps: 160000, position_steps: 0 },
            { axis: 'door', reference: 'referenced', min_steps: 0, max_steps: 1000, position_steps: 0 },
        ];
        Object.assign(catalog.dashboard.y_axis, {
            reference_state: 'referenced',
            position_steps: 42000,
            position_reply_valid: true,
            position_source: 'oem_cached',
        });
        catalog.actions = [
            ...['meta.activate_motion', 'oem.x.move_absolute', 'oem.y.move_absolute', 'oem.z.move_absolute', 'oem.abort_all'].map(action_id => ({
                action_id,
                enabled: true,
                disabled_reason: null,
                interrupt: action_id === 'oem.abort_all',
                request_schema_version: action_id === 'oem.abort_all' ? 'bioxp.operator_interrupt_request.v1' : 'bioxp.operator_action_request.v2',
                response_schema_version: 'bioxp.operator_action_receipt.v2',
            })),
        ];
        const legacyActions = [
            ...structuredClone(manualProducer.referenced),
            { ...manualProducer.referenced[0], action_id: 'stop-v1', informational_path: '/motion/diagnostics/stop', safety_class: 'stop', enabled: true, disabled_reason: null, inputs: [] },
        ];

        const activeRunId = `protocol-live-${'a'.repeat(64)}`;
        const requests: Array<{ url: string; params?: Record<string, unknown> }> = [];
        let failCatalog = false;

        api.defaults.adapter = async config => {
            const url = config.url ?? '';
            requests.push({ url, params: config.params });
            const reply = (data: unknown) => ({ data: structuredClone(data), status: 200, statusText: 'OK', headers: {}, config });
            if (url === '/api/bioxp/status') return reply({ connection: { active: true, configured: true, reachable: true, runtime_ready: true, generation: 7 }, mutation_access: { enabled: true } });
            if (url === '/api/bioxp/operator-controls/catalog') {
                if (failCatalog) throw new Error('transient catalog failure');
                return reply(catalogWireFixture({ actions: legacyActions, ownership_generation: catalog.dashboard.ownership_generation, dashboard: catalog.dashboard.telemetry, canonical: catalog }, config.params?.view));
            }
            if (url === '/api/bioxp/service') return reply({ available: true, restart_in_progress: false, unit: 'bioxp-api.service' });
            if (url.includes('/history')) return reply({ items: [], next_cursor: null });
            if (url.endsWith('/thermal/readings')) return reply({ services: [] });
            if (url.endsWith('/updates')) return new Promise(() => {});
            if (url === '/api/bioxp/methods/runs') {
                return reply({
                    rows: [{
                        job_id: activeRunId,
                        status: 'running',
                        dry_run: false,
                        protocol_id: 'proto-1',
                        method_name: 'PCR Master Mix',
                        source_type: 'native',
                        created_at: '2026-12-01T00:00:00Z',
                        updated_at: '2026-12-01T00:01:00Z',
                        pending_review: null,
                        command: { command_id: activeRunId, status: 'dispatched', terminal: false, ownership_generation: 1, state_version: 2 },
                    }],
                });
            }
            if (url.startsWith(`/api/bioxp/methods/runs/${activeRunId}`)) {
                if (url.endsWith('/context')) return reply({ job_id: activeRunId, method: { name: 'PCR Master Mix', steps: [] }, provenance: [] });
                return reply({
                    job_id: activeRunId,
                    status: 'running',
                    command: { command_id: activeRunId, status: 'dispatched', terminal: false, ownership_generation: 1, state_version: 2 },
                    execution: { dry_run: false, runtime_state: { workflow: { command_id: activeRunId, phase: 'executing', requested_control: null } } },
                });
            }
            if (url.startsWith('/api/bioxp/methods/')) return reply([]);
            throw new Error(`Unexpected GET ${url}`);
        };

        let currentRoute = '';
        function RouteProbe() {
            const loc = useLocation();
            useEffect(() => { currentRoute = `${loc.pathname}${loc.search}`; });
            return null;
        }

        await act(async () => root.render(
            <QueryClientProvider client={client}>
                <MemoryRouter initialEntries={['/bioxp']}>
                    <RouteProbe />
                    <BioXpCockpit />
                </MemoryRouter>
            </QueryClientProvider>,
        ));
        await advance(50);

        // 1. Classic is the default and does NOT poll active runs from header.
        expect(host.querySelector('.bioxp-cockpit')?.getAttribute('data-bioxp-ui')).toBe('classic');
        expect(host.querySelector('[data-testid="beta-active-run-pill"]')).toBeNull();
        expect(requests.some(r => r.url === '/api/bioxp/methods/runs')).toBe(false);

        // 2. Y Axis shows oem_cached numeric position (42000 steps) and enables Full sweep.
        const yRow = host.querySelector('[data-testid="serial206-y-authority-panel"]')!;
        expect(yRow.textContent).toContain('42000 steps');
        expect(findButton('Y full sweep', yRow)?.disabled).toBe(false);

        // 3. Stop gripper has its own accurate tooltip, not inheriting parent Software Abort tooltip.
        const stopGripper = findButton('Stop gripper')!;
        expect(stopGripper.title).toBe('Immediate gripper motor stop');
        expect(stopGripper.title).not.toContain('waiters');

        // 4. Typing Z target rapidly is debounced (~250ms) so 4 quick keystrokes do not fire 4 catalog queries.
        const zRow = host.querySelector('[data-axis="z"]')!;
        const zAbsInput = zRow.querySelectorAll<HTMLInputElement>('input[type="number"]')[1];
        const beforeZReads = requests.filter(r => r.url === '/api/bioxp/operator-controls/catalog' && r.params?.view === 'assessment').length;
        for (const val of ['6', '65', '650', '6500', '70000']) {
            await setInputValue(zAbsInput, val);
            await advance(40);
        }
        expect(requests.filter(r => r.url === '/api/bioxp/operator-controls/catalog' && r.params?.view === 'assessment').length).toBe(beforeZReads);
        await advance(300);
        const afterZCalls = requests.filter(r => r.url === '/api/bioxp/operator-controls/catalog' && r.params?.view === 'assessment');
        expect(afterZCalls.length).toBe(beforeZReads + 1);
        expect(afterZCalls.at(-1)?.params?.z_target_steps).toBe(70000);

        // 5. Software Abort & Stop gripper stay clickable across a transient catalog failure while connected.
        failCatalog = true;
        await advance(5100);
        expect(findButton('Software Abort (cancel waiters)')?.disabled).toBe(false);
        expect(findButton('Stop gripper')?.disabled).toBe(false);
        failCatalog = false;

        // 6. Toggle to Beta UI live: persists to localStorage, preserves Z draft (70000), shows compact homing badges + cross-tab active-run pill.
        await act(async () => findButton('Beta UI')!.click());
        await advance(50);
        expect(host.querySelector('.bioxp-cockpit')?.getAttribute('data-bioxp-ui')).toBe('beta');
        expect(localStorage.getItem(BIOXP_UI_LAYOUT_KEY)).toBe('beta');
        expect(zAbsInput.value).toBe('70000');
        expect(host.querySelectorAll('.bx-homing-badge').length).toBe(5);

        const pill = host.querySelector<HTMLButtonElement>('[data-testid="beta-active-run-pill"]');
        expect(pill).not.toBeNull();
        expect(pill?.textContent).toContain('Running: PCR Master Mix');

        // 7. Clicking the cross-tab active-run pill jumps directly to /bioxp/workflows AND opens the Runs sub-tab!
        await act(async () => pill!.click());
        await advance(50);
        expect(currentRoute).toBe('/bioxp/workflows');
        expect(host.querySelector('#control-tab-workflows')?.getAttribute('aria-selected')).toBe('true');
        expect(host.querySelector('#method-tab-2')?.getAttribute('aria-selected')).toBe('true');
        expect(host.querySelector('[data-testid="beta-runs-split"]')).not.toBeNull();

        // 8. Router URL sync works for Pipettes & plates, Live deck, and Robot controls.
        await act(async () => host.querySelector<HTMLButtonElement>('#control-tab-pipettes')!.click());
        expect(currentRoute).toBe('/bioxp?tab=pipettes');
        await act(async () => host.querySelector<HTMLButtonElement>('#control-tab-live-deck')!.click());
        expect(currentRoute).toBe('/bioxp/live-deck');
        await act(async () => host.querySelector<HTMLButtonElement>('#control-tab-robot')!.click());
        expect(currentRoute).toBe('/bioxp');

        // 9. Y Axis still blanks on position_source='oem_error_sentinel' or position_reply_valid=false.
        Object.assign(catalog.dashboard.y_axis, { position_source: 'oem_error_sentinel', position_steps: -1 });
        await act(async () => { await client.invalidateQueries(); });
        await advance(50);
        expect(yRow.textContent).toContain('— steps');
        expect(findButton('Y full sweep', yRow)?.disabled).toBe(true);
    });

    it('renders Beta 4-step authoring with 2 Tips step, immediate deck tip dots, tip policy editing, Settings menu, and split master-detail Runs', async () => {
        const jobDone = `protocol-live-${'b'.repeat(64)}`;
        const jobActive = `protocol-live-${'c'.repeat(64)}`;
        let activeTerminal = false;
        let reportFetches = 0;
        let submitRefuse422 = false;
        const catalogRequests: Array<Record<string, unknown> | undefined> = [];
        const librarySearchParams: string[] = [];
        const runSearchParams: string[] = [];

        const savedMethod = {
            id: 'm-1',
            revision: 2,
            name: 'Bead Cleanup',
            method: {
                schema: 'bms.bioxp-method.v1',
                name: 'Bead Cleanup',
                parameters: [],
                procedures: [],
                deck_plan: {
                    labware: [],
                    materials: [],
                    assignments: [],
                    tip_racks: [{ tray: 1, tip_type: 'T200', tips: 'full' }],
                },
                steps: [{ step_id: 's1', type: 'action', action: 'move', label: 'Aspirate beads', inputs: { location_id: 2, well: 'A1' } }],
            },
        };

        const provenance = [{ occurrence_id: 'occ-1', step_id: 's1', path: '/steps/0', call_path: [], loop_path: [], native_action_ids: ['a1'] }];

        api.defaults.adapter = async config => {
            const url = config.url ?? '';
            const method = (config.method ?? 'get').toLowerCase();
            const reply = (data: unknown) => ({ data: structuredClone(data), status: 200, statusText: 'OK', headers: {}, config });
            if (url === '/api/bioxp/operator-controls/updates') return new Promise(() => {});
            if (url === '/api/bioxp/operator-controls/catalog') {
                catalogRequests.push(config.params);
                return reply({ canonical: { actions: [], dashboard: { deck: { head_alignment: { tip_location: -1 } } } } });
            }
            if (url.endsWith('/catalog')) return reply({ actions: [] });
            if (url.endsWith('/schema')) return reply({ method: { type: 'object', properties: {} } });
            if (url.endsWith('/plates')) return reply({ profiles: [] });
            if (url.endsWith('/examples') || url.endsWith('/starters') || url.endsWith('/presets')) return reply([]);
            if (url.endsWith('/library') && method === 'get') {
                librarySearchParams.push(String(config.params?.search ?? ''));
                return reply([savedMethod]);
            }
            if (url.endsWith('/liquid-classes') && method === 'get') return reply([]);
            if (url.endsWith('/library/m-1') || url.endsWith('/library/m-1/revisions/2')) return reply(savedMethod);
            if (url.endsWith('/revisions')) return reply([savedMethod]);
            if (url.endsWith('/check')) return new Promise(() => {}); // Never resolves: proves starting tip dots render immediately without /check!
            if (url.endsWith('/quick-runs') && method === 'post') {
                if (submitRefuse422) {
                    throw new AxiosError('Unprocessable', 'ERR_BAD_RESPONSE', config, undefined, {
                        config, status: 422, statusText: 'Unprocessable Entity', headers: {},
                        data: { detail: { delivery: 'not_submitted', message: 'Method failed pre-dispatch validation' } },
                    });
                }
                const body = typeof config.data === 'string' ? JSON.parse(config.data) : config.data;
                return reply({ job_id: body.idempotency_key ? jobActive : jobActive, status: 'running' });
            }
            if (url.endsWith('/runs') && method === 'get') {
                if (config.params?.search !== undefined) runSearchParams.push(String(config.params.search));
                return reply({
                    rows: [
                        {
                            job_id: jobActive,
                            status: activeTerminal ? 'completed' : 'running',
                            dry_run: false,
                            protocol_id: 'proto-active',
                            method_name: 'Live Assembly Run',
                            created_at: '2026-12-01T01:00:00Z',
                            command: { command_id: jobActive, status: activeTerminal ? 'completed' : 'dispatched', terminal: activeTerminal, ownership_generation: 1, state_version: 2 },
                            execution: { dry_run: false, runtime_state: { workflow: { command_id: jobActive, phase: activeTerminal ? 'terminal' : 'executing', source_occurrence_id: 'occ-1', requested_control: null } } },
                        },
                        {
                            job_id: jobDone,
                            status: 'completed',
                            dry_run: false,
                            protocol_id: 'proto-done',
                            method_name: 'Historical Cleanup Run',
                            created_at: '2026-11-30T22:00:00Z',
                            command: { command_id: jobDone, status: 'completed', terminal: true, ownership_generation: 1, state_version: 5 },
                            execution: { dry_run: false, runtime_state: { workflow: { command_id: jobDone, phase: 'terminal', source_occurrence_id: 'occ-1', requested_control: null } } },
                        },
                    ],
                });
            }
            if (url.endsWith(`/runs/${jobActive}/context`) || url.endsWith(`/runs/${jobDone}/context`)) {
                return reply({ job_id: url.includes(jobActive) ? jobActive : jobDone, method: savedMethod.method, provenance });
            }
            if (url.endsWith(`/runs/${jobActive}/report`)) {
                reportFetches++;
                return reply({
                    job_id: jobActive,
                    workflow: { command_id: jobActive, phase: 'terminal', source_occurrence_id: 'occ-1' },
                    method_snapshot: { method: savedMethod.method, compilation: { provenance } },
                    occurrences: [{ occurrence_id: 'occ-1', status: 'completed' }],
                });
            }
            if (url.endsWith(`/runs/${jobActive}`)) {
                return reply({
                    job_id: jobActive,
                    status: activeTerminal ? 'completed' : 'running',
                    command: { command_id: jobActive, status: activeTerminal ? 'completed' : 'dispatched', terminal: activeTerminal, ownership_generation: 1, state_version: 3 },
                    execution: { dry_run: false, runtime_state: { workflow: { command_id: jobActive, phase: activeTerminal ? 'terminal' : 'executing', source_occurrence_id: 'occ-1', requested_control: null } } },
                });
            }
            if (url.endsWith(`/runs/${jobDone}`)) {
                return reply({
                    job_id: jobDone,
                    status: 'completed',
                    command: { command_id: jobDone, status: 'completed', terminal: true, ownership_generation: 1, state_version: 5 },
                    execution: { dry_run: false, runtime_state: { workflow: { command_id: jobDone, phase: 'terminal', source_occurrence_id: 'occ-1', requested_control: null } } },
                });
            }
            throw new Error(`Unexpected ${method} ${url}`);
        };

        await act(async () => root.render(
            <QueryClientProvider client={client}>
                <BioXpWorkflowMutationProvider>
                    <BioXpMethodsWorkspace generation={7} connected controlsEnabled uiLayout="beta" holderTargets={[]} />
                </BioXpWorkflowMutationProvider>
            </QueryClientProvider>,
        ));
        await settle(30);

        // Verify NO unsplit bulk /catalog request without view= param was ever issued!
        expect(catalogRequests.every(p => p?.view === 'assessment' || p?.view === 'metadata')).toBe(true);

        // 4-step stepper renders 1 Deck, 2 Tips, 3 Steps, 4 Check.
        const viewButtons = [...host.querySelectorAll('[aria-label="Workflow view"] button')].map(b => b.textContent?.trim());
        expect(viewButtons).toEqual(['1 Deck', '2 Tips', '3 Steps', '4 Check']);

        // Settings dropdown contains On step error & Record pipette pressure traces off the main bar.
        const settingsBtn = host.querySelector<HTMLButtonElement>('[data-menu-button="settings"]')!;
        expect(settingsBtn).not.toBeNull();
        await act(async () => settingsBtn.click());
        expect(host.querySelector('[data-menu="settings"]')?.hasAttribute('hidden')).toBe(false);
        expect(host.querySelector('[data-menu="settings"] [aria-label="Method error policy"]')).not.toBeNull();

        // Switching to Liquid classes auto-closes any open menu and shows Liquid class labels!
        await act(async () => host.querySelector<HTMLButtonElement>('[data-menu-button="open"]')!.click());
        expect(host.querySelector('[data-menu="open"]')?.hasAttribute('hidden')).toBe(false);
        await act(async () => host.querySelector<HTMLButtonElement>('#method-tab-1')!.click());
        await settle(20);
        expect(host.querySelector('[data-menu="open"]')?.hasAttribute('hidden')).toBe(true);
        expect(host.querySelector('.bioxp-methods')?.classList.contains('has-menu')).toBe(false);
        expect(host.querySelector<HTMLInputElement>('[aria-label="Method name"]')?.placeholder).toBe('Name your liquid class');
        await act(async () => host.querySelector<HTMLButtonElement>('[data-menu-button="open"]')!.click());
        expect(host.querySelector<HTMLInputElement>('[aria-label="Library search"]')?.placeholder).toBe('Search saved liquid classes');
        expect(host.querySelector('[data-menu="open"]')?.textContent).toContain('Revisions of the selected liquid class');

        // Back to Methods, open saved method with full Tip rack 1.
        await act(async () => host.querySelector<HTMLButtonElement>('#method-tab-0')!.click());
        await settle(20);
        await act(async () => host.querySelector<HTMLButtonElement>('[data-menu-button="open"]')!.click());
        await act(async () => host.querySelector<HTMLElement>('[aria-label="Library entry"] [data-value="m-1"]')!.click());
        await act(async () => findButton('Open', host.querySelector('[data-menu="open"]')!)!.click());
        await settle(30);

        // Starting tip dots render immediately on TECANRACK1 even though /check never resolved!
        expect(host.querySelectorAll('[data-station="TECANRACK1"] .bwd-tip.is-recorded')).toHaveLength(96);

        // Open 2 Tips step: edit tip policy directly & switch to Tip rack 2.
        await act(async () => findButton('2 Tips')!.click());
        await settle(20);
        const policySelect = host.querySelector<HTMLSelectElement>('[aria-label="Tip reuse policy"]')!;
        expect(policySelect).not.toBeNull();
        await setInputValue(policySelect, 'per_source');
        expect(policySelect.value).toBe('per_source');

        // Select Tip rack 2 via left card & click Full 96 -> TECANRACK2 immediately renders 96 recorded dots!
        const rack2Card = host.querySelector('[data-beta-rack="2"]')!;
        await act(async () => rack2Card.querySelector<HTMLButtonElement>('.bx-beta-rack-select')!.click());
        expect(host.querySelector('[aria-label="Tip rack 2 editor"]')).not.toBeNull();
        await act(async () => findButton('Full 96', host.querySelector('[aria-label="Tip rack 2 editor"]')!)!.click());
        expect(host.querySelectorAll('[data-station="TECANRACK2"] .bwd-tip.is-recorded')).toHaveLength(96);

        // Switch to Runs tab: Beta split master-detail renders Recent robot jobs expanded by default with real method_name!
        await act(async () => host.querySelector<HTMLButtonElement>('#method-tab-2')!.click());
        await settle(30);
        const split = host.querySelector('[data-testid="beta-runs-split"]')!;
        expect(split).not.toBeNull();
        expect(split.textContent).toContain('Live Assembly Run');
        expect(split.textContent).toContain('Historical Cleanup Run');

        // Searching runs does NOT change Saved methods library search!
        const runSearch = split.querySelector<HTMLInputElement>('[aria-label="Run search"]')!;
        await setInputValue(runSearch, 'Cleanup');
        await settle(20);
        expect(runSearchParams.at(-1)).toBe('Cleanup');
        expect(host.querySelector<HTMLInputElement>('[aria-label="Library search"]')?.value).toBe('');

        // Selecting already-terminal historical job does NOT show "Submission outcome not yet reconciled" and marks monitor terminal.
        const histBtn = [...split.querySelectorAll<HTMLButtonElement>('.bx-beta-run-row')].find(b => b.textContent?.includes('Historical Cleanup Run'))!;
        await act(async () => histBtn.click());
        await settle(30);
        expect(split.textContent).not.toContain('Submission outcome not yet reconciled');
        expect(split.querySelector('.bx-beta-monitor')?.getAttribute('data-terminal')).toBe('true');

        // Select active run, transition it to terminal -> report auto-loads once and renders human step label ("Aspirate beads") via context!
        const activeBtn = [...split.querySelectorAll<HTMLButtonElement>('.bx-beta-run-row')].find(b => b.textContent?.includes('Live Assembly Run'))!;
        await act(async () => activeBtn.click());
        await settle(30);
        expect(split.querySelector('.bx-beta-monitor')?.getAttribute('data-terminal')).toBe('false');
        activeTerminal = true;
        await act(async () => { await client.invalidateQueries({ predicate: q => q.queryKey.includes('observation') }); });
        await settle(40);
        expect(reportFetches).toBe(1);
        expect(split.textContent).toContain('Aspirate beads');

        // Structured pre-dispatch HTTP 422 submission refusal marks run refused and resets ack immediately in Beta UI!
        submitRefuse422 = true;
        await act(async () => host.querySelector<HTMLButtonElement>('#method-tab-0')!.click());
        await settle(20);
        const ackBox = host.querySelector<HTMLInputElement>('.bxw-ack input[type="checkbox"]')!;
        expect(ackBox.checked).toBe(false);
        await act(async () => ackBox.click());
        expect(ackBox.checked).toBe(true);
        await act(async () => host.querySelector<HTMLButtonElement>('button.bxw-run')!.click());
        await settle(30);
        expect(ackBox.checked).toBe(false);
        expect(host.textContent).toContain('Definite pre-admission refusal');
    });
});
